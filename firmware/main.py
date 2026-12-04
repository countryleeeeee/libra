"""仪安 CampusLab 设备端固件（ESP32 + ADXL345 + MicroPython）。

流程：
1. 连接 Wi-Fi。
2. 初始化 I2C 与 ADXL345。
3. 开机静置 BASELINE_SECONDS 秒，计算姿态基线（重力向量）。
4. 以 SAMPLE_HZ 采样，每 REPORT_INTERVAL_S 秒聚合成一条样本：
   - tilt：相对基线的倾角（度）
   - vibration：本秒内合加速度的标准差（动态振动指标，g）
5. HTTP 上报到后端 /api/ingest（携带设备令牌）。
6. 断网时指数退避重试，并将待传批次存入有界缓存；恢复后按序补传。

说明：本固件只做巡检提示，不控制仪器、不做故障判定。
"""
import gc
import json
import math
import time

try:
    import ujson as json  # noqa: F811
except ImportError:
    pass

try:
    import urequests as requests
except ImportError:
    requests = None

import network
from machine import Pin, I2C

try:
    import config
except ImportError:
    raise SystemExit("缺少 config.py，请从 config.example.py 复制并填写")

from adxl345 import ADXL345, magnitude, tilt_from_baseline


def log(*args):
    print("[CampusLab]", *args)


def connect_wifi():
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if not wlan.isconnected():
        log("连接 Wi-Fi:", config.WIFI_SSID)
        wlan.connect(config.WIFI_SSID, config.WIFI_PASS)
        for _ in range(60):
            if wlan.isconnected():
                break
            time.sleep(0.5)
    if wlan.isconnected():
        log("Wi-Fi 已连接:", wlan.ifconfig()[0])
        return True
    log("Wi-Fi 连接失败，将进入离线缓存模式")
    return False


def calibrate_baseline(sensor):
    """静置采样求基线重力向量（单位 g）。"""
    log("开始姿态基线校准，请保持仪器静置 %d 秒..." % config.BASELINE_SECONDS)
    n = 0
    sx = sy = sz = 0.0
    deadline = time.time() + config.BASELINE_SECONDS
    while time.time() < deadline:
        ax, ay, az = sensor.read_g()
        sx += ax; sy += ay; sz += az
        n += 1
        time.sleep(1.0 / config.SAMPLE_HZ)
    base = (sx / n, sy / n, sz / n) if n else (0.0, 0.0, 1.0)
    log("基线完成: (%.3f, %.3f, %.3f) 采样点=%d" % (base[0], base[1], base[2], n))
    return base


class Reporter:
    def __init__(self):
        self.cache = []          # 有界缓存：待补传的 payload
        self.backoff = config.BACKOFF_MIN_S
        self.seq = 0

    def _post(self, payload):
        if requests is None:
            raise OSError("urequests 不可用")
        url = config.SERVER_URL + config.INGEST_PATH
        headers = {"Content-Type": "application/json"}
        if config.DEVICE_TOKEN:
            headers["X-Device-Token"] = config.DEVICE_TOKEN
        resp = requests.post(url, data=json.dumps(payload), headers=headers)
        code = resp.status_code
        resp.close()
        return code

    def _cache_push(self, payload):
        self.cache.append(payload)
        if len(self.cache) > config.CACHE_MAX_BATCHES:
            # 有界缓存：丢弃最旧
            self.cache.pop(0)

    def _flush_cache(self):
        """联网恢复后按序补传缓存。"""
        while self.cache:
            payload = self.cache[0]
            try:
                code = self._post(payload)
            except Exception as e:  # noqa: BLE001
                log("补传失败，仍离线:", e)
                return False
            if code == 200:
                self.cache.pop(0)
                log("补传成功，剩余缓存:", len(self.cache))
            elif code in (400, 401):
                # 数据/令牌问题，丢弃避免死循环
                log("补传被拒 HTTP", code, "丢弃该批次")
                self.cache.pop(0)
            else:
                return False
        return True

    def report(self, sample):
        self.seq += 1
        sample["seq"] = self.seq
        payload = {
            "device_id": config.DEVICE_ID,
            "source": config.SOURCE,
            "samples": [sample],
        }
        if self.cache:
            self._flush_cache()
        try:
            code = self._post(payload)
            if code == 200:
                self.backoff = config.BACKOFF_MIN_S
                log("上报成功 seq=%d" % self.seq)
                return
            log("上报被拒 HTTP", code, "-> 缓存")
            self._cache_push(payload)
        except Exception as e:  # noqa: BLE001
            log("上报异常，退避 %ds 后重试: %s" % (self.backoff, e))
            self._cache_push(payload)
            time.sleep(self.backoff)
            self.backoff = min(config.BACKOFF_MAX_S, self.backoff * 2)


def aggregate_one_second(sensor, base):
    """在 1 秒内按 SAMPLE_HZ 采样，聚合出 tilt 与 vibration。"""
    n = 0
    mags = []
    tilts = []
    last_ax = last_ay = last_az = 0.0
    deadline = time.time() + config.REPORT_INTERVAL_S
    period = 1.0 / config.SAMPLE_HZ
    while time.time() < deadline:
        ax, ay, az = sensor.read_g()
        mags.append(magnitude(ax, ay, az))
        tilts.append(tilt_from_baseline(ax, ay, az, base))
        last_ax, last_ay, last_az = ax, ay, az
        n += 1
        time.sleep(period)
    if not mags:
        return None
    mean_mag = sum(mags) / len(mags)
    var = sum((m - mean_mag) ** 2 for m in mags) / len(mags)
    vibration = math.sqrt(var)          # 动态振动指标（合加速度标准差，g）
    tilt = sum(tilts) / len(tilts)      # 该秒平均相对倾角
    return {
        "ts": time.time(),
        "ax": round(last_ax, 4),
        "ay": round(last_ay, 4),
        "az": round(last_az, 4),
        "tilt": round(tilt, 3),
        "vibration": round(vibration, 4),
    }


def main():
    connect_wifi()
    i2c = I2C(0, sda=Pin(config.I2C_SDA), scl=Pin(config.I2C_SCL), freq=config.I2C_FREQ)
    try:
        sensor = ADXL345(i2c, addr=config.ADXL_ADDR)
    except OSError as e:
        log("传感器初始化失败:", e)
        raise
    base = calibrate_baseline(sensor)
    reporter = Reporter()
    log("开始巡检采样并上报，设备ID:", config.DEVICE_ID)
    while True:
        sample = aggregate_one_second(sensor, base)
        if sample:
            reporter.report(sample)
        gc.collect()


if __name__ == "__main__":
    main()
