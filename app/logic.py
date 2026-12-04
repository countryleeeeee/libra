"""告警判定与去抖逻辑，以及上报数据校验。

去抖三要素：
- 持续窗口（window）：指标连续超阈达到时长才判定事件，抑制单点尖峰。
- 迟滞（hysteresis）：进入阈值 enter 与退出阈值 exit 不同，避免边界抖动反复触发。
- 冷却（cooldown）：同类事件触发后一段时间内不重复创建。

离线判定使用「服务端接收时间」last_report_at，避免批量补传的旧样本时间被误判为在线。
"""
import math
import threading
import time

from . import config


class ValidationError(Exception):
    pass


def _is_finite_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def validate_ingest(payload):
    """校验上报体，返回清洗后的 (device_id, source, samples)。坏数据抛 ValidationError。"""
    if not isinstance(payload, dict):
        raise ValidationError("上报体必须是 JSON 对象")

    device_id = payload.get("device_id")
    if not isinstance(device_id, str) or not device_id.strip():
        raise ValidationError("device_id 必须为非空字符串")
    if len(device_id) > 128:
        raise ValidationError("device_id 过长")

    source = payload.get("source", "unknown")
    if source not in ("sim", "real"):
        raise ValidationError("source 必须为 'sim' 或 'real'")

    samples = payload.get("samples")
    if not isinstance(samples, list) or len(samples) == 0:
        raise ValidationError("samples 必须为非空数组")
    if len(samples) > 600:
        raise ValidationError("单批 samples 过多（>600）")

    clean = []
    seen_seq = set()
    for i, s in enumerate(samples):
        if not isinstance(s, dict):
            raise ValidationError(f"第 {i} 条样本不是对象")
        seq = s.get("seq")
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
            raise ValidationError(f"第 {i} 条样本 seq 非法")
        if seq in seen_seq:
            raise ValidationError(f"第 {i} 条样本 seq 重复")
        seen_seq.add(seq)

        ts = s.get("ts")
        if not _is_finite_number(ts):
            raise ValidationError(f"第 {i} 条样本 ts 非法")

        vals = {}
        for key in ("ax", "ay", "az", "tilt", "vibration"):
            v = s.get(key)
            if not _is_finite_number(v):
                raise ValidationError(f"第 {i} 条样本 {key} 非法（须为有限数字）")
            lo, hi = config.BOUNDS[key]
            if v < lo or v > hi:
                raise ValidationError(f"第 {i} 条样本 {key} 超出边界 [{lo},{hi}]")
            vals[key] = float(v)

        clean.append({
            "seq": seq,
            "ts": float(ts),
            "ax": vals["ax"], "ay": vals["ay"], "az": vals["az"],
            "tilt": vals["tilt"], "vibration": vals["vibration"],
        })

    # 保证按时间顺序处理
    clean.sort(key=lambda x: (x["ts"], x["seq"]))
    return device_id.strip(), source, clean


class AlertEngine:
    """按设备维护倾斜/振动候选状态，产出事件。线程安全。"""

    def __init__(self, db):
        self.db = db
        self._lock = threading.RLock()
        self._state = {}  # device_id -> {'tilt': {...}, 'vibration': {...}}

    def _dev_state(self, device_id):
        st = self._state.get(device_id)
        if st is None:
            st = {
                "tilt": {"cand_start": None, "fired": False},
                "vibration": {"cand_start": None, "fired": False},
            }
            self._state[device_id] = st
        return st

    def _maybe_event(self, device_id, etype, value, ts, cfg, now):
        """在满足条件时幂等创建事件。返回事件 dict 或 None。"""
        st = self._dev_state(device_id)[etype]
        if etype == "tilt":
            enter, exit_, window = cfg["tilt_enter_deg"], cfg["tilt_exit_deg"], cfg["tilt_window_s"]
        else:
            enter, exit_, window = cfg["vib_enter_g"], cfg["vib_exit_g"], cfg["vib_window_s"]

        created = None
        if value >= enter:
            if st["cand_start"] is None:
                st["cand_start"] = ts
            if not st["fired"] and (ts - st["cand_start"]) >= window:
                st["fired"] = True
                active = self.db.list_active_events(device_id=device_id, etype=etype)
                if not active:
                    last = self.db.last_event_of_type(device_id, etype)
                    in_cooldown = (
                        last is not None
                        and (ts - last["started_at"]) < cfg["cooldown_s"]
                        and last["status"] == "closed"
                    )
                    if not in_cooldown:
                        eid = f"{etype}:{device_id}:{int(st['cand_start'])}"
                        severity = "warning"
                        if etype == "tilt" and value >= enter * 2:
                            severity = "critical"
                        if etype == "vibration" and value >= enter * 2:
                            severity = "critical"
                        ev, is_new = self.db.create_event(
                            device_id, eid, etype, severity,
                            started_at=st["cand_start"], detected_at=now,
                            detail={"trigger_value": round(value, 3),
                                    "threshold": enter, "unit": "deg" if etype == "tilt" else "g"},
                        )
                        if is_new:
                            created = ev
        elif value < exit_:
            st["cand_start"] = None
            st["fired"] = False
        return created

    def process_new_samples(self, device_id, samples):
        """按时间顺序处理新（非重复）样本，返回本次新建事件列表。"""
        cfg = self.db.get_config()
        now = time.time()
        created = []
        with self._lock:
            for s in samples:
                ev = self._maybe_event(device_id, "tilt", abs(s["tilt"]), s["ts"], cfg, now)
                if ev:
                    created.append(ev)
                ev2 = self._maybe_event(device_id, "vibration", s["vibration"], s["ts"], cfg, now)
                if ev2:
                    created.append(ev2)
        return created

    def handle_recovery(self, device_id, now=None):
        """设备恢复上报时自动关闭其活动离线事件。"""
        now = now if now is not None else time.time()
        closed = []
        with self._lock:
            for ev in self.db.list_active_events(device_id=device_id, etype="offline"):
                updated, err = self.db.transition_event(
                    ev["id"], "closed", operator="system",
                    note="设备恢复上报，自动关闭离线事件", ts=now,
                )
                if updated:
                    closed.append(updated)
        return closed

    def check_offline(self, now=None):
        """扫描所有设备，对超时未上报者创建离线事件，对恢复者关闭离线事件。"""
        now = now if now is not None else time.time()
        cfg = self.db.get_config()
        timeout = cfg["offline_timeout_s"]
        created = []
        with self._lock:
            for dev in self.db.list_devices():
                did = dev["device_id"]
                last = dev.get("last_report_at")
                if last is None:
                    continue
                is_offline = (now - last) > timeout
                active_offline = self.db.list_active_events(device_id=did, etype="offline")
                if is_offline and not active_offline:
                    eid = f"offline:{did}:{int(last)}"
                    ev, is_new = self.db.create_event(
                        did, eid, "offline", "warning",
                        started_at=last, detected_at=now,
                        detail={"last_report_at": last, "timeout_s": timeout},
                    )
                    if is_new:
                        created.append(ev)
        return created

    def device_online(self, device, now=None):
        now = now if now is not None else time.time()
        if not device or device.get("last_report_at") is None:
            return False
        timeout = self.db.get_config()["offline_timeout_s"]
        return (now - device["last_report_at"]) <= timeout
