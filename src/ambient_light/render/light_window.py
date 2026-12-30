"""光效渲染窗口（双条带窗口架构）。

拆分为两个独立的小窗口，各自只覆盖自己的光效条带：
  - TopLightWindow：顶部流光（屏幕顶部 ~32px 条带）
  - BottomLightWindow：底部频谱/水波（任务栏上方 ~高×1.6+余量 条带）

为什么拆分：全屏透明窗口在 2K/4K 分辨率下，Qt 每帧都要合成整屏
（2560×1440），CPU 占用极高（实测播放 45%+）。拆分后合成面积
缩小 ~80%，播放 CPU 大幅下降。

其余行为不变：无边框、透明、置顶、鼠标穿透；QTimer 驱动；
时间驱动相位（帧率无关）；静音滞回降帧；HSL 颜色插值。
"""
from __future__ import annotations

import math
import time
from typing import Optional

import numpy as np

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QWidget

from ..audio import SpectrumAnalyzer
from ..utils.aura_follow import AuraFollower

# 光带厚度（px）
TOP_BAND_HEIGHT = 3            # 顶部边缘亮线厚度（px）
TOP_GRADIENT_HEIGHT = 20       # 顶部虚化带总高度（向下渐变淡出）
BOTTOM_BAND_HEIGHT = 48
TOP_WINDOW_H = 32              # 顶部窗口条带高度
BOTTOM_WIN_PAD = 16            # 底部窗口高度余量（波峰上限+线抬升+边距）
# 频谱增益：中等增益让响度变化映射为可见柱高摆动，又不整体顶满
SPECTRUM_GAIN = 1.1
# 流动速度（弧度/秒）：相位推进基于时间，任何帧率下流速一致
FLOW_SPEED = 2.6
# 底部光效相对任务栏顶部的偏移（px）：负值=低于任务栏顶（下移）
# 用户要求在"任务栏上方"基础上整体下移 10px：原 +4 → -6
TASKBAR_GAP = -6


def _setup_band_window(w: QWidget) -> None:
    """条带窗口通用属性：无边框/透明/置顶/鼠标穿透。"""
    flags = (
        Qt.FramelessWindowHint
        | Qt.Tool
        | Qt.WindowStaysOnTopHint
        | Qt.WindowTransparentForInput
    )
    w.setWindowFlags(flags)
    w.setAttribute(Qt.WA_TranslucentBackground, True)
    w.setAttribute(Qt.WA_TransparentForMouseEvents, True)
    w.setAttribute(Qt.WA_ShowWithoutActivating, True)
    w.setFocusPolicy(Qt.NoFocus)


def _parse_color(hex_str: str) -> Optional[QColor]:
    try:
        return QColor(hex_str)
    except Exception:
        return None


def _parse_colors(hex_list) -> list[QColor]:
    out = []
    for hx in hex_list or []:
        c = _parse_color(hx)
        if c:
            out.append(c)
    return out


def _gradient_color(colors: list[QColor], t: float) -> QColor:
    """在一组颜色间按 t 循环插值（HSL 空间）。

    用 HSL 插值替代 RGB 直插：色相沿最短路径过渡，避免相邻色
    （如粉→绿）RGB 直插经过暗灰区导致周期性"变暗-变亮"。
    """
    n = len(colors)
    if n == 0:
        return QColor("#ffffff")
    if n == 1:
        return QColor(colors[0])
    t = t % 1.0
    seg = t * n
    i = int(seg) % n
    j = (i + 1) % n
    frac = seg - int(seg)
    c1, c2 = QColor(colors[i]), QColor(colors[j])
    h1, s1, l1, a1 = c1.getHslF()
    h2, s2, l2, a2 = c2.getHslF()
    # 色相走最短路径（处理 0/1 环绕）
    if h2 - h1 > 0.5:
        h1 += 1.0
    elif h1 - h2 > 0.5:
        h2 += 1.0
    h = (h1 + (h2 - h1) * frac) % 1.0
    s = s1 + (s2 - s1) * frac
    l = l1 + (l2 - l1) * frac
    a = a1 + (a2 - a1) * frac
    return QColor.fromHslF(h, s, l, a)


class _LightBandBase(QWidget):
    """条带窗口基类：渲染循环 / 相位推进 / 静音滞回降帧。"""

    def __init__(self, analyzer: SpectrumAnalyzer, config: dict) -> None:
        super().__init__()
        self.analyzer = analyzer
        self.config = config
        self.follower: Optional[AuraFollower] = None  # 奥创跟随器（控制器注入）
        self._setup()
        self._load_common_style()

        self._last_frame_time = time.monotonic()
        self._phase = 0.0  # 流光相位（固定速度）
        self._low_power = False  # 静音降帧状态（滞回切换）
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)

    def _setup(self) -> None:
        _setup_band_window(self)

    def _load_common_style(self) -> None:
        cfg = self.config
        self._brightness = float(cfg.get("brightness", 0.8))
        self._flow_direction = cfg.get("flow_direction", "right")
        self._fps = max(10, min(120, int(cfg.get("fps", 60))))
        self.follow_aura = bool(cfg.get("follow_aura", False))

    # ------------------------------------------------------------------
    # 渲染循环
    # ------------------------------------------------------------------
    def start(self) -> None:
        self._timer.start(max(8, int(1000 / self._fps)))

    def stop(self) -> None:
        self._timer.stop()

    def refresh_config(self) -> None:
        self._load_common_style()
        if not self._low_power:
            self._timer.start(max(8, int(1000 / self._fps)))
        self.update()

    def _tick(self) -> None:
        if not self.isVisible():
            return
        now = time.monotonic()
        frame = self.analyzer.latest()
        elapsed = now - self._last_frame_time
        self._last_frame_time = now
        direction = 1.0 if self._flow_direction != "left" else -1.0
        self._phase = (self._phase + elapsed * FLOW_SPEED * direction) % (
            2 * math.pi
        )
        self._advance(elapsed, frame)
        self._frame_gate(frame)
        self.update()

    def _advance(self, elapsed: float, frame) -> None:
        """子类扩展：每帧状态推进（默认无）。"""

    def _frame_gate(self, frame) -> None:
        """静音降帧（滞回带）：活跃→静音需 <0.008，恢复需 >0.02。

        静音时顶部流光/水波行波仍在动（相位按时间推进），
        降帧下限 30fps 保证动画平滑；若用户帧率 <30 则用用户值。
        """
        energy = frame.overall if frame is not None else 0.0
        idle_fps = min(30, self._fps)
        if self._low_power:
            if energy > 0.02:
                self._low_power = False
                self._timer.start(max(8, int(1000 / self._fps)))
        elif energy < 0.008:
            self._low_power = True
            self._timer.start(max(8, int(1000 / idle_fps)))


class TopLightWindow(_LightBandBase):
    """顶部流光窗口：亮线 + 向下渐隐的虚化带。"""

    def __init__(self, analyzer: SpectrumAnalyzer, config: dict) -> None:
        super().__init__(analyzer, config)
        self.setWindowTitle("氛围光效-顶部")
        self._top_colors: list[QColor] = []
        self._top_enabled = True
        self._load_top_style()

    def _load_top_style(self) -> None:
        cfg = self.config
        self._top_colors = _parse_colors(cfg.get("top_colors")) or [
            QColor("#00d4ff"), QColor("#7b2ff7"),
        ]
        self._top_enabled = bool(cfg.get("top_enabled", True))

    def refresh_config(self) -> None:
        self._load_top_style()
        super().refresh_config()

    def apply_geometry(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.virtualGeometry()
        self.setGeometry(geo.left(), geo.top(), geo.width(), TOP_WINDOW_H)

    def _paint_top_band(self, painter: QPainter, w: int) -> None:
        bright = self._brightness
        band_h = TOP_BAND_HEIGHT
        grad_h = TOP_GRADIENT_HEIGHT

        # 跟随奥创神光同步：开启时颜色主题由奥创当前灯效决定（只读）
        base_colors = self._top_colors
        if self.follow_aura and self.follower and self.follower.available:
            base_colors = self.follower.current_colors(
                time.time(), max(2, len(self._top_colors))
            )
        n = len(base_colors)
        h_grad = QLinearGradient(0, 0, w, 0)
        for i in range(n + 1):
            t = (i / n + self._phase / (2 * math.pi)) % 1.0
            c = _gradient_color(base_colors, t)
            c.setAlphaF(bright)
            h_grad.setColorAt(i / n, c)
        h_grad.setColorAt(1.0, _gradient_color(base_colors, 0.0))

        painter.setPen(Qt.NoPen)
        painter.setBrush(h_grad)

        # ① 虚化带：分段水平渐变矩形，每段透明度按指数衰减向下淡出
        segments = max(10, grad_h // 2)
        seg_h = grad_h / segments
        for s in range(segments):
            y = s * seg_h
            t = y / grad_h
            alpha = math.exp(-3.2 * t) * (1.0 - t)
            painter.setOpacity(max(0.0, alpha) * 0.68 * bright)
            painter.drawRect(0, int(y), w, int(seg_h) + 1)

        # ② 顶部边缘亮线
        painter.setOpacity(0.95 * bright)
        painter.drawRoundedRect(QRectF(0, 0, w, band_h), band_h / 2, band_h / 2)
        painter.setOpacity(1.0)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        self._paint_top_band(painter, self.width())
        painter.end()


class BottomLightWindow(_LightBandBase):
    """底部频谱/水波窗口：柱状或水波模式，画在工作区底部（任务栏上方）。"""

    def __init__(self, analyzer: SpectrumAnalyzer, config: dict) -> None:
        super().__init__(analyzer, config)
        self.setWindowTitle("氛围光效-底部")
        self._bottom_color = "#00ff9d"
        self._bottom_colors: list[QColor] = []
        self._bottom_enabled = True
        self._display_mode = "bars"
        self._bar_count = 96
        self._bottom_height = BOTTOM_BAND_HEIGHT
        # 频谱/节奏状态
        self._smooth_levels: list[float] = []
        self._wave_phase = 0.0
        self._beat_env = 0.0
        self._beat_target = 0.0
        self._slow_energy = 0.0
        self._wave_amp = 0.5
        self._wave_curve = None  # 水波专用曲线（帧间平滑，防抽动）
        self._work_bottom = None  # 基线屏幕 y（任务栏上方）
        self._load_bottom_style()

    def _load_bottom_style(self) -> None:
        cfg = self.config
        self._bottom_color = cfg.get("bottom_color", "#00ff9d")
        self._bottom_colors = _parse_colors(cfg.get("bottom_colors")) or [
            QColor(self._bottom_color),
        ]
        self._bottom_enabled = bool(cfg.get("bottom_enabled", True))
        self._display_mode = cfg.get("display_mode", "bars")
        self._bar_count = int(cfg.get("bar_count", 96))
        self._bottom_height = int(cfg.get("bottom_height", BOTTOM_BAND_HEIGHT))

    def refresh_config(self) -> None:
        self._load_bottom_style()
        self._wave_curve = None  # 模式/参数变化后重置，避免过渡跳变
        self.apply_geometry()
        super().refresh_config()

    # ------------------------------------------------------------------
    # 几何：贴工作区底部（任务栏基准，Windows API 实测优先）
    # ------------------------------------------------------------------
    def _refresh_bottom_base(self) -> None:
        bottom = None
        try:
            import ctypes

            user32 = ctypes.windll.user32
            hwnd = user32.FindWindowW("Shell_TrayWnd", None)
            if hwnd:
                class _RECT(ctypes.Structure):
                    _fields_ = [
                        ("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long),
                    ]

                rect = _RECT()
                if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    screen = QGuiApplication.primaryScreen()
                    dpr = screen.devicePixelRatio() if screen else 1.0
                    # 底部停靠的任务栏 top>0；顶部停靠(top=0)不适用
                    if rect.top > 0:
                        bottom = int(rect.top / dpr) - TASKBAR_GAP
        except Exception:
            bottom = None

        if bottom is None:
            screen = QGuiApplication.primaryScreen()
            if screen is None:
                self._work_bottom = None
                return
            geo = screen.virtualGeometry()
            work = screen.availableGeometry()
            bottom = work.bottom() - geo.top() - TASKBAR_GAP

        self._work_bottom = bottom
        self.apply_geometry()
        self.update()

    def apply_geometry(self) -> None:
        """窗口只覆盖底部条带：基线上方 band_h*1.6 + 余量。"""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.virtualGeometry()
        base_y = self._work_bottom if self._work_bottom else geo.bottom() - 10
        win_h = int(self._bottom_height * 1.6) + BOTTOM_WIN_PAD
        # 窗口底边 = 基线 + 4px 余量（柱底渐隐）
        y1 = base_y + 4
        y0 = y1 - win_h
        self.setGeometry(geo.left(), y0, geo.width(), win_h)

    def _bottom_y_local(self) -> int:
        """基线在窗口内的 y 坐标（窗口底边上 4px）。"""
        return self.height() - 4

    def _advance(self, elapsed: float, frame) -> None:
        # ---- 水波节奏跟踪：波速/波幅跟随音乐节拍 ----
        energy = frame.overall if frame is not None else 0.0
        self._slow_energy += (energy - self._slow_energy) * min(
            1.0, elapsed * 2.0
        )
        surge = energy - self._slow_energy * 1.12
        if surge > 0.015:
            # 冲高限幅：单帧最多加 0.12，节拍用 2~3 帧平滑达峰（防抽动）
            self._beat_target = min(
                1.0, self._beat_target + min(surge * 1.8, 0.12)
            )
        # 目标值指数回落；包络平滑上升（~150ms 达峰），杜绝一帧内突变
        self._beat_target *= math.exp(-elapsed * 2.8)
        self._beat_env += (self._beat_target - self._beat_env) * min(
            1.0, elapsed * 7.0
        )
        tempo = 1.0 + 1.4 * self._beat_env
        direction = 1.0 if self._flow_direction != "left" else -1.0
        self._wave_phase = (
            self._wave_phase + elapsed * FLOW_SPEED * direction * tempo * 1.5
        ) % (2 * math.pi)
        # 波幅：响度为主 + 节拍加成；时间平滑消除帧间跳变（防抽动）
        amp_target = (0.35 + 0.65 * energy) * (1.0 + 0.45 * self._beat_env)
        self._wave_amp += (amp_target - self._wave_amp) * min(
            1.0, elapsed * 8.0
        )

    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._bottom_enabled:
            return
        painter = QPainter(self)
        # 曲线/波面路径需要抗锯齿；柱体矩形在 _paint_bars 内临时关闭提速
        painter.setRenderHint(QPainter.Antialiasing, True)
        frame = self.analyzer.latest()
        self._paint_bottom_band(
            painter, self.width(), self._bottom_y_local(), frame
        )
        painter.end()

    # ------------------------------------------------------------------
    # 频谱数据处理与绘制
    # ------------------------------------------------------------------
    def _paint_bottom_band(
        self,
        painter: QPainter,
        w: int,
        bottom_y: int,
        frame: Optional[object],
    ) -> None:
        bright = self._brightness
        bar_count = self._bar_count
        band_h = self._bottom_height

        # 48 频段能量循环平铺到 bar_count 根柱（均匀分配，不按音高）
        if frame is not None:
            src = np.asarray(frame.levels, dtype=np.float32)
            if src.size >= 2:
                tiled = np.tile(src, int(np.ceil(bar_count / src.size)))[:bar_count]
                win = max(3, bar_count // 12)
                kernel = np.ones(win, dtype=np.float32) / win
                padded = np.pad(tiled, (win // 2, win // 2), mode="wrap")
                smoothed = np.convolve(padded, kernel, mode="valid")[:bar_count]
                target = np.clip(smoothed, 0.0, 1.0).tolist()
            else:
                target = [0.0] * bar_count
        else:
            target = [0.0] * bar_count
        target = target[:bar_count]
        if len(target) < bar_count:
            target += [0.0] * (bar_count - len(target))

        if len(self._smooth_levels) != bar_count:
            self._smooth_levels = [0.0] * bar_count

        # 时间平滑 + 限幅更新（numpy 向量化）：
        # 单帧变化钳制 ±0.15，把任何来源的突变（FFT 谱噪声跳变、
        # 节拍冲击、设备切换）压成平滑斜坡，根治"跳一下"；
        # 60fps 下限幅斜坡 9/s，鼓点 ~4 帧到位，节奏不受影响。
        target_arr = np.asarray(target, dtype=np.float32)
        if not isinstance(self._smooth_levels, np.ndarray) or len(
            self._smooth_levels
        ) != bar_count:
            self._smooth_levels = np.zeros(bar_count, dtype=np.float32)
        delta = np.clip(target_arr - self._smooth_levels, -0.15, 0.15)
        self._smooth_levels += delta * 0.5
        levels = self._smooth_levels

        overall = frame.overall if frame else 0.0
        breathe = 0.75 + 0.25 * (0.5 + 0.5 * math.sin(self._phase * 2))
        peak_scale = breathe * (0.8 + 0.4 * overall)
        gain = SPECTRUM_GAIN

        base_colors = self._bottom_colors or [QColor("#00ff9d")]
        # 跟随奥创神光同步：开启时颜色主题由奥创当前灯效决定（只读）
        if self.follow_aura and self.follower and self.follower.available:
            base_colors = self.follower.current_colors(
                time.time(), max(2, len(base_colors))
            )
        n = len(base_colors)
        bar_w = w / bar_count
        xs = np.arange(bar_count, dtype=np.float32) * (w / bar_count) + bar_w * 0.5
        curve = np.clip(
            np.asarray(levels, dtype=np.float32) * gain * peak_scale, 0.0, 1.0
        )
        # 曲线空间平滑：wave 用小窗保留音频动态，bars 用较大窗求平滑
        if self._display_mode == "wave":
            c_win = max(3, bar_count // 24)
        else:
            c_win = max(5, bar_count // 8)
        c_kernel = np.ones(c_win, dtype=np.float32) / c_win
        c_padded = np.pad(curve, (c_win // 2, c_win // 2), mode="wrap")
        curve = np.convolve(c_padded, c_kernel, mode="valid")[:bar_count]
        curve_y = bottom_y - (band_h * curve + 4.0)

        if self._display_mode == "wave":
            # 波面路径降采样：每 2 柱取 1 点（quadTo 本身平滑），降低渲染 CPU
            step = 2
            self._paint_wave(
                painter, w, bottom_y, xs[::step], curve_y[::step],
                base_colors, bright, band_h, overall,
            )
        else:
            self._paint_bars(
                painter, bottom_y, xs, curve_y, bar_w,
                base_colors, bright, band_h,
            )

        painter.setOpacity(1.0)

    def _paint_bars(
        self,
        painter: QPainter,
        bottom_y: int,
        xs,
        curve_y,
        bar_w: float,
        base_colors: list,
        bright: float,
        band_h: int,
    ) -> None:
        """柱状模式：光柱贴合平滑曲线 + 浮于柱顶上方的轮廓线。"""
        n = len(base_colors)
        count = len(xs)
        painter.setPen(Qt.NoPen)
        # 平头矩形柱无需抗锯齿：临时关闭大幅降低 156 次逐柱绘制开销
        painter.setRenderHint(QPainter.Antialiasing, False)
        bw = max(1.0, bar_w * 0.55)
        for i in range(count):
            x = i * bar_w
            bh = float(bottom_y - curve_y[i])
            t = (i / count + self._phase / (2 * math.pi)) % 1.0
            painter.setBrush(_gradient_color(base_colors, t))
            h_frac = min(1.0, bh / max(band_h, 1.0))
            painter.setOpacity(min(1.0, (0.45 + h_frac * 0.55) * bright))
            painter.drawRect(
                int(x + (bar_w - bw) / 2), int(curve_y[i]),
                int(bw), int(max(1, bh)),
            )
        painter.setRenderHint(QPainter.Antialiasing, True)

        # 抬升轮廓线：与柱体同一条曲线，浮在柱顶上方一点
        lift = min(6.0, band_h * 0.12)
        line_y = curve_y - lift
        path = QPainterPath()
        path.moveTo(float(xs[0]), float(line_y[0]))
        for j in range(1, count - 1):
            mid_x = (float(xs[j]) + float(xs[j + 1])) / 2.0
            mid_y = (float(line_y[j]) + float(line_y[j + 1])) / 2.0
            path.quadTo(float(xs[j]), float(line_y[j]), mid_x, mid_y)
        path.lineTo(float(xs[-1]), float(line_y[-1]))
        t = ((self._wave_phase / (2 * math.pi)) + 0.18) % 1.0
        line_color = _gradient_color(base_colors, t)
        pen = QPen(line_color)
        pen.setWidthF(1.8)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setOpacity(0.85 * bright)
        painter.drawPath(path)
        painter.setPen(Qt.NoPen)

    def _paint_wave(
        self,
        painter: QPainter,
        w: int,
        bottom_y: int,
        xs,
        curve_y,
        base_colors: list,
        bright: float,
        band_h: int,
        overall: float,
    ) -> None:
        """水波模式：平滑波动面（双层反向行波荡漾）+ 波峰高光。"""
        n = len(base_colors)
        # 曲线帧间时间平滑（水波专用）：滤单帧抖动但快速跟随音频动态
        if self._wave_curve is None or len(self._wave_curve) != len(curve_y):
            self._wave_curve = curve_y.copy()
        k = 0.35  # 47fps 音频输入下抹平阶梯，快跟随时无顿挫
        self._wave_curve += (curve_y - self._wave_curve) * k
        smooth_curve = self._wave_curve

        amp_factor = max(0.12, min(1.3, self._wave_amp))
        amp1 = band_h * 0.30 * amp_factor
        amp2 = band_h * 0.16 * amp_factor
        lam1 = max(w / 2.2, 60.0)
        lam2 = max(w / 3.7, 40.0)
        ph = self._wave_phase

        def wave_y(dip, a1, a2, shift):
            s1 = np.sin(2 * np.pi * xs / lam1 + ph * 1.0 + shift)
            s2 = np.sin(2 * np.pi * xs / lam2 - ph * 1.4 + shift * 0.7)
            # 波谷（向下，s>0）振幅压缩 45%：水波天然波峰高波谷浅，
            # 大幅减少贴底削平区域（削平边界移动是"跳一下"的来源）
            d1 = np.where(s1 > 0, s1 * 0.45, s1)
            d2 = np.where(s2 > 0, s2 * 0.45, s2)
            y = smooth_curve + a1 * d1 + a2 * d2
            # 软限幅：削顶上限放宽，避免大波触顶削平再释放的突变
            return np.clip(y + dip, bottom_y - band_h * 1.6, bottom_y + 2)

        # ① 后层波：更淡、相位偏移，制造纵深
        back_y = wave_y(-band_h * 0.10, amp1 * 0.7, amp2 * 0.7, 2.1)
        self._fill_wave(
            painter, w, bottom_y, xs, back_y, base_colors, bright, 0.26, n,
            band_h,
        )
        # ② 前层波：主波面
        front_y = wave_y(0.0, amp1, amp2, 0.0)
        self._fill_wave(
            painter, w, bottom_y, xs, front_y, base_colors, bright, 0.42, n,
            band_h,
        )
        # ③ 波峰高光线
        self._wave_highlight(painter, xs, front_y, base_colors, bright, n)

    def _fill_wave(
        self,
        painter: QPainter,
        w: int,
        bottom_y: int,
        xs,
        wave,
        base_colors: list,
        bright: float,
        alpha_scale: float,
        n: int,
        band_h: int,
    ) -> None:
        """沿波面平滑填充：水平彩虹渐变 + 垂直渐隐擦除。

        颜色沿宽度方向连续彩虹分布（与顶部流光一致）并随相位流动；
        用 DestinationOut 合成把底部擦淡，保持"波面较实、底部渐隐"。
        单次路径填充（非逐列矩形），杜绝柱状条纹感。
        """
        pts = len(xs)
        if pts < 2:
            return
        fixed_top = bottom_y - band_h * 1.6
        phase_t = (self._wave_phase / (2 * math.pi)) % 1.0
        alpha_top = min(1.0, 0.55 * alpha_scale * bright + 0.18)
        alpha_bot = 0.08 * bright

        # 平滑闭合波面路径（二次贝塞尔）
        path = QPainterPath()
        path.moveTo(float(xs[0]), float(wave[0]))
        for j in range(1, pts - 1):
            mid_x = (float(xs[j]) + float(xs[j + 1])) / 2.0
            mid_y = (float(wave[j]) + float(wave[j + 1])) / 2.0
            path.quadTo(float(xs[j]), float(wave[j]), mid_x, mid_y)
        path.lineTo(float(xs[-1]), float(wave[-1]))
        path.lineTo(float(xs[-1]), bottom_y + 2)
        path.lineTo(float(xs[0]), bottom_y + 2)
        path.closeSubpath()

        # 水平彩虹渐变（连续色带，随相位流动）
        hgrad = QLinearGradient(0, 0, float(w), 0)
        stops = max(16, n * 8)
        for k in range(stops + 1):
            t = k / stops
            color = _gradient_color(base_colors, t + phase_t)
            color.setAlphaF(alpha_top)
            hgrad.setColorAt(t, color)
        painter.setPen(Qt.NoPen)
        painter.setBrush(hgrad)
        painter.setOpacity(1.0)
        painter.drawPath(path)

        # 垂直渐隐：擦除底部（保留顶部），等效原"上实下透"效果
        erase_bot = 1.0 - alpha_bot / max(alpha_top, 1e-3)
        vfade = QLinearGradient(0, fixed_top, 0, bottom_y + 2)
        vfade.setColorAt(0.0, QColor(0, 0, 0, 0))
        vfade.setColorAt(1.0, QColor(0, 0, 0, int(255 * min(1.0, erase_bot))))
        painter.setCompositionMode(QPainter.CompositionMode_DestinationOut)
        painter.setBrush(vfade)
        painter.drawRect(QRectF(0, fixed_top, float(w), bottom_y + 2 - fixed_top))
        painter.setCompositionMode(QPainter.CompositionMode_SourceOver)

    def _wave_highlight(
        self,
        painter: QPainter,
        xs,
        wave,
        base_colors: list,
        bright: float,
        n: int,
    ) -> None:
        """沿波峰绘制高光线：渐变画笔一次成型（无分段色差）。"""
        pts = len(xs)
        if pts < 2:
            return
        phase_t = ((self._wave_phase / (2 * math.pi)) + 0.18) % 1.0
        path = QPainterPath()
        path.moveTo(float(xs[0]), float(wave[0]))
        for j in range(1, pts - 1):
            mid_x = (float(xs[j]) + float(xs[j + 1])) / 2.0
            mid_y = (float(wave[j]) + float(wave[j + 1])) / 2.0
            path.quadTo(float(xs[j]), float(wave[j]), mid_x, mid_y)
        path.lineTo(float(xs[-1]), float(wave[-1]))
        hgrad = QLinearGradient(float(xs[0]), 0, float(xs[-1]), 0)
        stops = max(16, n * 8)
        for k in range(stops + 1):
            t = k / stops
            hgrad.setColorAt(t, _gradient_color(base_colors, t + phase_t))
        # 注意：PySide6 单参 QPen(QGradient) 会崩溃，必须用双参构造
        pen = QPen(hgrad, 2.0)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setOpacity(0.9 * bright)
        painter.drawPath(path)
        painter.setPen(Qt.NoPen)


class LightWindow:
    """光效控制器：管理顶部/底部两个条带窗口，对外接口保持不变。

    tray / settings / main 通过本类操作光效，无需感知双窗口细节。
    """

    def __init__(self, analyzer: SpectrumAnalyzer, config: dict) -> None:
        self.top = TopLightWindow(analyzer, config)
        self.bottom = BottomLightWindow(analyzer, config)
        # 奥创神光同步跟随器（只读奥创灯效快照，1s 轮询）
        self.aura = AuraFollower()
        self.top.follower = self.aura
        self.bottom.follower = self.aura
        self._aura_timer = QTimer()
        self._aura_timer.timeout.connect(self._aura_poll)
        self._aura_timer.start(1000)
        self.top.apply_geometry()
        self.bottom._refresh_bottom_base()
        # 任务栏/工作区变化时刷新底部窗口位置
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            screen.availableGeometryChanged.connect(
                self.bottom._refresh_bottom_base
            )
            screen.virtualGeometryChanged.connect(
                self.bottom._refresh_bottom_base
            )

    # 对外接口 --------------------------------------------------------
    def _aura_poll(self) -> None:
        """奥创灯效快照变化 → 刷新颜色主题（跟随生效）。"""
        if self.aura.poll():
            self.top.refresh_config()
            self.bottom.refresh_config()

    def show(self) -> None:
        cfg = self.top.config
        if cfg.get("top_enabled", True):
            self.top.show()
        if cfg.get("bottom_enabled", True):
            self.bottom.show()

    def hide(self) -> None:
        self.top.hide()
        self.bottom.hide()

    def isVisible(self) -> bool:  # noqa: N802 (兼容 tray 用法)
        return self.top.isVisible() or self.bottom.isVisible()

    def set_enabled(self, enabled: bool) -> None:
        if enabled:
            self.show()
        else:
            self.hide()

    def refresh_config(self) -> None:
        self.top.refresh_config()
        self.bottom.refresh_config()
        # 开关变化后同步可见性
        cfg = self.top.config
        self.top.setVisible(bool(cfg.get("top_enabled", True)))
        self.bottom.setVisible(bool(cfg.get("bottom_enabled", True)))

    def start(self) -> None:
        self.top.start()
        self.bottom.start()

    def stop(self) -> None:
        self.top.stop()
        self.bottom.stop()
