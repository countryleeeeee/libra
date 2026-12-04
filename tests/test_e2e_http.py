"""HTTP 端到端冒烟测试：真实启动 ThreadingHTTPServer 走完整链路。

覆盖验收点：坏数据拒绝、正常不报警、持续倾斜产生事件、重复上报不重复建事件、
处理记录刷新保留、离线与恢复、CSV 导出、模拟演示驱动。
"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app.server as server_mod
from app.db import Database
from app.service import Service


def _samples(start_seq, ts0, n, tilt=1.0, vib=0.02, step=0.5):
    return [{
        "seq": start_seq + i, "ts": ts0 + i * step,
        "ax": 0.0, "ay": 0.0, "az": 1.0, "tilt": tilt, "vibration": vib,
    } for i in range(n)]


class TestHttpE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        cls.tmp.close()
        server_mod.SERVICE = Service(Database(cls.tmp.name))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server_mod.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        server_mod.SERVICE.db.close()
        os.unlink(cls.tmp.name)

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=5) as r:
            return r.status, r.read()

    def _post(self, path, payload, headers=None):
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_01_health_and_index(self):
        status, body = self._get("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        status, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("CampusLab", body.decode("utf-8"))

    def test_02_bad_data_rejected(self):
        status, res = self._post("/api/ingest", {"device_id": "d1", "source": "sim", "samples": []})
        self.assertEqual(status, 400)
        status, res = self._post("/api/ingest", {"device_id": "d1", "source": "sim",
                                                 "samples": [{"seq": 0, "ts": 1, "ax": 999, "ay": 0, "az": 1, "tilt": 0, "vibration": 0}]})
        self.assertEqual(status, 400)

    def test_03_normal_no_alert(self):
        status, res = self._post("/api/ingest", {
            "device_id": "normal-1", "source": "real", "samples": _samples(0, 0.0, 6, tilt=1.0, vib=0.02)})
        self.assertEqual(status, 200)
        self.assertEqual(len(res["new_events"]), 0)

    def test_04_tilt_event_and_dedupe(self):
        payload = {"device_id": "tilt-1", "source": "real", "samples": _samples(0, 0.0, 6, tilt=25.0)}
        status, res = self._post("/api/ingest", payload)
        self.assertEqual(status, 200)
        self.assertTrue(any(e["type"] == "tilt" for e in res["new_events"]))
        # 重复上报相同批次
        status, res2 = self._post("/api/ingest", payload)
        self.assertEqual(res2["stored"], 0)
        self.assertEqual(len(res2["new_events"]), 0)
        # 只应有一条 tilt 事件
        status, body = self._get("/api/events?device_id=tilt-1&type=tilt")
        evs = json.loads(body)["events"]
        self.assertEqual(len(evs), 1)

    def test_05_ack_close_persist_after_refresh(self):
        status, body = self._get("/api/events?device_id=tilt-1&type=tilt")
        ev = json.loads(body)["events"][0]
        eid = ev["id"]
        status, res = self._post(f"/api/events/{eid}/ack", {"operator": "值班员", "note": "已到场"})
        self.assertEqual(status, 200)
        self.assertEqual(res["event"]["status"], "acknowledged")
        status, res = self._post(f"/api/events/{eid}/close", {"operator": "值班员", "note": "已复位"})
        self.assertEqual(status, 200)
        self.assertEqual(res["event"]["status"], "closed")
        # 刷新（重新拉取）后状态与处置记录仍在
        status, body = self._get("/api/state")
        state = json.loads(body)
        found = [e for e in state["events"] if e["id"] == eid][0]
        self.assertEqual(found["status"], "closed")
        self.assertGreaterEqual(len(found["dispositions"]), 2)

    def test_06_offline_and_recovery(self):
        self._post("/api/ingest", {"device_id": "off-1", "source": "real",
                                    "samples": _samples(0, 0.0, 3)})
        # 回拨最后上报时间
        server_mod.SERVICE.db._conn.execute(
            "UPDATE devices SET last_report_at=? WHERE device_id=?",
            (time.time() - 100, "off-1"))
        server_mod.SERVICE.db._conn.commit()
        server_mod.SERVICE.engine.check_offline()
        status, body = self._get("/api/events?device_id=off-1&type=offline")
        self.assertGreaterEqual(len(json.loads(body)["events"]), 1)
        # 恢复上报
        self._post("/api/ingest", {"device_id": "off-1", "source": "real",
                                    "samples": _samples(10, 200.0, 3)})
        active = server_mod.SERVICE.db.list_active_events(device_id="off-1", etype="offline")
        self.assertEqual(len(active), 0)

    def test_07_export_csv(self):
        status, body = self._get("/api/export/events.csv")
        self.assertEqual(status, 200)
        text = body.decode("utf-8-sig")
        self.assertIn("事件ID", text)

    def test_08_demo_drives_real_state(self):
        status, res = self._post("/api/demo/start", {})
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        # 演示线程异步推进；等待出现模拟设备
        got = False
        for _ in range(40):
            time.sleep(0.3)
            status, body = self._get("/api/state")
            state = json.loads(body)
            if any(d["device_id"] == "campuslab-sim-01" for d in state["devices"]):
                got = True
                break
        self.assertTrue(got, "模拟演示未产生设备数据")
        # 等待演示跑完（离线阶段需要真实时间）
        for _ in range(120):
            time.sleep(0.5)
            status, body = self._get("/api/demo/status")
            if not json.loads(body)["running"]:
                break


if __name__ == "__main__":
    unittest.main()
