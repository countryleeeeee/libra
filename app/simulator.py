"""固定随机种子的本地模拟器。

无需任何外部硬件即可按一次演示完整走完：
静置 → 倾斜 → 振动 → 离线 → 恢复。

设计：
- 以 50Hz 生成三轴加速度（g）、相对倾角（deg）、动态振动指标（g）。
- 每 1 秒聚合成一批样本，交给 ingest 处理（走真实后端入库与告警判定）。
- 设备 ID 与 source='sim' 与真机隔离，界面明确标注「模拟」。
- 随机种子固定，演示可复现。

既可作为独立客户端向服务端 POST，也可被后端 /api/demo/start 内部驱动。
"""
import math
import random

SIM_DEVICE_ID = "campuslab-sim-01"
SIM_SOURCE = "sim"
SAMPLE_RATE_HZ = 50
SEED = 20240501

# 虚拟时间轴阶段（秒）
PHASES = [
    {"name": "rest", "start": 0.0, "end": 8.0, "label": "静置"},
    {"name": "tilt", "start": 8.0, "end": 18.0, "label": "倾斜"},
    {"name": "vibration", "start": 18.0, "end": 28.0, "label": "振动"},
    {"name": "offline", "start": 28.0, "end": 36.0, "label": "离线"},
    {"name": "recover", "start": 36.0, "end": 46.0, "label": "恢复"},
]
TOTAL_DURATION = 46.0


def phase_at(t):
    for p in PHASES:
        if p["start"] <= t < p["end"]:
            return p
    return PHASES[-1]


class Simulator:
    def __init__(self, device_id=SIM_DEVICE_ID, seed=SEED, rate=SAMPLE_RATE_HZ):
        self.device_id = device_id
        self.rate = rate
        self._rng = random.Random(seed)
        self._seq = 0
        self._t = 0.0
        # 基线：静置时轻微安装偏差
        self._base_tilt = 2.0
        self._tilt_ramp = 0.0

    def reset(self):
        self._rng = random.Random(SEED)
        self._seq = 0
        self._t = 0.0
        self._tilt_ramp = 0.0

    def _tilt_value(self, t):
        p = phase_at(t)
        if p["name"] == "tilt":
            # 在 8-10 秒斜坡爬升到约 25°，之后保持
            prog = min(1.0, (t - p["start"]) / 2.0)
            return self._base_tilt + prog * 23.0
        if p["name"] == "vibration":
            return self._base_tilt  # 振动阶段姿态基本水平
        if p["name"] in ("offline", "recover"):
            return self._base_tilt
        return self._base_tilt

    def _vibration_value(self, t):
        p = phase_at(t)
        noise = abs(self._rng.gauss(0, 0.01))
        if p["name"] == "vibration":
            # 模拟快速振动：幅度 0.6~1.4g 的随机抖动
            return abs(self._rng.gauss(0.9, 0.25)) + 0.2
        return noise

    def _sample_at(self, t):
        tilt = self._tilt_value(t) + self._rng.gauss(0, 0.15)
        vibration = self._vibration_value(t)
        # 由倾角反推三轴重力分量 + 振动扰动
        rad = math.radians(tilt)
        ax = math.sin(rad) + self._rng.gauss(0, 0.01) + vibration * self._rng.uniform(-1, 1)
        ay = self._rng.gauss(0, 0.01) + vibration * self._rng.uniform(-1, 1)
        az = math.cos(rad) + self._rng.gauss(0, 0.01) + vibration * self._rng.uniform(-1, 1)
        s = {
            "seq": self._seq,
            "ts": round(t, 4),
            "ax": round(ax, 4), "ay": round(ay, 4), "az": round(az, 4),
            "tilt": round(tilt, 3),
            "vibration": round(vibration, 4),
        }
        self._seq += 1
        return s

    def next_batch(self):
        """推进 1 秒，返回 (phase, samples, should_report)。

        offline 阶段应停止上报，故 should_report=False。
        """
        if self._t >= TOTAL_DURATION:
            return None, [], False
        p = phase_at(self._t)
        samples = []
        steps = int(self.rate)
        for _ in range(steps):
            samples.append(self._sample_at(self._t))
            self._t = round(self._t + 1.0 / self.rate, 4)
        should_report = p["name"] not in ("offline",)
        return p, samples, should_report

    def build_payload(self, samples):
        return {
            "device_id": self.device_id,
            "source": SIM_SOURCE,
            "samples": samples,
        }

    def done(self):
        return self._t >= TOTAL_DURATION
