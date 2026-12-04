"""设备端可靠性核心（纯逻辑，不依赖 machine / network）。

设计目的：把可在 CPython 中测试的关键算法与硬件适配分离。
- SeqStore         持久化单调序号，重启后继续增长（避免 device_id+seq 去重冲突）
- MonotonicClock   以启动墙钟为锚、用单调 tick 推进时间戳（NTP 跳变不影响曲线/持续时长）
- BackoffScheduler 非阻塞指数退避（只推迟下次尝试，不阻塞采样）
- Outbox           有界 FIFO 缓冲（断网缓存、满则丢最旧）
- flush_outbox     按序补发（FIFO），网络失败即停、永久性错误丢弃
- FixedStepScheduler 基于 tick 的固定步长节拍，deadline 递增避免累积漂移

注意：Wi-Fi/传感器/看门狗等硬件行为无法在本沙箱验证，一律标记为「待真机测试」。
"""


class SeqStore:
    """持久化单调序号。重启后读取上次值继续递增，保证 (device_id, seq) 不撞车。"""

    def __init__(self, path, start_base=1, read_fn=None, write_fn=None):
        self.path = path
        self._read = read_fn or self._default_read
        self._write = write_fn or self._default_write
        self._next = self._load(start_base)

    @staticmethod
    def _default_read(path):
        try:
            with open(path, "r") as f:
                return f.read().strip()
        except OSError:
            return None

    @staticmethod
    def _default_write(path, value):
        try:
            with open(path, "w") as f:
                f.write(str(value))
        except OSError:
            pass

    def _load(self, start_base):
        raw = self._read(self.path)
        if raw is None or raw == "":
            return int(start_base)
        try:
            v = int(raw)
            return v if v >= int(start_base) else int(start_base)
        except (ValueError, TypeError):
            return int(start_base)

    def next(self):
        v = self._next
        self._next += 1
        self._write(self.path, self._next)
        return v

    @property
    def current(self):
        return self._next


class MonotonicClock:
    """单调时间戳：wall 仅用于启动锚点，之后由单调 tick 推进。

    这样运行中即使 NTP 把墙钟前后调整，生成的 ts 仍单调、间隔准确，
    不会污染趋势曲线，也不会破坏后端「持续窗口」的时间累计。
    """

    def __init__(self, wall_fn, ticks_fn, ticks_per_s=1000):
        self._wall = wall_fn
        self._ticks = ticks_fn
        self._tps = ticks_per_s
        self._base_wall = wall_fn()
        self._base_ticks = ticks_fn()

    def now_ts(self, ticks=None):
        t = self._ticks() if ticks is None else ticks
        delta = t - self._base_ticks
        if delta < 0:  # tick 回绕保护：视为 0，避免负时间
            delta = 0
        return self._base_wall + delta / self._tps


class BackoffScheduler:
    """非阻塞指数退避：只记录下次允许尝试时间，不 sleep，采样循环可继续。"""

    def __init__(self, min_s=1.0, max_s=30.0):
        self.min_s = float(min_s)
        self.max_s = float(max_s)
        self.current = float(min_s)
        self.next_at = 0.0

    def should_attempt(self, now):
        return now >= self.next_at

    def on_success(self):
        self.current = self.min_s
        self.next_at = 0.0

    def on_failure(self, now):
        self.next_at = now + self.current
        self.current = min(self.max_s, self.current * 2)
        return self.current


class Outbox:
    """有界 FIFO 缓冲；超过上限丢弃最旧（有界缓存）。"""

    def __init__(self, max_items):
        self.max_items = int(max_items)
        self._items = []

    def push(self, item):
        self._items.append(item)
        dropped = 0
        while len(self._items) > self.max_items:
            self._items.pop(0)
            dropped += 1
        return dropped

    def peek(self):
        return self._items[0] if self._items else None

    def pop(self):
        return self._items.pop(0) if self._items else None

    def __len__(self):
        return len(self._items)

    def snapshot(self):
        return list(self._items)


def flush_outbox(outbox, send_fn, max_batches=None):
    """按 FIFO 顺序补发。

    send_fn(payload) 返回值约定：
      True    成功，出队
      'drop'  永久性错误（如 4xx），出队丢弃，继续
      False / 抛异常  暂时性失败，停止本轮（保留，稍后重试）
    返回 (sent, dropped, stopped)。
    """
    sent = dropped = count = 0
    stopped = False
    while len(outbox) > 0:
        if max_batches is not None and count >= max_batches:
            break
        payload = outbox.peek()
        try:
            result = send_fn(payload)
        except Exception:  # noqa: BLE001
            stopped = True
            break
        if result is True:
            outbox.pop()
            sent += 1
        elif result == "drop":
            outbox.pop()
            dropped += 1
        else:
            stopped = True
            break
        count += 1
    return sent, dropped, stopped


class FixedStepScheduler:
    """基于 tick 的固定步长节拍。

    deadline 每次按 period 递增（而非 now+period），因此睡眠/取整误差不会累积漂移；
    若落后超过 max_lag 个周期（长时间卡顿），重同步到 now+period 防止疯狂追赶。
    """

    def __init__(self, ticks_per_s, rate_hz, start_ticks, max_lag_periods=5):
        self.tps = float(ticks_per_s)
        self.period = self.tps / float(rate_hz)
        self.deadline = start_ticks + self.period
        self.max_lag = self.period * max_lag_periods

    def step(self, now_ticks):
        sleep = self.deadline - now_ticks
        self.deadline += self.period
        if now_ticks - self.deadline > self.max_lag:
            self.deadline = now_ticks + self.period
        return sleep if sleep > 0 else 0

    def expected_deadline(self):
        return self.deadline
