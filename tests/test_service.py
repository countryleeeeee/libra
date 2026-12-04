"""服务层测试：去重、事件状态流转、离线与恢复、坏数据拒绝、source 隔离。"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import Database
from app.logic import ValidationError
from app.service import Service


def _batch(device_id, source, start_seq, ts0, n, tilt=1.0, vib=0.02):
    samples = []
    for i in range(n):
        samples.append({
            "seq": start_seq + i, "ts": ts0 + i * 0.5,
            "ax": 0.0, "ay": 0.0, "az": 1.0,
            "tilt": tilt, "vibration": vib,
        })
    return {"device_id": device_id, "source": source, "samples": samples}


class TestService(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.svc = Service(Database(self.tmp.name))

    def tearDown(self):
        self.svc.db.close()
        os.unlink(self.tmp.name)

    def test_dedupe_same_batch(self):
        batch = _batch("d1", "sim", 0, 0.0, 5, tilt=25.0)
        r1 = self.svc.ingest(batch)
        self.assertEqual(r1["stored"], 5)
        r2 = self.svc.ingest(batch)
        self.assertEqual(r2["stored"], 0)
        self.assertEqual(r2["duplicates"], 5)
        self.assertEqual(len(r2["new_events"]), 0)

    def test_tilt_event_then_ack_close(self):
        batch = _batch("d1", "sim", 0, 0.0, 6, tilt=25.0)
        r = self.svc.ingest(batch)
        self.assertTrue(any(e["type"] == "tilt" for e in r["new_events"]))
        evs = self.svc.events(device_id="d1", etype="tilt")
        self.assertEqual(len(evs), 1)
        eid = evs[0]["id"]
        self.assertEqual(evs[0]["status"], "pending")

        ev, err = self.svc.ack_event(eid, operator="张老师", note="现场查看")
        self.assertIsNone(err)
        self.assertEqual(ev["status"], "acknowledged")
        self.assertIsNotNone(ev["acknowledged_at"])

        ev2, err2 = self.svc.close_event(eid, operator="张老师", note="已复位")
        self.assertIsNone(err2)
        self.assertEqual(ev2["status"], "closed")
        self.assertIsNotNone(ev2["closed_at"])

        disp = self.svc.db.list_dispositions(eid)
        actions = [d["action"] for d in disp]
        self.assertIn("acknowledge", actions)
        self.assertIn("close", actions)

    def test_offline_and_recovery(self):
        self.svc.ingest(_batch("d1", "sim", 0, 0.0, 3))
        # 人为回拨最后上报时间，触发离线
        self.svc.db._conn.execute(
            "UPDATE devices SET last_report_at=? WHERE device_id=?",
            (time.time() - 100, "d1"),
        )
        self.svc.db._conn.commit()
        created = self.svc.engine.check_offline()
        self.assertTrue(any(e["type"] == "offline" for e in created))
        # 恢复上报 -> 自动关闭离线事件
        self.svc.ingest(_batch("d1", "sim", 10, 100.0, 3))
        active_offline = self.svc.db.list_active_events(device_id="d1", etype="offline")
        self.assertEqual(len(active_offline), 0)

    def test_bad_data_rejected(self):
        bad = {"device_id": "d1", "source": "sim",
               "samples": [{"seq": 0, "ts": 1.0, "ax": "x", "ay": 0, "az": 1, "tilt": 0, "vibration": 0}]}
        with self.assertRaises(ValidationError):
            self.svc.ingest(bad)

    def test_source_isolation(self):
        self.svc.ingest(_batch("real-1", "real", 0, 0.0, 3))
        self.svc.ingest(_batch("sim-1", "sim", 0, 0.0, 3))
        devs = {d["device_id"]: d for d in self.svc.devices()}
        self.assertEqual(devs["real-1"]["source"], "real")
        self.assertEqual(devs["sim-1"]["source"], "sim")
        # 重置 sim 不影响 real
        self.svc.reset_demo()
        devs2 = {d["device_id"] for d in self.svc.devices()}
        self.assertIn("real-1", devs2)
        self.assertNotIn("sim-1", devs2)


if __name__ == "__main__":
    unittest.main()
