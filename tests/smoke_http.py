"""HTTP 端到端冒烟脚本：连接一个正在运行的服务实例，验证完整验收链路。

用法：
    python run.py            # 终端 A 启动服务
    python tests/smoke_http.py [base_url]   # 终端 B 运行冒烟

验证点：
- 首页可访问、健康检查
- 坏数据被拒绝（400）
- 模拟演示驱动真实事件（静置→倾斜→振动→离线→恢复）
- 事件处置（确认/关闭）后刷新仍保留
- CSV 导出
- 真机/模拟以 source 隔离
"""
import json
import sys
import time
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
results = []


def check(name, ok, extra=""):
    results.append((name, ok, extra))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {extra}")


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return r.status, r.read()


def post(path, payload, headers=None):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def samples(seq0, ts0, n, tilt=1.0, vib=0.02):
    return [{"seq": seq0 + i, "ts": ts0 + i * 0.5, "ax": 0.0, "ay": 0.0, "az": 1.0,
             "tilt": tilt, "vibration": vib} for i in range(n)]


def main():
    print(f"冒烟目标: {BASE}\n" + "=" * 60)

    # 1. 健康 & 首页
    try:
        s, b = get("/api/health")
        check("健康检查", s == 200 and json.loads(b)["ok"])
    except Exception as e:  # noqa: BLE001
        check("健康检查", False, str(e)); return finish()
    s, b = get("/")
    check("首页可访问且含标题", s == 200 and "CampusLab" in b.decode("utf-8"))

    # 2. 坏数据拒绝
    s1, _ = post("/api/ingest", {"device_id": "x", "source": "sim", "samples": []})
    s2, _ = post("/api/ingest", {"device_id": "x", "source": "sim",
                                 "samples": [{"seq": 0, "ts": 1, "ax": 999, "ay": 0, "az": 1, "tilt": 0, "vibration": 0}]})
    check("坏数据被拒绝(400)", s1 == 400 and s2 == 400, f"empty={s1}, oob={s2}")

    # 3. 真机/模拟隔离：先注入一个 real 设备
    post("/api/ingest", {"device_id": "smoke-real-01", "source": "real", "samples": samples(0, 0.0, 3)})
    s, b = get("/api/devices")
    devs = {d["device_id"]: d for d in json.loads(b)["devices"]}
    check("真机设备登记(source=real)", "smoke-real-01" in devs and devs["smoke-real-01"]["source"] == "real")

    # 4. 启动模拟演示并等待完成
    post("/api/demo/reset", {})
    s, res = post("/api/demo/start", {})
    check("模拟演示已启动", s == 200 and res.get("ok"))
    finished = False
    for _ in range(160):
        time.sleep(0.4)
        s, b = get("/api/demo/status")
        st = json.loads(b)
        if not st["running"]:
            finished = True
            break
    check("模拟演示运行完成", finished, st.get("message", ""))

    # 5. 检查模拟设备与事件
    s, b = get("/api/state")
    state = json.loads(b)
    sim_devs = [d for d in state["devices"] if d["source"] == "sim"]
    check("模拟设备已生成且标记 source=sim", len(sim_devs) >= 1,
          "ids=" + ",".join(d["device_id"] for d in sim_devs))
    etypes = {e["type"] for e in state["events"] if e["device_id"].startswith("campuslab-sim")}
    check("产生倾斜/振动/离线事件", {"tilt", "vibration", "offline"} <= etypes, f"types={sorted(etypes)}")

    # 6. 处置：确认并关闭一个待处理事件，刷新后保留
    pending = [e for e in state["events"] if e["status"] == "pending"]
    if pending:
        eid = pending[0]["id"]
        s, res = post(f"/api/events/{eid}/ack", {"operator": "冒烟值班员", "note": "到场查看"})
        check("事件确认成功", s == 200 and res["event"]["status"] == "acknowledged")
        s, res = post(f"/api/events/{eid}/close", {"operator": "冒烟值班员", "note": "已复位"})
        check("事件关闭成功", s == 200 and res["event"]["status"] == "closed")
        s, b = get("/api/state")
        found = [e for e in json.loads(b)["events"] if e["id"] == eid]
        ok = found and found[0]["status"] == "closed" and len(found[0]["dispositions"]) >= 2
        check("处置记录刷新后保留", bool(ok))
    else:
        check("处置：存在可处理事件", False, "无 pending 事件")

    # 7. CSV 导出
    s, b = get("/api/export/events.csv")
    check("CSV 导出可用", s == 200 and "事件ID" in b.decode("utf-8-sig"))

    # 8. 隔离校验：重置 sim 不影响 real
    post("/api/demo/reset", {})
    s, b = get("/api/devices")
    devs = {d["device_id"] for d in json.loads(b)["devices"]}
    check("重置模拟后真机数据仍保留", "smoke-real-01" in devs and not any(d.startswith("campuslab-sim") for d in devs))

    return finish()


def finish():
    total = len(results)
    passed = sum(1 for _, ok, _ in results if ok)
    print("=" * 60)
    print(f"冒烟结果: {passed}/{total} 通过")
    return 0 if passed == total else 1


if __name__ == "__main__":
    sys.exit(main())
