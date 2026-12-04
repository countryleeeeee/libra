"""ADXL345 三轴加速度计 MicroPython 驱动（I2C）。

接线（常见 ESP32 默认 I2C）：
    ADXL345 VCC -> 3.3V
    ADXL345 GND -> GND
    ADXL345 SDA -> GPIO21
    ADXL345 SCL -> GPIO22

地址：
    常见模块 ADXL345 地址为 0x53（ALT_ADDRESS 接地）。
    若模块 ALT_ADDRESS 接高电平，则地址为 0x1D —— 见 config 中 ADXL_ADDR 可改。

寄存器与量程：
    默认配置 ±2g，满分辨率，3.9 mg/LSB（0.0039 g/LSB）。
"""
import math
import struct
import time

# 寄存器地址
_DEVID = 0x00
_BW_RATE = 0x2C
_POWER_CTL = 0x2D
_DATA_FORMAT = 0x31
_DATAX0 = 0x32

# 灵敏度：±2g 满分辨率 ~3.9mg/LSB
_SCALE = 0.0039


class ADXL345:
    def __init__(self, i2c, addr=0x53):
        self.i2c = i2c
        self.addr = addr
        self._init_sensor()

    def _read(self, reg, n=1):
        return self.i2c.readfrom_mem(self.addr, reg, n)

    def _write(self, reg, val):
        self.i2c.writeto_mem(self.addr, reg, bytes([val]))

    def _init_sensor(self):
        devid = self._read(_DEVID)[0]
        if devid != 0xE5:
            raise OSError("ADXL345 未找到 (DEVID=0x%02X)，请检查接线与地址 0x53/0x1D" % devid)
        # 带宽率：100Hz 输出（配合 50Hz 轮询）
        self._write(_BW_RATE, 0x0A)
        # 数据格式：±2g，满分辨率（3.9mg/LSB）
        self._write(_DATA_FORMAT, 0x08)
        # 进入测量模式
        self._write(_POWER_CTL, 0x08)
        time.sleep_ms(10)

    def read_raw(self):
        data = self._read(_DATAX0, 6)
        x, y, z = struct.unpack("<hhh", data)
        return x, y, z

    def read_g(self):
        """返回三轴加速度（单位 g）。"""
        x, y, z = self.read_raw()
        return x * _SCALE, y * _SCALE, z * _SCALE


def magnitude(ax, ay, az):
    return math.sqrt(ax * ax + ay * ay + az * az)


def tilt_from_baseline(ax, ay, az, base):
    """相对基线的倾角（度）：当前重力向量与基线重力向量夹角。"""
    bx, by, bz = base
    nm = magnitude(ax, ay, az)
    nb = magnitude(bx, by, bz)
    if nm < 1e-6 or nb < 1e-6:
        return 0.0
    dot = (ax * bx + ay * by + az * bz) / (nm * nb)
    dot = max(-1.0, min(1.0, dot))
    return math.degrees(math.acos(dot))
