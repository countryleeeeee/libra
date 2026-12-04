"""HTTP 服务：基于标准库 http.server，零第三方依赖。

启动：python -m app.server   （或 python run.py）
"""
import csv
import io
import json
import os
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import config
from .logic import ValidationError
from .service import Service, TokenError

SERVICE = None
_OFFLINE_THREAD_STARTED = False


def _json(handler, status, obj):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Access-Control-Allow-Headers", "Content-Type, X-Device-Token")
    handler.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
    handler.end_headers()
    handler.wfile.write(body)


def _csv_response(handler, filename, headers, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    for r in rows:
        w.writerow(r)
    body = buf.getvalue().encode("utf-8-sig")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/csv; charset=utf-8")
    handler.send_header("Content-Disposition", f"attachment; filename={filename}")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.end_headers()
    handler.wfile.write(body)


class Handler(BaseHTTPRequestHandler):
    server_version = "CampusLab/1.0"

    def log_message(self, fmt, *args):
        pass

    # ---------- helpers ----------
    def _read_json(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b""
        if not raw:
            return None
        return json.loads(raw.decode("utf-8"))

    def _query(self):
        parsed = urllib.parse.urlparse(self.path)
        return parsed.path, urllib.parse.parse_qs(parsed.query)

    def _token(self):
        return self.headers.get("X-Device-Token")

    # ---------- verbs ----------
    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Device-Token")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.end_headers()

    def do_GET(self):
        path, q = self._query()
        try:
            if path == "/" or path == "/index.html":
                return self._serve_static("index.html")
            if path.startswith("/static/"):
                return self._serve_static(path[len("/static/"):])
            if path == "/api/health":
                return _json(self, 200, {"ok": True, "time": time.time()})
            if path == "/api/system/info":
                return _json(self, 200, SERVICE.info())
            if path == "/api/state":
                return _json(self, 200, SERVICE.state())
            if path == "/api/devices":
                return _json(self, 200, {"devices": SERVICE.devices()})
            if path == "/api/config":
                return _json(self, 200, SERVICE.db.get_config())
            if path == "/api/demo/status":
                return _json(self, 200, SERVICE.demo_status())
            if path == "/api/events":
                device_id = q.get("device_id", [None])[0]
                status = q.get("status", [None])[0]
                etype = q.get("type", [None])[0]
                return _json(self, 200, {"events": SERVICE.events(device_id, status, etype)})
            if path.startswith("/api/devices/") and path.endswith("/series"):
                did = urllib.parse.unquote(path[len("/api/devices/"):-len("/series")])
                ts_from = float(q["from"][0]) if "from" in q else None
                ts_to = float(q["to"][0]) if "to" in q else None
                limit = int(q.get("limit", ["2000"])[0])
                return _json(self, 200, {"series": SERVICE.series(did, ts_from, ts_to, limit)})
            if path.startswith("/api/devices/"):
                did = urllib.parse.unquote(path[len("/api/devices/"):])
                dev = SERVICE.db.get_device(did)
                if not dev:
                    return _json(self, 404, {"error": "设备不存在"})
                return _json(self, 200, SERVICE.device_view(dev))
            if path == "/api/export/events.csv":
                return self._export_events(q)
            if path == "/api/export/readings.csv":
                return self._export_readings(q)
            return _json(self, 404, {"error": "未知接口"})
        except (ValueError, KeyError) as exc:
            return _json(self, 400, {"error": f"参数错误: {exc}"})
        except Exception as exc:  # noqa: BLE001
            return _json(self, 500, {"error": f"服务器错误: {exc}"})

    def do_POST(self):
        path, q = self._query()
        try:
            if path == "/api/ingest":
                payload = self._read_json()
                result = SERVICE.ingest(payload, token=self._token())
                return _json(self, 200, {"ok": True, **result})
            if path.startswith("/api/events/") and path.endswith("/ack"):
                eid = int(path[len("/api/events/"):-len("/ack")])
                body = self._read_json() or {}
                ev, err = SERVICE.ack_event(eid, body.get("operator", "值班员"), body.get("note"))
                if err:
                    return _json(self, 409, {"error": err})
                return _json(self, 200, {"ok": True, "event": ev})
            if path.startswith("/api/events/") and path.endswith("/close"):
                eid = int(path[len("/api/events/"):-len("/close")])
                body = self._read_json() or {}
                ev, err = SERVICE.close_event(eid, body.get("operator", "值班员"), body.get("note"))
                if err:
                    return _json(self, 409, {"error": err})
                return _json(self, 200, {"ok": True, "event": ev})
            if path.startswith("/api/events/") and path.endswith("/note"):
                eid = int(path[len("/api/events/"):-len("/note")])
                body = self._read_json() or {}
                ev, err = SERVICE.note_event(eid, body.get("operator", "值班员"), body.get("note"))
                if err:
                    return _json(self, 400, {"error": err})
                return _json(self, 200, {"ok": True, "event": ev})
            if path == "/api/config":
                body = self._read_json() or {}
                return _json(self, 200, SERVICE.db.update_config(body))
            if path == "/api/demo/start":
                ok, msg = SERVICE.start_demo()
                return _json(self, 200 if ok else 409, {"ok": ok, "message": msg})
            if path == "/api/demo/reset":
                try:
                    removed = SERVICE.reset_demo()
                except RuntimeError as exc:
                    return _json(self, 409, {"error": str(exc)})
                return _json(self, 200, {"ok": True, "removed_devices": removed})
            return _json(self, 404, {"error": "未知接口"})
        except TokenError as exc:
            return _json(self, 401, {"error": str(exc)})
        except ValidationError as exc:
            return _json(self, 400, {"error": str(exc)})
        except (ValueError, json.JSONDecodeError) as exc:
            return _json(self, 400, {"error": f"请求体解析失败: {exc}"})
        except Exception as exc:  # noqa: BLE001
            return _json(self, 500, {"error": f"服务器错误: {exc}"})

    # ---------- static & export ----------
    def _serve_static(self, rel):
        safe = os.path.normpath(rel).lstrip("/")
        full = os.path.join(config.STATIC_DIR, safe)
        if not full.startswith(config.STATIC_DIR) or not os.path.isfile(full):
            return _json(self, 404, {"error": "文件不存在"})
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
        }.get(os.path.splitext(full)[1], "application/octet-stream")
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _export_events(self, q):
        device_id = q.get("device_id", [None])[0]
        status = q.get("status", [None])[0]
        evs = SERVICE.events(device_id, status, None)
        type_map = {"tilt": "倾斜", "vibration": "快速振动", "offline": "设备离线"}
        status_map = {"pending": "待处理", "acknowledged": "已确认", "closed": "已关闭"}
        headers = ["事件ID", "设备ID", "来源", "类型", "严重度", "状态",
                   "开始时间", "检测时间", "确认时间", "关闭时间", "处置记录"]
        rows = []
        for e in evs:
            disp = "; ".join(
                f"{d['action']}@{time.strftime('%H:%M:%S', time.localtime(d['created_at']))}"
                for d in e.get("dispositions", [])
            )
            rows.append([
                e["event_id"], e["device_id"], "", type_map.get(e["type"], e["type"]),
                e["severity"], status_map.get(e["status"], e["status"]),
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["started_at"])),
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["detected_at"])),
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["acknowledged_at"])) if e["acknowledged_at"] else "",
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(e["closed_at"])) if e["closed_at"] else "",
                disp,
            ])
        return _csv_response(self, "events.csv", headers, rows)

    def _export_readings(self, q):
        device_id = q.get("device_id", [None])[0]
        if not device_id:
            return _json(self, 400, {"error": "需要 device_id"})
        ts_from = float(q["from"][0]) if "from" in q else None
        ts_to = float(q["to"][0]) if "to" in q else None
        data = SERVICE.series(device_id, ts_from, ts_to, limit=100000)
        headers = ["设备ID", "时间", "ax(g)", "ay(g)", "az(g)", "倾角(deg)", "振动(g)"]
        rows = [[device_id, d["ts"], d["ax"], d["ay"], d["az"], d["tilt"], d["vibration"]]
                for d in data]
        return _csv_response(self, f"readings_{device_id}.csv", headers, rows)


def _offline_watchdog():
    while True:
        try:
            if SERVICE is not None:
                SERVICE.engine.check_offline()
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2.0)


def build_server(host=None, port=None):
    global SERVICE, _OFFLINE_THREAD_STARTED
    if SERVICE is None:
        SERVICE = Service()
    if not _OFFLINE_THREAD_STARTED:
        t = threading.Thread(target=_offline_watchdog, daemon=True)
        t.start()
        _OFFLINE_THREAD_STARTED = True
    httpd = ThreadingHTTPServer((host or config.HOST, port or config.PORT), Handler)
    return httpd


def main():
    httpd = build_server()
    host, port = httpd.server_address
    local_only = config.HOST in ("127.0.0.1", "localhost")
    shown = "127.0.0.1" if local_only else host
    print(f"仪安 CampusLab {config.APP_VERSION} 服务已启动: http://{shown}:{port}/")
    if local_only:
        print("绑定模式: 仅本机可访问 (127.0.0.1)。异地真机联调请设 CAMPUSLAB_HOST=0.0.0.0")
    else:
        print(f"绑定模式: 对外监听 {host}:{port}（请自行评估网络暴露风险，本任务未做公网部署）")
    print(f"数据库: {SERVICE.db.path}")
    print(f"设备令牌校验: {'开启' if config.INGEST_TOKEN else '关闭(演示模式)'}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭...")
        httpd.shutdown()


if __name__ == "__main__":
    main()
