"""奥创神光同步跟随器（只读）。

读取华硕 LightingService 的实时状态快照：
  - LastProfile.xml：当前灯效配置（设备/效果类型/颜色 hue 等）
  - script/LastScript.xml：当前效果引擎脚本（效果名，如 RainbowSingle）

跟随原则：以奥创为主控，本程序绝不写入任何灯效数据；
屏幕光效的颜色主题与色相旋转跟随奥创当前设置。
"""
from __future__ import annotations

import colorsys
import math
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

from PySide6.QtGui import QColor

LIGHTING_SERVICE_DIR = Path("C:/Program Files (x86)/LightingService")
PROFILE_PATH = LIGHTING_SERVICE_DIR / "LastProfile.xml"
SCRIPT_PATH = LIGHTING_SERVICE_DIR / "script" / "LastScript.xml"

# Aura 效果类型码 → 模式名（保守映射，未知码归入 custom）
KNOWN_TYPES = {
    0x020000: "static",       # 静态
    0x010000: "breathing",    # 呼吸
    0x030000: "flashing",     # 闪烁
    0x040000: "spectrum",     # 光谱循环
    0x050000: "rainbow",      # 彩虹
    0x058000: "rainbow2",     # 彩虹2
    0x081000: "rainbow_single",  # 彩虹单色流（枪神6 默认）
}
# 效果名 → 模式（LastScript.xml 里的 effect key 前缀）
NAME_PATTERNS = [
    ("RainbowSingle", "rainbow_single"),
    ("Rainbow", "rainbow"),
    ("Spectrum", "spectrum"),
    ("Static", "static"),
    ("Breathing", "breathing"),
    ("Flash", "flashing"),
    ("Music", "music"),
    ("Strobing", "flashing"),
]
RAINBOW_MODES = {"rainbow", "rainbow2", "rainbow_single", "spectrum"}


class AuraFollower:
    """轮询解析奥创灯效状态，输出跟随用的颜色主题。

    usage:
        f = AuraFollower()
        f.poll()                      # 每秒调用，文件变化时重新解析
        f.mode                        # 'rainbow_single' / 'static' / ...
        f.available                   # 本机是否可跟随（文件存在）
        f.current_colors(t, n=4)      # 当前时刻的 n 个主题色（QColor 列表）
    """

    def __init__(self) -> None:
        self.available = PROFILE_PATH.exists()
        self.mode = "unknown"
        self.effect_name = ""
        self.hue = 0.0
        self.saturation = 1.0
        self.lightness = 0.5
        self.speed = 0
        self.direction = 0
        self.period_ms = 2000.0  # 效果周期（LastScript.xml，速度档的真实来源）
        self.devices: list[str] = []
        self._mtime: float = 0.0
        self._script_mtime: float = 0.0
        if self.available:
            self.poll()

    # ------------------------------------------------------------------
    def poll(self) -> bool:
        """检查快照文件更新；有变化则重新解析。返回是否更新了状态。"""
        if not self.available:
            if PROFILE_PATH.exists():
                self.available = True
            else:
                return False
        try:
            mt = PROFILE_PATH.stat().st_mtime
            smt = SCRIPT_PATH.stat().st_mtime if SCRIPT_PATH.exists() else 0.0
        except OSError:
            return False
        changed = (
            self._mtime != mt
            or (SCRIPT_PATH.exists() and self._script_mtime != smt)
        )
        if changed:
            self._mtime = mt
            self._script_mtime = smt
            self._parse_profile()
            self._parse_script()
            return True
        return False

    # ------------------------------------------------------------------
    def _parse_profile(self) -> None:
        try:
            root = ET.parse(PROFILE_PATH).getroot()
        except Exception:
            return
        hues: list[float] = []
        sats: list[float] = []
        lights: list[float] = []
        types: list[int] = []
        self.devices = []
        for led in root.iter("led"):
            name_el = led.find("DeviceName")
            if name_el is None:
                continue
            name = (name_el.text or "").strip()
            if name not in self.devices:
                self.devices.append(name)
            hue_el = led.find("hue")
            if hue_el is None:
                continue
            try:
                hues.append(float(hue_el.text or 0))
                sats.append(float(led.findtext("saturation", "1")))
                lights.append(float(led.findtext("lightness", "0.5")))
                types.append(int(float(led.findtext("type", "0"))))
            except (TypeError, ValueError):
                continue
        if not hues:
            return
        # 主设备优先（NB_Keyboard），无则取第一个
        idx = 0
        for i, d in enumerate(self.devices):
            if "Keyboard" in d:
                idx = i
                break
        idx = min(idx, len(hues) - 1)
        self.hue = hues[idx] % 1.0
        self.saturation = sats[idx]
        self.lightness = lights[idx]
        self.mode = KNOWN_TYPES.get(types[idx], "custom")
        try:
            self.speed = int(float(root.findtext(".//speed", "0") or 0))
            self.direction = int(float(root.findtext(".//direction", "0") or 0))
        except (TypeError, ValueError):
            pass

    def _parse_script(self) -> None:
        """从 LastScript.xml 解析效果名与周期（比 type 码/speed 字段更可靠）。

        LastProfile.xml 的 speed 字段恒为 0（不反映 UI 速度档），
        真实速度在 script 的 effectProvider/period（毫秒）里：
        奥创最快档 → period=2000。
        """
        if not SCRIPT_PATH.exists():
            return
        try:
            root = ET.parse(SCRIPT_PATH).getroot()
        except Exception:
            return
        # 效果周期（速度档真实来源）
        try:
            self.period_ms = float(root.findtext(".//period", "2000") or 2000)
        except (TypeError, ValueError):
            self.period_ms = 2000.0
        for effect in root.iter("effect"):
            key = effect.get("key") or ""
            for prefix, mode in NAME_PATTERNS:
                if key.startswith(prefix):
                    self.effect_name = prefix
                    self.mode = mode
                    return
        # 效果名兜底
        for effect in root.iter("effect"):
            key = effect.get("key") or ""
            self.effect_name = key
            break

    # ------------------------------------------------------------------
    @property
    def is_dynamic(self) -> bool:
        """奥创当前是否为流动类效果（彩虹/光谱）。"""
        return self.mode in RAINBOW_MODES

    def current_colors(self, t: float, n: int = 4) -> list[QColor]:
        """输出 t 时刻的 n 个主题色（跟随奥创）。

        - 流动类效果（彩虹/光谱）：色相随时间匀速旋转，与奥创效果同步
        - 静态/呼吸类：锁定奥创当前色相，生成邻近色渐变
        """
        colors: list[QColor] = []
        if self.is_dynamic:
            # 色相旋转速度：跟随奥创效果周期（LastScript.xml period），
            # 一个 period 完成一次完整色相循环；period 异常时钳制
            period_s = max(0.3, min(10.0, self.period_ms / 1000.0))
            base_hue = (self.hue + t / period_s) % 1.0
            for i in range(n):
                h = (base_hue + i / n) % 1.0
                r, g, b = colorsys.hls_to_rgb(h, self.lightness, self.saturation)
                colors.append(QColor.fromRgbF(r, g, b))
        else:
            # 静态类：主色 + 邻近色（±0.05, ±0.10 色相）
            for off in (0.0, 0.05, -0.05, 0.10):
                h = (self.hue + off) % 1.0
                r, g, b = colorsys.hls_to_rgb(h, self.lightness, self.saturation)
                colors.append(QColor.fromRgbF(r, g, b))
        return colors[: max(1, n)]

    # ------------------------------------------------------------------
    def describe(self) -> str:
        """当前奥创灯效的描述（设置面板显示用）。"""
        if not self.available:
            return "未检测到奥创灯效服务"
        base = f"{self.effect_name or self.mode}（hue={self.hue:.2f}）"
        if self.is_dynamic:
            base += f" 周期{self.period_ms:.0f}ms"
        return base
