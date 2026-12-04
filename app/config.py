"""全局配置：阈值初值、环境变量、路径。

阈值均为演示初值，真实部署需依据实测数据校准，详见 docs/CALIBRATION.md。
"""
import os

APP_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(APP_DIR)
DATA_DIR = os.environ.get("CAMPUSLAB_DATA_DIR", os.path.join(PROJECT_DIR, "data"))
STATIC_DIR = os.path.join(APP_DIR, "static")
DB_PATH = os.environ.get("CAMPUSLAB_DB", os.path.join(DATA_DIR, "campuslab.db"))

APP_VERSION = "0.2-RC"

# 设备上报令牌（可选）。未设置时演示模式不校验；生产应通过环境变量注入。
INGEST_TOKEN = os.environ.get("CAMPUSLAB_INGEST_TOKEN", "").strip()

# 默认仅本机可访问（127.0.0.1），与外网/局域网部署配置分离。
# 异地真机联调需显式设置 CAMPUSLAB_HOST=0.0.0.0 并在防火墙放行端口。
HOST = os.environ.get("CAMPUSLAB_HOST", "127.0.0.1")
PORT = int(os.environ.get("CAMPUSLAB_PORT", "8000"))

# 时钟跳变判定阈值（秒）：相邻样本 ts 倒退超过该值视为设备时钟异常。
CLOCK_JUMP_TOLERANCE_S = float(os.environ.get("CAMPUSLAB_CLOCK_JUMP_TOL_S", "5.0"))

# 阈值默认初值（可被设置表覆盖）
DEFAULT_CONFIG = {
    "tilt_enter_deg": 15.0,     # 倾角进入阈值（度）
    "tilt_exit_deg": 10.0,      # 倾角退出阈值（度，迟滞）
    "tilt_window_s": 2.0,       # 持续超过进入阈值多久才判定为倾斜事件（秒）
    "vib_enter_g": 0.60,        # 动态振动进入阈值（g）
    "vib_exit_g": 0.30,         # 动态振动退出阈值（g，迟滞）
    "vib_window_s": 1.0,        # 持续超过进入阈值多久才判定为振动事件（秒）
    "cooldown_s": 20.0,         # 同类事件冷却时间（秒），冷却期内不重复建事件
    "offline_timeout_s": 8.0,   # 超过多久未收到上报判定为离线（秒，基于服务端接收时间）
    "sample_rate_hz": 50,       # 设备标称采样率
    # 持续窗口累计时单步允许的最大时间增量（秒）；超出视为时钟异常或断档，忽略该跳变增量，
    # 防止一次时钟跳跃瞬间"凑满"持续窗口而误报。
    "max_step_s": 5.0,
}

# 数值边界：超出视为坏数据（拒绝）
BOUNDS = {
    "ax": (-16.0, 16.0),
    "ay": (-16.0, 16.0),
    "az": (-16.0, 16.0),
    "tilt": (-180.0, 180.0),
    "vibration": (0.0, 32.0),
}
