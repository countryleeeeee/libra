"""SQLite 数据访问层。

设计要点：
- 单连接 + 可重入锁，配合 ThreadingHTTPServer 多线程访问。
- WAL 模式提升并发读性能。
- readings 以 (device_id, seq) 唯一约束实现重复上报去重。
- events 以 (device_id, event_id) 唯一约束实现事件幂等去重。
- 所有写操作保存服务端接收时间，离线/心跳判定以服务端时间为准。
"""
import json
import os
import sqlite3
import threading
import time

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    device_id       TEXT PRIMARY KEY,
    source          TEXT NOT NULL DEFAULT 'unknown',
    name            TEXT,
    last_report_at  REAL,
    last_sample_ts  REAL,
    first_seen_at   REAL,
    meta            TEXT
);

CREATE TABLE IF NOT EXISTS readings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id   TEXT NOT NULL,
    source      TEXT NOT NULL,
    seq         INTEGER NOT NULL,
    ts          REAL NOT NULL,
    received_at REAL NOT NULL,
    ax          REAL, ay REAL, az REAL,
    tilt        REAL, vibration REAL,
    UNIQUE (device_id, seq)
);
CREATE INDEX IF NOT EXISTS idx_readings_device_ts ON readings(device_id, ts);

CREATE TABLE IF NOT EXISTS events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id       TEXT NOT NULL,
    event_id        TEXT NOT NULL,
    type            TEXT NOT NULL,
    severity        TEXT NOT NULL DEFAULT 'warning',
    status          TEXT NOT NULL DEFAULT 'pending',
    started_at      REAL NOT NULL,
    last_seen_at    REAL,
    detected_at     REAL NOT NULL,
    acknowledged_at REAL,
    closed_at       REAL,
    ack_by          TEXT,
    close_by        TEXT,
    detail          TEXT,
    UNIQUE (device_id, event_id)
);
CREATE INDEX IF NOT EXISTS idx_events_status ON events(status);
CREATE INDEX IF NOT EXISTS idx_events_device ON events(device_id);

CREATE TABLE IF NOT EXISTS dispositions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_pk    INTEGER NOT NULL,
    action      TEXT NOT NULL,
    operator    TEXT,
    note        TEXT,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_disp_event ON dispositions(event_pk);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


class Database:
    def __init__(self, path=None):
        self.path = path or config.DB_PATH
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(SCHEMA)
        self._conn.commit()
        self._seed_settings()

    def _seed_settings(self):
        with self._lock:
            for key, val in config.DEFAULT_CONFIG.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                    (key, json.dumps(val)),
                )
            self._conn.commit()

    # ---------- settings ----------
    def get_config(self):
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        cfg = dict(config.DEFAULT_CONFIG)
        for r in rows:
            try:
                cfg[r["key"]] = json.loads(r["value"])
            except (ValueError, TypeError):
                pass
        return cfg

    def update_config(self, updates):
        with self._lock:
            for key, val in updates.items():
                if key not in config.DEFAULT_CONFIG:
                    continue
                self._conn.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, json.dumps(val)),
                )
            self._conn.commit()
        return self.get_config()

    # ---------- devices ----------
    def touch_device(self, device_id, source, name=None, sample_ts=None,
                     received_at=None, meta=None):
        received_at = received_at if received_at is not None else time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT device_id, source, meta FROM devices WHERE device_id=?",
                (device_id,),
            ).fetchone()
            if row is None:
                self._conn.execute(
                    "INSERT INTO devices(device_id, source, name, last_report_at, "
                    "last_sample_ts, first_seen_at, meta) VALUES(?,?,?,?,?,?,?)",
                    (device_id, source, name or device_id, received_at,
                     sample_ts, received_at, json.dumps(meta or {}, ensure_ascii=False)),
                )
            else:
                merged = {}
                try:
                    merged = json.loads(row["meta"] or "{}")
                except (ValueError, TypeError):
                    merged = {}
                if meta:
                    merged.update(meta)
                self._conn.execute(
                    "UPDATE devices SET last_report_at=?, "
                    "last_sample_ts=COALESCE(?, last_sample_ts), "
                    "name=COALESCE(?, name), source=?, meta=? WHERE device_id=?",
                    (received_at, sample_ts, name, row["source"] or source,
                     json.dumps(merged, ensure_ascii=False), device_id),
                )
            self._conn.commit()

    def set_device_online(self, device_id, online, ts=None):
        # online 状态以动态计算为准，这里仅保留扩展位（当前无独立列）
        pass

    def get_device(self, device_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM devices WHERE device_id=?", (device_id,)
            ).fetchone()
        return dict(row) if row else None

    def list_devices(self):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM devices ORDER BY device_id"
            ).fetchall()
        return [dict(r) for r in rows]

    def device_last_sample(self, device_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM readings WHERE device_id=? ORDER BY ts DESC, id DESC LIMIT 1",
                (device_id,),
            ).fetchone()
        return dict(row) if row else None

    # ---------- readings ----------
    def insert_readings(self, device_id, source, samples, received_at=None):
        """批量写入样本，返回新增样本列表（已去重的重复样本不计入）。"""
        received_at = received_at if received_at is not None else time.time()
        inserted = []
        with self._lock:
            cur = self._conn.cursor()
            for s in samples:
                cur.execute(
                    "INSERT OR IGNORE INTO readings"
                    "(device_id, source, seq, ts, received_at, ax, ay, az, tilt, vibration)"
                    " VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (device_id, source, s["seq"], s["ts"], received_at,
                     s["ax"], s["ay"], s["az"], s["tilt"], s["vibration"]),
                )
                if cur.rowcount == 1:
                    inserted.append(s)
            self._conn.commit()
        return inserted

    def query_series(self, device_id, ts_from=None, ts_to=None, limit=2000):
        sql = "SELECT ts, ax, ay, az, tilt, vibration FROM readings WHERE device_id=?"
        params = [device_id]
        if ts_from is not None:
            sql += " AND ts>=?"
            params.append(ts_from)
        if ts_to is not None:
            sql += " AND ts<=?"
            params.append(ts_to)
        sql += " ORDER BY ts ASC, id ASC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    # ---------- events ----------
    def create_event(self, device_id, event_id, etype, severity, started_at,
                     detected_at=None, detail=None):
        """幂等创建事件：device_id+event_id 已存在则返回 (existing, False)。"""
        detected_at = detected_at if detected_at is not None else time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE device_id=? AND event_id=?",
                (device_id, event_id),
            ).fetchone()
            if row is not None:
                return dict(row), False
            cur = self._conn.execute(
                "INSERT INTO events(device_id, event_id, type, severity, status, "
                "started_at, last_seen_at, detected_at, detail) VALUES(?,?,?,?,?,?,?,?,?)",
                (device_id, event_id, etype, severity, "pending",
                 started_at, started_at, detected_at,
                 json.dumps(detail or {}, ensure_ascii=False)),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM events WHERE id=?", (cur.lastrowid,)
            ).fetchone()
        return dict(row), True

    def touch_event(self, event_pk, last_seen_at):
        with self._lock:
            self._conn.execute(
                "UPDATE events SET last_seen_at=? WHERE id=?", (last_seen_at, event_pk)
            )
            self._conn.commit()

    def get_event(self, event_pk):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE id=?", (event_pk,)
            ).fetchone()
        return dict(row) if row else None

    def get_event_by_eid(self, device_id, event_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE device_id=? AND event_id=?",
                (device_id, event_id),
            ).fetchone()
        return dict(row) if row else None

    def list_active_events(self, device_id=None, etype=None):
        sql = "SELECT * FROM events WHERE status IN ('pending','acknowledged')"
        params = []
        if device_id:
            sql += " AND device_id=?"
            params.append(device_id)
        if etype:
            sql += " AND type=?"
            params.append(etype)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def last_event_of_type(self, device_id, etype):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE device_id=? AND type=? "
                "ORDER BY started_at DESC LIMIT 1",
                (device_id, etype),
            ).fetchone()
        return dict(row) if row else None

    def list_events(self, device_id=None, status=None, etype=None, limit=200):
        sql = "SELECT * FROM events WHERE 1=1"
        params = []
        if device_id:
            sql += " AND device_id=?"
            params.append(device_id)
        if status:
            sql += " AND status=?"
            params.append(status)
        if etype:
            sql += " AND type=?"
            params.append(etype)
        sql += " ORDER BY detected_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def transition_event(self, event_pk, target_status, operator=None, note=None,
                         ts=None):
        """状态流转 pending→acknowledged→closed，写处置记录与时间戳。"""
        ts = ts if ts is not None else time.time()
        order = {"pending": 0, "acknowledged": 1, "closed": 2}
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM events WHERE id=?", (event_pk,)
            ).fetchone()
            if row is None:
                return None, "事件不存在"
            cur_status = row["status"]
            if target_status not in order:
                return None, "非法目标状态"
            if order[target_status] < order[cur_status]:
                return None, "不允许回退状态"
            if target_status == cur_status:
                return dict(row), "状态未变化"
            sets = ["status=?"]
            params = [target_status]
            if target_status == "acknowledged":
                sets.append("acknowledged_at=?")
                params.append(ts)
                sets.append("ack_by=?")
                params.append(operator)
            elif target_status == "closed":
                sets.append("closed_at=?")
                params.append(ts)
                sets.append("close_by=?")
                params.append(operator)
                if cur_status == "pending":
                    sets.append("acknowledged_at=?")
                    params.append(ts)
            params.append(event_pk)
            self._conn.execute(
                "UPDATE events SET " + ", ".join(sets) + " WHERE id=?", params
            )
            action = "acknowledge" if target_status == "acknowledged" else "close"
            self._conn.execute(
                "INSERT INTO dispositions(event_pk, action, operator, note, created_at)"
                " VALUES(?,?,?,?,?)",
                (event_pk, action, operator, note, ts),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM events WHERE id=?", (event_pk,)
            ).fetchone()
        return dict(row), None

    def add_note(self, event_pk, operator, note, ts=None):
        ts = ts if ts is not None else time.time()
        with self._lock:
            self._conn.execute(
                "INSERT INTO dispositions(event_pk, action, operator, note, created_at)"
                " VALUES(?,?,?,?,?)",
                (event_pk, "note", operator, note, ts),
            )
            self._conn.commit()

    def list_dispositions(self, event_pk):
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM dispositions WHERE event_pk=? ORDER BY created_at ASC, id ASC",
                (event_pk,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---------- maintenance ----------
    def reset_source(self, source):
        """清空指定来源（sim/real）的数据，用于演示重置。"""
        with self._lock:
            devs = self._conn.execute(
                "SELECT device_id FROM devices WHERE source=?", (source,)
            ).fetchall()
            ids = [d["device_id"] for d in devs]
            for did in ids:
                ev_rows = self._conn.execute(
                    "SELECT id FROM events WHERE device_id=?", (did,)
                ).fetchall()
                for ev in ev_rows:
                    self._conn.execute(
                        "DELETE FROM dispositions WHERE event_pk=?", (ev["id"],)
                    )
                self._conn.execute("DELETE FROM events WHERE device_id=?", (did,))
                self._conn.execute("DELETE FROM readings WHERE device_id=?", (did,))
                self._conn.execute("DELETE FROM devices WHERE device_id=?", (did,))
            self._conn.commit()
            return ids

    def close(self):
        with self._lock:
            self._conn.close()
