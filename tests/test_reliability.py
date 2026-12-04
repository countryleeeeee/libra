"""后端可靠性回归测试：时钟跳变防御、重启后续号写入、去重、clock_anomaly/boot_id 元数据。"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import Database
from app.service import Service


def batch(device_id, source, seq0, ts0, n, tilt=1.0, vib=0.02, step=1.0, boot_id=None):
    samples = [{
        "seq": seq0 + i, "ts": ts0 + i * step,
        "ax": 0.0, "ay": 0.0, "az": 1.0, "tilt": tilt, "vibration": vib,
    } for i in range(n)]
    p = {"device_id": device_id, "source": source, "samples": samples}
    if boot_id:
        p["boot_id"] = boot_id
    return p


class TestClockDefense(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.svc = Service(Database(self.tmp.name))

    def tearDown(self):
        self.svc.db.close()
        os.unlink(self.tmp.name)

    def test_forward_jump_does_not_instant_fire(self):
        # 时钟突然前跳 100s：单步增量被忽略，不应瞬间凑满持续窗口
        p = {"device_id": "d1", "source": "real",
             "samples": [
                 {"seq": 0, "ts": 0.0, "ax": 0, "ay": 0, "az": 1, "tilt": 25.0, "vibration": 0.02},
                 {"seq": 1, "ts": 100.0, "ax": 0, "ay": 0, "az": 1, "tilt": 25.0, "vibration": 0.02},
                 {"seq": 2, "ts": 101.0, "ax": 0, "ay": 0, "az": 1, "tilt": 25.0, "vibration": 0.02},
             ]}
        r = self.svc.ingest(p)
        tilt_events = [e for e in r["new_events"] if e["type"] == "tilt"]
        self.assertEqual(tilt_events, [], "时钟前跳不应立即触发倾斜事件")

    def test_backward_jump_flagged_and_no_false_event(self):
        self.svc.ingest(batch("d2", "real", 0, 100.0, 3, tilt=1.0))
        # ts 大幅倒退
        r = self.svc.ingest(batch("d2", "real", 10, 10.0, 3, tilt=1.0))
        self.assertTrue(r["clock_anomaly"])
        dev = self.svc.db.get_device("d2")
        import json
        meta = json.loads(dev["meta"])
        self.assertTrue(meta.get("clock_anomaly"))

    def test_normal_sequence_still_fires(self):
        # 正常连续序列仍应正确触发（回归确认未误伤）
        r = self.svc.ingest(batch("d3", "real", 0, 0.0, 4, tilt=25.0, step=1.0))
        self.assertTrue(any(e["type"] == "tilt" for e in r["new_events"]))


class TestRestartSeq(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.svc = Service(Database(self.tmp.name))

    def tearDown(self):
        self.svc.db.close()
        os.unlink(self.tmp.name)

    def test_restart_with_new_base_still_writes(self):
        # 首次启动 seq 1..3
        r1 = self.svc.ingest(batch("dev", "real", 1, 0.0, 3))
        self.assertEqual(r1["stored"], 3)
        # 设备重启，SeqStore 持久化后 seq 从 4 继续（这里直接模拟高位序号）
        r2 = self.svc.ingest(batch("dev", "real", 4, 3.0, 3))
        self.assertEqual(r2["stored"], 3, "重启后同设备新序号应能写入")
        self.assertEqual(r2["duplicates"], 0)
        # 若设备错误地从 0 重新开始（无持久化），后端会因去重丢弃——说明持久化序号的必要性
        r3 = self.svc.ingest(batch("dev", "real", 1, 6.0, 2))
        self.assertEqual(r3["stored"], 0)
        self.assertEqual(r3["duplicates"], 2)

    def test_duplicate_batch_no_duplicate_events(self):
        p = batch("dev2", "real", 0, 0.0, 4, tilt=25.0)
        r1 = self.svc.ingest(p)
        self.assertTrue(any(e["type"] == "tilt" for e in r1["new_events"]))
        r2 = self.svc.ingest(p)  # 完全重复上报
        self.assertEqual(r2["stored"], 0)
        self.assertEqual(len(r2["new_events"]), 0)
        evs = self.svc.events(device_id="dev2", etype="tilt")
        self.assertEqual(len(evs), 1)

    def test_boot_id_meta_recorded(self):
        self.svc.ingest(batch("dev3", "real", 0, 0.0, 2, boot_id="boot-A"))
        dev = [d for d in self.svc.devices() if d["device_id"] == "dev3"][0]
        self.assertEqual(dev["meta"].get("boot_id"), "boot-A")


if __name__ == "__main__":
    unittest.main()
