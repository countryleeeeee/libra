"""独立的固定种子模拟器客户端（向已启动的服务端 HTTP 上报）。

用法：
    python -m app.sim_client --url http://127.0.0.1:8000 --token 演示令牌
按一次即可完整演示「静置→倾斜→振动→离线→恢复」。若服务端配置了
CAMPUSLAB_INGEST_TOKEN，需要 --token 传入相同值。
"""
import argparse
import json
import time
import urllib.error
import urllib.request

from .simulator import Simulator


def post(url, payload, token=None):
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Device-Token", token)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    ap = argparse.ArgumentParser(description="CampusLab 固定种子模拟器")
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--token", default=None)
    ap.add_argument("--tick", type=float, default=0.3, help="每虚拟秒真实间隔（秒）")
    args = ap.parse_args()

    sim = Simulator()
    ingest_url = args.url.rstrip("/") + "/api/ingest"
    print(f"模拟设备 {sim.device_id} 开始向 {ingest_url} 上报 (source=sim)")
    while not sim.done():
        phase, samples, should_report = sim.next_batch()
        if phase is None:
            break
        if should_report:
            try:
                res = post(ingest_url, sim.build_payload(samples), args.token)
                print(f"[{phase['label']}] 上报 {len(samples)} 条, 新增事件 {len(res.get('new_events', []))}")
            except urllib.error.HTTPError as e:
                print(f"[{phase['label']}] 上报失败 HTTP {e.code}: {e.read().decode()}")
            except urllib.error.URLError as e:
                print(f"[{phase['label']}] 网络错误(将退避): {e}")
            time.sleep(args.tick)
        else:
            print(f"[{phase['label']}] 模拟设备离线，暂停上报...")
            time.sleep(max(0.4, min(1.4, 8.0 / 6.0)))
    print("模拟演示结束。")


if __name__ == "__main__":
    main()
