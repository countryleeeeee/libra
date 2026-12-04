"""校验与告警去抖状态机单元测试。"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.db import Database
from app.logic import AlertEngine, ValidationError, validate_ingest


def _sample(seq, ts, ax=0.0, ay=0.0, az=1.0, tilt=0.0, vib=0.01):
    return {"seq": seq, "ts": ts, "ax": ax, "ay": ay, "az": az, "tilt": tilt, "vibration": vib}


class TestValidation(unittest.TestCase):
    def _ok_payload(self, **over):
        p = {"device_id": "d1", "source": "sim", "samples": [_sample(0, 1.0)]}
        p.update(over)
        return p

    def test_valid(self):
        did, src, samples = validate_ingest(self._ok_payload())
        self.assertEqual(did, "d1")
        self.assertEqual(src, "sim")
        self.assertEqual(len(samples), 1)

    def test_missing_device_id(self):
        with self.assertRaises(ValidationError):
            validate_ingest({"source": "sim", "samples": [_sample(0, 1.0)]})

    def test_bad_source(self):
        with self.assertRaises(ValidationError):
            validate_ingest(self._ok_payload(source="nope"))

    def test_empty_samples(self):
        with self.assertRaises(ValidationError):
            validate_ingest(self._ok_payload(samples=[]))

    def test_non_finite(self):
        p = self._ok_payload(samples=[_sample(0, 1.0, ax=float("nan"))])
        with self.assertRaises(ValidationError):
            validate_ingest(p)

    def test_out_of_bounds(self):
        p = self._ok_payload(samples=[_sample(0, 1.0, ax=99.0)])
        with self.assertRaises(ValidationError):
            validate_ingest(p)

    def test_duplicate_seq_in_batch(self):
        p = self._ok_payload(samples=[_sample(1, 1.0), _sample(1, 2.0)])
        with self.assertRaises(ValidationError):
            validate_ingest(p)


class TestAlertEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp.close()
        self.db = Database(self.tmp.name)
        self.engine = AlertEngine(self.db)

    def tearDown(self):
        self.db.close()
        os.unlink(self.tmp.name)

    def _ingest(self, samples):
        self.db.touch_device("d1", "sim", sample_ts=samples[-1]["ts"])
        new = self.db.insert_readings("d1", "sim", samples)
        return self.engine.process_new_samples("d1", new)

    def test_normal_no_event(self):
        samples = [_sample(i, float(i), tilt=1.0, vib=0.02) for i in range(5)]
        events = self._ingest(samples)
        self.assertEqual(len(events), 0)

    def test_tilt_persistent_creates_event(self):
        samples = [_sample(i, float(i), tilt=25.0, vib=0.02) for i in range(6)]
        events = self._ingest(samples)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "tilt")

    def test_short_impact_no_tilt_event(self):
        # 单点尖峰（未持续到窗口）不应建倾斜事件
        samples = [_sample(0, 0.0, tilt=1.0), _sample(1, 0.5, tilt=30.0),
                   _sample(2, 1.0, tilt=1.0)]
        events = self._ingest(samples)
        self.assertEqual([e for e in events if e["type"] == "tilt"], [])

    def test_vibration_persistent_creates_event(self):
        samples = [_sample(i, float(i), vib=1.2) for i in range(4)]
        events = self._ingest(samples)
        self.assertTrue(any(e["type"] == "vibration" for e in events))

    def test_no_duplicate_event_while_active(self):
        samples = [_sample(i, float(i), tilt=25.0) for i in range(6)]
        self._ingest(samples)
        # 继续持续倾斜，不应再建事件
        more = [_sample(i, float(i), tilt=25.0) for i in range(6, 12)]
        events2 = self._ingest(more)
        self.assertEqual([e for e in events2 if e["type"] == "tilt"], [])

    def test_hysteresis(self):
        # 到达 12° 介于退出(10)与进入(15)之间：不触发也不重置候选
        samples = [_sample(i, float(i), tilt=20.0) for i in range(3)]
        e1 = self._ingest(samples)
        self.assertTrue(any(e["type"] == "tilt" for e in e1))
        # 回落到 12（低于进入但高于退出）不应重置
        back = [_sample(i, float(i), tilt=12.0) for i in range(3, 6)]
        e2 = self._ingest(back)
        self.assertEqual([e for e in e2 if e["type"] == "tilt"], [])


if __name__ == "__main__":
    unittest.main()
