"""固件可移植可靠性核心单元测试（在 CPython 中运行 firmware/reliable.py）。

覆盖：
- SeqStore 重启后序号继续（避免去重冲突）
- MonotonicClock 墙钟跳变不影响单调时间戳
- BackoffScheduler 非阻塞退避
- Outbox 有界 FIFO 丢最旧
- flush_outbox 断网后按序补发、永久错误丢弃
- FixedStepScheduler 固定步长不漂移

注意：这些是纯逻辑验证；Wi-Fi/传感器/线程等硬件行为未在沙箱验证，标「待真机测试」。
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "firmware"))

import reliable


class TestSeqStore(unittest.TestCase):
    def test_restart_continues(self):
        tmp = tempfile.NamedTemporaryFile(delete=False)
        tmp.close()
        try:
            s1 = reliable.SeqStore(tmp.name, start_base=1)
            vals1 = [s1.next() for _ in range(3)]
            self.assertEqual(vals1, [1, 2, 3])
            # 模拟重启：新的 SeqStore 读同一文件
            s2 = reliable.SeqStore(tmp.name, start_base=1)
            self.assertEqual(s2.next(), 4)
            self.assertEqual(s2.next(), 5)
        finally:
            os.unlink(tmp.name)

    def test_missing_file_uses_base(self):
        s = reliable.SeqStore("/nonexistent_dir_xyz/seq.txt", start_base=100)
        self.assertEqual(s.next(), 100)


class TestMonotonicClock(unittest.TestCase):
    def test_wall_jump_does_not_affect_ts(self):
        # 墙钟在运行中被"调回"，但 tick 单调，应生成单调递增 ts
        wall = {"v": 1000.0}
        tick = {"v": 0}
        clock = reliable.MonotonicClock(lambda: wall["v"], lambda: tick["v"], ticks_per_s=1000)
        tick["v"] = 0
        t0 = clock.now_ts()
        tick["v"] = 1000
        t1 = clock.now_ts()
        wall["v"] = 5.0  # 墙钟被大幅调回（NTP 跳变）
        tick["v"] = 2000
        t2 = clock.now_ts()
        self.assertAlmostEqual(t0, 1000.0)
        self.assertAlmostEqual(t1, 1001.0)
        self.assertAlmostEqual(t2, 1002.0)   # 仍按 tick 单调推进，不受墙钟回跳影响
        self.assertGreater(t2, t1 > 0 and t1 or 0)


class TestBackoff(unittest.TestCase):
    def test_non_blocking_progression(self):
        b = reliable.BackoffScheduler(min_s=1, max_s=8)
        self.assertTrue(b.should_attempt(0))
        b.on_failure(0)                 # 下次在 t=1
        self.assertFalse(b.should_attempt(0.5))
        self.assertTrue(b.should_attempt(1.0))
        b.on_failure(1.0)               # 退避翻倍，下次 t=3
        self.assertFalse(b.should_attempt(2.9))
        self.assertTrue(b.should_attempt(3.0))
        b.on_success()
        self.assertTrue(b.should_attempt(3.0))


class TestOutbox(unittest.TestCase):
    def test_bounded_fifo_drop_oldest(self):
        ob = reliable.Outbox(max_items=3)
        for i in range(5):
            ob.push(i)
        self.assertEqual(ob.snapshot(), [2, 3, 4])  # 丢弃最旧 0,1
        self.assertEqual(ob.peek(), 2)
        self.assertEqual(ob.pop(), 2)
        self.assertEqual(len(ob), 2)


class TestFlushOutbox(unittest.TestCase):
    def test_offline_then_recover_preserves_order(self):
        ob = reliable.Outbox(10)
        for i in range(4):
            ob.push({"n": i})
        online = {"v": False}
        sent_log = []

        def send(p):
            if not online["v"]:
                return False  # 断网：暂时失败
            sent_log.append(p["n"])
            return True

        sent, dropped, stopped = reliable.flush_outbox(ob, send)
        self.assertEqual(sent, 0)
        self.assertTrue(stopped)
        self.assertEqual(len(ob), 4)          # 全部保留
        online["v"] = True
        sent, dropped, stopped = reliable.flush_outbox(ob, send)
        self.assertEqual(sent, 4)
        self.assertEqual(sent_log, [0, 1, 2, 3])   # 按序补发
        self.assertEqual(len(ob), 0)

    def test_drop_permanent_error(self):
        ob = reliable.Outbox(10)
        ob.push({"bad": True})
        ob.push({"ok": True})
        result = {"bad": "drop", "ok": True}
        sent, dropped, stopped = reliable.flush_outbox(ob, lambda p: result["bad" if p.get("bad") else "ok"])
        self.assertEqual(dropped, 1)
        self.assertEqual(sent, 1)
        self.assertEqual(len(ob), 0)

    def test_exception_stops_without_loss(self):
        ob = reliable.Outbox(10)
        ob.push(1); ob.push(2)

        def send(p):
            raise OSError("boom")
        sent, dropped, stopped = reliable.flush_outbox(ob, send)
        self.assertEqual(sent, 0)
        self.assertTrue(stopped)
        self.assertEqual(len(ob), 2)


class TestFixedStep(unittest.TestCase):
    def test_no_drift(self):
        # 50Hz，tick=1000/s -> period=20 tick。每次 step 后 deadline 应精确前进 period（无累积漂移）
        s = reliable.FixedStepScheduler(1000, 50, start_ticks=0)
        prev = s.expected_deadline()
        for _ in range(100):
            s.step(0)  # 假设不真正 sleep（now 不动）
            cur = s.expected_deadline()
            self.assertAlmostEqual(cur - prev, 20.0, places=3)
            prev = cur

    def test_first_sleep_is_period(self):
        s = reliable.FixedStepScheduler(1000, 50, start_ticks=0)
        self.assertAlmostEqual(s.step(0), 20)

    def test_lag_resync(self):
        s = reliable.FixedStepScheduler(1000, 50, start_ticks=0)
        # now 远超 deadline，触发重同步，不返回负睡眠
        sleep = s.step(10_000)
        self.assertEqual(sleep, 0)
        self.assertGreater(s.expected_deadline(), 10_000)


if __name__ == "__main__":
    unittest.main()
