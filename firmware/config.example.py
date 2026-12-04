# 复制为 config.py 后按实际填写。切勿提交真实密码/令牌到仓库。

# ---- Wi-Fi（示例占位，请替换）----
WIFI_SSID = "YOUR_WIFI_SSID"
WIFI_PASS = "YOUR_WIFI_PASSWORD"

# ---- 后端接入（示例占位）----
# 真机联调时指向你的后端地址，例如 http://192.168.1.10:8000
SERVER_URL = "http://192.168.1.10:8000"
INGEST_PATH = "/api/ingest"
# 与后端环境变量 CAMPUSLAB_INGEST_TOKEN 保持一致；后端未配置时留空
DEVICE_TOKEN = "REPLACE_WITH_DEVICE_TOKEN"

# ---- 设备身份（真机与模拟数据隔离）----
DEVICE_ID = "campuslab-real-01"
SOURCE = "real"

# ---- ADXL345 / 采样 ----
ADXL_ADDR = 0x53        # ALT_ADDRESS 接高电平时改为 0x1D
I2C_SDA = 21
I2C_SCL = 22
I2C_FREQ = 400000
SAMPLE_HZ = 50          # 目标采样率
REPORT_INTERVAL_S = 1   # 每 1 秒聚合上报一次
BASELINE_SECONDS = 5    # 开机静置校准时长

# ---- 断网策略 ----
CACHE_MAX_BATCHES = 120  # 有界缓存上限（批次数），满则丢弃最旧
BACKOFF_MIN_S = 1
BACKOFF_MAX_S = 30
