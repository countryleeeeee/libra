# 部署步骤与配置样例

> 本任务**未进行公网部署，也未开通或购买任何云资源**。以下为可复现的部署准备步骤，
> 供后续在有权限时执行；当前验收在**本地私有运行**完成。

## 1. 本地运行（已实际验证）

```bash
# 环境：Python 3.10+（实测 3.12.5），零第三方依赖
python run.py
# 打开 http://127.0.0.1:8000/
```

可选环境变量（见 `.env.example`）：

| 变量 | 默认 | 说明 |
|------|------|------|
| `CAMPUSLAB_PORT` | 8000 | 监听端口 |
| `CAMPUSLAB_HOST` | 127.0.0.1 | 默认仅接受本机访问 |
| `CAMPUSLAB_INGEST_TOKEN` | 空 | 设备令牌；为空则不校验（演示模式） |
| `CAMPUSLAB_DB` | ./data/campuslab.db | 数据库路径 |
| `CAMPUSLAB_DATA_DIR` | ./data | 数据目录 |

示例（开启令牌校验）：

```bash
CAMPUSLAB_INGEST_TOKEN=demo-secret python run.py
# 设备上报需带 header: X-Device-Token: demo-secret
```

## 2. 私有预览（本地 / 内网）

- 本地：直接访问 `http://127.0.0.1:8000/`。
- 内网真机联调：在可信局域网显式设置 `CAMPUSLAB_HOST=0.0.0.0`，并启用设备令牌，ESP32 用 `http://<电脑局域网IP>:8000` 上报；确保同一 Wi-Fi 且防火墙放行端口。
- 如需临时内网穿透/预览，可用你自己已有的环境工具；本任务不代为开通公网资源。

## 3. 华为云 ECS 部署步骤（准备，未执行）

> 说明：以下步骤仅作为部署预案，**未在本任务中实际执行**，也未购买 ECS 实例。

1. 准备 ECS（若已有可用实例）：Linux（如 openEuler/Ubuntu），安全组放行 8000（或经 Nginx 反代 80/443）。
2. 上传代码（示例，二选一）：
   ```bash
   # 方式A：scp
   scp -r ./campuslab user@ecs:/opt/campuslab
   # 方式B：在 ECS 上 git clone 你自己的私有仓库
   ```
3. 依赖：仅需系统 Python3，无需 pip 安装第三方包。
4. 配置环境变量（写入 systemd 或 `.env`，勿提交真实密钥）：
   ```bash
   export CAMPUSLAB_INGEST_TOKEN='<强随机令牌>'
   export CAMPUSLAB_PORT=8000
   ```
5. 启动（示例 systemd 单元 `/etc/systemd/system/campuslab.service`）：
   ```ini
   [Unit]
   Description=CampusLab Instrument Inspection
   After=network.target

   [Service]
   WorkingDirectory=/opt/campuslab
   Environment=CAMPUSLAB_INGEST_TOKEN=CHANGE_ME
   Environment=CAMPUSLAB_PORT=8000
   ExecStart=/usr/bin/python3 /opt/campuslab/run.py
   Restart=on-failure

   [Install]
   WantedBy=multi-user.target
   ```
   ```bash
   sudo systemctl daemon-reload && sudo systemctl enable --now campuslab
   ```
6. 反向代理（可选，Nginx）：
   ```nginx
   server {
     listen 80;
     server_name _;
     location / { proxy_pass http://127.0.0.1:8000; proxy_set_header Host $host; }
   }
   ```
7. 数据持久化：把 `CAMPUSLAB_DB` 指向持久磁盘目录，并定期备份 `campuslab.db`。

## 4. CodeArts 内运行 / 预览（准备）

- 本工程在码道工作区内可直接 `python run.py` 运行；预览地址取决于你自己的码道/沙箱环境。
- 若你的环境提供私有预览端口转发，可将 8000 端口暴露为私有预览并访问首页验证；本任务未声明任何公网地址。
- 建议在 CI/流水线中把 `python -m unittest discover -s tests -v` 与 `python tests/smoke_http.py` 作为验收步骤。

## 5. 真机接入配置样例

`firmware/config.example.py` → 复制为 `firmware/config.py`：

```python
WIFI_SSID = "YOUR_WIFI_SSID"
WIFI_PASS = "YOUR_WIFI_PASSWORD"      # 示例占位
SERVER_URL = "http://192.168.1.10:8000"
DEVICE_TOKEN = "REPLACE_WITH_DEVICE_TOKEN"   # 与 CAMPUSLAB_INGEST_TOKEN 一致
DEVICE_ID = "campuslab-real-01"
SOURCE = "real"
ADXL_ADDR = 0x53        # ALT_ADDRESS 接高时改 0x1D
I2C_SDA = 21
I2C_SCL = 22
```

> 真机 `SOURCE="real"`，模拟器 `source="sim"`，两者在界面与数据层严格隔离。

## 6. 升级/回滚

- 数据库为单文件，升级前备份 `data/campuslab.db`。
- 回滚直接还原代码与备份数据库即可。
