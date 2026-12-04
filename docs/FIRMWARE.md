# 固件接线、烧录与校准（MicroPython / ESP32 / ADXL345）

> ⚠️ **本任务未在真实 ESP32 + ADXL345 硬件上测试**（无实物）。以下为可复现的接线与烧录步骤，
> 供真机到位后执行；固件按常见 ADXL345 模块与 ESP32 编写。

## 1. 元件与接线

| ADXL345 | ESP32 | 说明 |
|---------|-------|------|
| VCC | 3.3V | 切勿接 5V |
| GND | GND | 共地 |
| SDA | GPIO21 | 常见默认 I2C SDA |
| SCL | GPIO22 | 常见默认 I2C SCL |
| CS  | 3.3V（拉高） | 使能 I2C 模式 |
| SDO | GND 或 3.3V | 决定 I2C 地址：GND→0x53，3.3V→0x1D |

> 地址说明：模块 `ALT_ADDRESS`/`SDO` 接地时为 **0x53**（默认）；接 3.3V 时为 **0x1D**。
> 固件 `config.ADXL_ADDR` 可按实际改为 `0x1D`。

## 2. 烧录 MicroPython 与固件

1. 用 `esptool` 给 ESP32 烧录 MicroPython 固件（选用带 `urequests` 的版本；若无 `urequests`，
   可在 Thonny 中手动上传 `urequests.py`，或改用 `socket` 自写 HTTP）。
2. 用 **Thonny** 连接开发板（选择正确串口）。
3. 上传以下文件到开发板根目录：
   - `adxl345.py`
   - `main.py`
   - `config.py`（由 `config.example.py` 复制并填写）
4. **配置校准参数**（`config.py`）：
   ```python
   WIFI_SSID = "YOUR_WIFI_SSID"
   WIFI_PASS = "YOUR_WIFI_PASSWORD"     # 占位
   SERVER_URL = "http://<后端IP>:8000"
   DEVICE_TOKEN = "REPLACE_WITH_DEVICE_TOKEN"
   DEVICE_ID = "campuslab-real-01"
   SOURCE = "real"
   ADXL_ADDR = 0x53
   I2C_SDA = 21
   I2C_SCL = 22
   SAMPLE_HZ = 50
   REPORT_INTERVAL_S = 1
   BASELINE_SECONDS = 5
   ```
5. 运行 `main.py`。观察串口日志：
   - `Wi-Fi 已连接`
   - `开始姿态基线校准，请保持仪器静置 5 秒...` → `基线完成`
   - `上报成功 seq=...`

## 3. 开机姿态基线校准

固件在启动时按 `BASELINE_SECONDS` 秒静置采样，求三轴重力均值作为基线 `(bx,by,bz)`。
之后每帧计算当前重力向量与基线的夹角作为**相对倾角**。因此：
- 校准期间**必须保持仪器静止且处于正常安装姿态**；
- 校准值会随 `main.py` 重启而重置，搬迁后重新上电即重新校准。

## 4. 采样与上报

- 以 `SAMPLE_HZ`（默认 50Hz）采样。
- 每 `REPORT_INTERVAL_S`（默认 1s）聚合一条样本：
  - `tilt`：该秒平均相对倾角；
  - `vibration`：该秒合加速度幅值的标准差（动态振动指标）；
  - `ax,ay,az`：该秒最后一次读数。
- `seq` 单调递增，供后端 `(device_id, seq)` 去重。

## 5. 断网退避与有界缓存

- 上报失败时指数退避（`BACKOFF_MIN_S`→`BACKOFF_MAX_S`）。
- 失败批次进入 `cache`，最多 `CACHE_MAX_BATCHES`（默认 120）条，超出丢弃最旧（有界）。
- 网络恢复后按序补传；`400/401` 类被拒批次直接丢弃，避免死循环。
- **注意**：后端离线判定基于服务端接收时间，补传旧样本不会把设备误判为在线；补传样本仅用于时序展示。

## 6. 本地无硬件自测

没有硬件时，用项目内置模拟器验证整链路：

```bash
python run.py                         # 终端A：启动后端
python -m app.sim_client              # 终端B：以 source=sim 模拟上报
```

或直接在前端点击「开始模拟演示」。模拟数据与真机数据以 `source` 隔离，界面标注来源。

## 7. 真机常见问题

- `ADXL345 未找到 (DEVID=...)`：检查接线、3.3V 供电、CS 拉高、地址 0x53/0x1D。
- 上报 `401`：`DEVICE_TOKEN` 与后端 `CAMPUSLAB_INGEST_TOKEN` 不一致。
- 上报 `400`：检查数值是否越界/非有限；确认 `source` 为 `real`。
- 连不上后端：确认同一局域网、`SERVER_URL` 用电脑局域网 IP、防火墙放行端口。
