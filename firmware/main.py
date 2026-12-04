"""仪安 CampusLab 设备端固件（ESP32 + ADXL345 + MicroPython）· v0.2-RC。

相比 v0.1 的可靠性改进：
1. 采样与上报解耦：采样主循环始终运行，网络请求放在独立线程；无网/断网时**不停止采样**、
   也不会在退避中阻塞采集（退避只推迟下次上报尝试）。
2. 序号持久化（SeqStore）：重启后 seq 继续递增，避免 (device_id, seq) 去重冲突导致新数据被丢弃。
3. 单调时间戳（MonotonicClock）：以启动墙钟为锚、用 time.ticks_ms 增量推进，NTP 跳变不影响
   趋势曲线与后端「持续窗口」时间累计。
4. 固定步长节拍（FixedStepScheduler）：按 tick deadline 递增，避免 sleep/取整累积导致采样窗漂移。
5. 有界 outbox + 按序补发：断网缓存有界，恢复后 FIFO 补发，永久性错误（4xx）丢弃不死循环。

⚠️ 本固件未在真实 ESP32 + ADXL345 硬件上验证（无实物）。传感器/Wi-Fi/线程等硬件行为待真机测试。
纯逻辑部分见 firmware/reliable.py，已在 CPython 中用 tests/test_firmware_logic.py 覆盖。
"""
import gc
import time

try:
    import ujson as json
except ImportError:
    import json

try:
    import urequests as requests
except ImportError:
    requests = None

try:
    import _thread
except ImportError:
    _thread = None

import network
from machine import Pin, I2C

try:
    import config
except ImportError:
    raise SystemExit("缺少 config.py，请从 config.example.py 复制并填写")

from adxl345 import ADXL345, magnitude, tilt_from_baseline
import reliable


def log(*args):
    print("[CampusLab]", *args)


def ticks_ms():
    try:
        return time.ticks_ms()
    except AttributeError:
        return int(time.time() * 1000)


def ticks_per_s():
    return 1000


def connect_wifi():
    """在后台尝试连接 Wi-Fi；失败不阻塞采样。"""
    try:
        wlan = network.WLAN(network.STA_IF)
        wlan.active(True)
        if not wlan.isconnected():
            log("连接 Wi-Fi:", config.WIFI_SSID)
            wlan.connect(config.WIFI_SSID, config.WIFI_PASS)
            for _ in range(40):
                if wlan.isconnected():
                    break
                time.sleep(0.5)
        if wlan.isconnected():
            log("Wi-Fi 已连接:", wlan.ifconfig()[0])
            return True
        log("Wi-Fi 未连接，进入离线缓存模式（采样继续）")
        return False
    except Exception as e:  # noqa: BLE001
        log("Wi-Fi 连接异常（采样继续）:", e)
        return False


def calibrate_baseline(sensor):
    log("开始姿态基线校准，请保持仪器静置 %d 秒..." % config.BASELINE_SECONDS)
    n = 0
    sx = sy = sz = 0.0
    end = ticks_ms() + config.BASELINE_SECONDS * 1000
    period = int(1000 / config.SAMPLE_HZ)
    while time.ticks_diff(end, ticks_ms()) > 0:
        ax, ay, az = sensor.read_g()
        sx += ax; sy += ay; sz += az
        n += 1
        time.sleep_ms(period)
    base = (sx / n, sy / n, sz / n) if n else (0.0, 0.0, 1.0)
    log("基线完成: (%.3f, %.3f, %.3f) 采样点=%d" % (base[0], base[1], base[2], n))
    return base


class Reporter:
    """独立上报：从 outbox 按 FIFO 补发；失败仅设置退避，不阻塞采样。"""

    def __init__(self, outbox):
        self.outbox = outbox
        self.backoff = reliable.BackoffScheduler(config.BACKOFF_MIN_S, config.BACKOFF_MAX_S)
        self._lock = _thread.allocate_lock() if _thread else None

    def _post(self, payload):
        if requests is None:
            raise OSError("urequests 不可用")
        url = config.SERVER_URL + config.INGEST_PATH
        headers = {"Content-Type": "application/json"}
        if config.DEVICE_TOKEN:
            headers["X-Device-Token"] = config.DEVICE_TOKEN
        resp = requests.post(url, data=json.dumps(payload), headers=headers,
                             timeout=config.HTTP_TIMEOUT_S)
        code = resp.status_code
        resp.close()
        return code

    def _send(self, payload):
        try:
            code = self._post(payload)
        except Exception as e:  # noqa: BLE001
            log("上报异常(稍后重试):", e)
            return False
        if code == 200:
            return True
        if code in (400, 401):
            log("上报被拒 HTTP", code, "丢弃该批次")
            return "drop"
        log("上报 HTTP", code, "稍后重试")
        return False

    def run_once(self):
        now = time.time()
        if not self.backoff.should_attempt(now):
            return
        if len(self.outbox) == 0:
            return
        sent, dropped, stopped = reliable.flush_outbox(self.outbox, self._send)
        if sent:
            log("补发/上报成功 %d 条，剩余缓存 %d" % (sent, len(self.outbox)))
        if stopped and len(self.outbox) > 0:
            self.backoff.on_failure(now)
        else:
            self.backoff.on_success()


def reporter_loop(outbox):
    rep = Reporter(outbox)
    while True:
        try:
            rep.run_once()
        except Exception as e:  # noqa: BLE001
            log("上报线程异常:", e)
        time.sleep(0.2)


def aggregate(sensor, base, window_seconds):
    """在一个采样窗内按 SAMPLE_HZ 采样，计算 tilt（均值）与 vibration（合加速度标准差）。"""
    n = 0
    mags = []
    tilts = []
    last = (0.0, 0.0, 0.0)
    end = ticks_ms() + int(window_seconds * 1000)
    period = int(1000 / config.SAMPLE_HZ)
    sched = reliable.FixedStepScheduler(ticks_per_s(), config.SAMPLE_HZ, ticks_ms())
    while time.ticks_diff(end, ticks_ms()) > 0:
        ax, ay, az = sensor.read_g()
        mags.append(magnitude(ax, ay, az))
        tilts.append(tilt_from_baseline(ax, ay, az, base))
        last = (ax, ay, az)
        n += 1
        sleep_ticks = sched.step(ticks_ms())
        if sleep_ticks > 0:
            time.sleep_ms(int(sleep_ticks))
    if not mags:
        return None
    mean_mag = sum(mags) / len(mags)
    var = sum((m - mean_mag) ** 2 for m in mags) / len(mags)
    vibration = var ** 0.5
    tilt = sum(tilts) / len(tilts)
    return {
        "ax": round(last[0], 4), "ay": round(last[1], 4), "az": round(last[2], 4),
        "tilt": round(tilt, 3), "vibration": round(vibration, 4),
    }


def main():
    clock = reliable.MonotonicClock(time.time, ticks_ms, ticks_per_s())
    seq = reliable.SeqStore(config.SEQ_FILE, start_base=1)
    outbox = reliable.Outbox(config.CACHE_MAX_BATCHES)
    log("设备ID:", config.DEVICE_ID, "固件:", getattr(config, "FIRMWARE_VERSION", "0.2-RC"))

    # Wi-Fi 后台连接，不阻塞采样
    wifi_ok = {"v": False}
    if _thread:
        _thread.start_new_thread(lambda: wifi_ok.__setitem__("v", connect_wifi()), ())
        _thread.start_new_thread(reporter_loop, (outbox,))
    else:
        log("⚠️ 无 _thread，退化为单线程（采样与上报交错，非严格并行）")

    i2c = I2C(0, sda=Pin(config.I2C_SDA), scl=Pin(config.I2C_SCL), freq=config.I2C_FREQ)
    sensor = ADXL345(i2c, addr=config.ADXL_ADDR)
    base = calibrate_baseline(sensor)
    log("开始巡检采样（采样不受网络影响）...")

    while True:
        agg = aggregate(sensor, base, config.REPORT_INTERVAL_S)
        if agg:
            agg["seq"] = seq.next()
            agg["ts"] = clock.now_ts()
            payload = {
                "device_id": config.DEVICE_ID,
                "source": config.SOURCE,
                "firmware_version": getattr(config, "FIRMWARE_VERSION", "0.2-RC"),
                "boot_id": config.DEVICE_ID + ":" + str(int(clock.now_ts() // 1000)),
                "clock_synced": getattr(config, "CLOCK_SYNCED", False),
                "samples": [agg],
            }
            outbox.push(payload)
            if not _thread:
                Reporter(outbox).run_once()
        gc.collect()


if __name__ == "__main__":
    main()
