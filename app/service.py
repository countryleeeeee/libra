"""业务服务层：封装数据库、告警引擎、入库与演示驱动，供 HTTP 与测试复用。"""
import threading
import time

from . import config
from .db import Database
from .logic import AlertEngine, ValidationError, validate_ingest
from .simulator import Simulator, SIM_DEVICE_ID, SIM_SOURCE


class TokenError(Exception):
    pass


class Service:
    def __init__(self, db=None):
        self.db = db or Database()
        self.engine = AlertEngine(self.db)
        self._demo_thread = None
        self._demo_lock = threading.Lock()
        self._demo_state = {"running": False, "phase": None, "label": None,
                            "progress": 0.0, "message": "空闲"}

    # ---------------- ingest ----------------
    def ingest(self, payload, token=None, received_at=None):
        if config.INGEST_TOKEN:
            if token != config.INGEST_TOKEN:
                raise TokenError("设备令牌无效")
        device_id, source, samples = validate_ingest(payload)
        now = received_at if received_at is not None else time.time()

        last_ts = samples[-1]["ts"] if samples else None
        self.db.touch_device(device_id, source, name=device_id,
                             sample_ts=last_ts, received_at=now)
        # 恢复上报：自动关闭离线事件
        self.engine.handle_recovery(device_id, now=now)

        new_samples = self.db.insert_readings(device_id, source, samples,
                                              received_at=now)
        new_events = self.engine.process_new_samples(device_id, new_samples)
        return {
            "device_id": device_id,
            "source": source,
            "received": len(samples),
            "stored": len(new_samples),
            "duplicates": len(samples) - len(new_samples),
            "new_events": new_events,
        }

    # ---------------- queries ----------------
    def device_view(self, dev, now=None):
        now = now if now is not None else time.time()
        online = self.engine.device_online(dev, now=now)
        last = self.db.device_last_sample(dev["device_id"])
        view = dict(dev)
        view["online"] = online
        view["last_sample"] = last
        view["status"] = "online" if online else "offline"
        return view

    def devices(self):
        now = time.time()
        return [self.device_view(d, now) for d in self.db.list_devices()]

    def state(self, now=None):
        """前端一次拉取：设备、事件、配置、演示状态。"""
        now = now if now is not None else time.time()
        self.engine.check_offline(now=now)
        devs = [self.device_view(d, now) for d in self.db.list_devices()]
        events = self.db.list_events(limit=100)
        for e in events:
            e["dispositions"] = self.db.list_dispositions(e["id"])
        return {
            "server_time": now,
            "devices": devs,
            "events": events,
            "config": self.db.get_config(),
            "demo": dict(self._demo_state),
        }

    def series(self, device_id, ts_from=None, ts_to=None, limit=2000):
        return self.db.query_series(device_id, ts_from, ts_to, limit)

    def events(self, device_id=None, status=None, etype=None):
        evs = self.db.list_events(device_id, status, etype)
        for e in evs:
            e["dispositions"] = self.db.list_dispositions(e["id"])
        return evs

    def ack_event(self, event_pk, operator="值班员", note=None):
        return self.db.transition_event(event_pk, "acknowledged", operator=operator, note=note)

    def close_event(self, event_pk, operator="值班员", note=None):
        return self.db.transition_event(event_pk, "closed", operator=operator, note=note)

    def note_event(self, event_pk, operator="值班员", note=None):
        if not note:
            return None, "备注不能为空"
        ev = self.db.get_event(event_pk)
        if not ev:
            return None, "事件不存在"
        self.db.add_note(event_pk, operator, note)
        return ev, None

    # ---------------- demo ----------------
    def reset_demo(self):
        with self._demo_lock:
            if self._demo_state["running"]:
                raise RuntimeError("模拟演示进行中，暂不能重置")
        removed = self.db.reset_source(SIM_SOURCE)
        return removed

    def demo_status(self):
        return dict(self._demo_state)

    def start_demo(self):
        with self._demo_lock:
            if self._demo_state["running"]:
                return False, "演示已在进行中"
            self.db.reset_source(SIM_SOURCE)
            self._demo_state = {"running": True, "phase": "starting",
                                "label": "准备", "progress": 0.0,
                                "message": "模拟演示启动"}
            self._demo_thread = threading.Thread(target=self._run_demo, daemon=True)
            self._demo_thread.start()
            return True, "演示已启动"

    def _run_demo(self):
        sim = Simulator()
        cfg = self.db.get_config()
        offline_timeout = cfg["offline_timeout_s"]
        try:
            while not sim.done():
                phase, samples, should_report = sim.next_batch()
                if phase is None:
                    break
                progress = min(1.0, sim._t / 46.0)
                self._demo_state.update({
                    "running": True, "phase": phase["name"],
                    "label": phase["label"], "progress": round(progress, 3),
                    "message": f"{phase['label']}阶段",
                })
                if should_report:
                    payload = sim.build_payload(samples)
                    try:
                        self.ingest(payload)
                    except (ValidationError, TokenError):
                        pass
                    self.engine.check_offline()
                    time.sleep(0.30)
                else:
                    # 离线阶段：真实等待以让服务端心跳超时检测触发
                    self.engine.check_offline()
                    time.sleep(min(1.4, max(0.4, offline_timeout / 6.0)))
            self._demo_state.update({
                "running": False, "phase": "done", "label": "完成",
                "progress": 1.0, "message": "演示完成：静置→倾斜→振动→离线→恢复",
            })
        except Exception as exc:  # noqa: BLE001
            self._demo_state.update({
                "running": False, "phase": "error", "label": "异常",
                "message": f"演示异常: {exc}",
            })
