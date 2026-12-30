"""设置面板窗口。

提供所有可调参数：顶部流光颜色（多色）、底部频谱颜色、亮度、灵敏度、
频谱条数、顶部/底部开关、开机自启。所有改动立即生效并持久化。

风格：iOS 式简洁布局，深色主题，支持日/夜切换（跟随配置）。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QColorDialog,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..utils.autostart import AutoStart


class ColorButton(QPushButton):
    """显示当前颜色的色块按钮，点击弹出取色器。"""

    color_changed = Signal(str)

    def __init__(self, color: str = "#00d4ff") -> None:
        super().__init__()
        self._color = color
        self.setFixedSize(44, 28)
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(self._pick)
        self._update_style()

    def _update_style(self) -> None:
        self.setStyleSheet(
            f"QPushButton {{ background-color: {self._color};"
            f" border: 2px solid #3a3a3a; border-radius: 6px; }}"
            f"QPushButton:hover {{ border-color: #5a5a5a; }}"
        )

    def _pick(self) -> None:
        c = QColorDialog.getColor(QColor(self._color), self, "选择颜色")
        if c.isValid():
            self._color = c.name()
            self._update_style()
            self.color_changed.emit(self._color)

    def color(self) -> str:
        return self._color

    def set_color(self, color: str) -> None:
        self._color = color
        self._update_style()


class Section(QFrame):
    """带标题的分组容器。"""

    def __init__(self, title: str) -> None:
        super().__init__()
        self.setFrameShape(QFrame.StyledPanel)
        self.setStyleSheet(
            "QFrame { background: rgba(255,255,255,0.04);"
            " border: 1px solid rgba(255,255,255,0.08); border-radius: 10px; }"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 12)
        lay.setSpacing(8)
        title_lbl = QLabel(title)
        title_lbl.setStyleSheet("font-weight: 600; color: #cccccc;")
        lay.addWidget(title_lbl)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        lay.addLayout(self.body)


class SettingsWindow(QWidget):
    """设置主窗口。"""

    def __init__(self, config, light_window) -> None:
        super().__init__()
        self.config = config
        self.light_window = light_window

        self.setWindowTitle("氛围光效 - 设置")
        self.setFixedSize(430, 640)
        self.setWindowFlags(Qt.Window)
        self.setStyleSheet(
            "QWidget { background: #1e1e24; color: #e8e8e8;"
            " font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif;"
            " font-size: 13px; }"
            "QSlider::groove:horizontal { height: 4px; background: #3a3a44;"
            " border-radius: 2px; }"
            "QSlider::handle:horizontal { width: 16px; height: 16px;"
            " margin: -6px 0; border-radius: 8px; background: #7b2ff7; }"
            "QSlider::sub-page:horizontal { background: #7b2ff7;"
            " border-radius: 2px; }"
            "QCheckBox { spacing: 8px; }"
            "QSpinBox { background: #2a2a33; border: 1px solid #3a3a44;"
            " border-radius: 6px; padding: 4px 8px; color: #e8e8e8; }"
            "QPushButton { background: #2a2a33; border: 1px solid #3a3a44;"
            " border-radius: 8px; padding: 6px 14px; color: #e8e8e8; }"
            "QPushButton:hover { background: #34343f; }"
            "QPushButton#primary { background: #7b2ff7; border: none;"
            " color: white; font-weight: 600; }"
            "QPushButton#primary:hover { background: #8f47ff; }"
        )

        self._build_ui()
        self._load_values()

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        outer.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        vbox = QVBoxLayout(content)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(10)

        # ---- 开关 ----
        sec_toggle = Section("光效开关")
        self.cb_top = QCheckBox("顶部流光")
        self.cb_bottom = QCheckBox("底部频谱律动")
        self.cb_top.toggled.connect(self._on_top_toggle)
        self.cb_bottom.toggled.connect(self._on_bottom_toggle)
        row = QHBoxLayout()
        row.addWidget(self.cb_top)
        row.addWidget(self.cb_bottom)
        row.addStretch()
        sec_toggle.body.addLayout(row)
        vbox.addWidget(sec_toggle)

        # ---- 顶部颜色 ----
        sec_top = Section("顶部流光颜色")
        self.top_buttons: list[ColorButton] = []
        top_row = QHBoxLayout()
        for i, c in enumerate(self.config.get("top_colors", [])):
            btn = ColorButton(c)
            btn.color_changed.connect(lambda col, idx=i: self._on_top_color(idx, col))
            self.top_buttons.append(btn)
            top_row.addWidget(btn)
        top_row.addStretch()
        self.btn_add_top = QPushButton("+")
        self.btn_add_top.setFixedSize(30, 28)
        self.btn_add_top.clicked.connect(self._add_top_color)
        top_row.addWidget(self.btn_add_top)
        sec_top.body.addLayout(top_row)
        self._top_row = top_row  # 保存引用，预设一键重建用
        vbox.addWidget(sec_top)

        # ---- 底部颜色 ----
        sec_bot = Section("底部频谱颜色")
        self.bot_buttons: list[ColorButton] = []
        bot_row = QHBoxLayout()
        # 默认用 bottom_colors（多色），无则用 bottom_color 单色
        bottom_colors = self.config.get("bottom_colors") or [
            self.config.get("bottom_color", "#00ff9d"),
        ]
        for i, c in enumerate(bottom_colors):
            btn = ColorButton(c)
            btn.color_changed.connect(lambda col, idx=i: self._on_bottom_color(idx, col))
            self.bot_buttons.append(btn)
            bot_row.addWidget(btn)
        bot_row.addStretch()
        self.btn_add_bot = QPushButton("+")
        self.btn_add_bot.setFixedSize(30, 28)
        self.btn_add_bot.clicked.connect(self._add_bottom_color)
        bot_row.addWidget(self.btn_add_bot)
        sec_bot.body.addLayout(bot_row)
        self._bot_row = bot_row  # 保存引用，预设一键重建用

        # 跟随顶部颜色按钮
        self.btn_follow_top = QPushButton("跟随顶部颜色")
        self.btn_follow_top.setStyleSheet(
            "QPushButton { background:#2a2a33; border:1px solid #3a3a44;"
            " border-radius:8px; padding:6px 14px; color:#e8e8e8; }"
            "QPushButton:hover { background:#34343f; }"
        )
        self.btn_follow_top.clicked.connect(self._follow_top_colors)
        sec_bot.body.addWidget(self.btn_follow_top)
        vbox.addWidget(sec_bot)

        # ---- 亮度 ----
        sec_bright = Section("亮度")
        self.slider_bright = QSlider(Qt.Horizontal)
        self.slider_bright.setRange(10, 100)
        self.lbl_bright = QLabel()
        self.slider_bright.valueChanged.connect(self._on_brightness)
        br_row = QHBoxLayout()
        br_row.addWidget(self.slider_bright)
        br_row.addWidget(self.lbl_bright)
        sec_bright.body.addLayout(br_row)
        vbox.addWidget(sec_bright)

        # ---- 透明度 ----
        sec_opacity = Section("透明度")
        self.slider_opacity = QSlider(Qt.Horizontal)
        self.slider_opacity.setRange(5, 100)
        self.lbl_opacity = QLabel()
        self.slider_opacity.valueChanged.connect(self._on_opacity)
        op_row = QHBoxLayout()
        op_row.addWidget(self.slider_opacity)
        op_row.addWidget(self.lbl_opacity)
        sec_opacity.body.addLayout(op_row)
        vbox.addWidget(sec_opacity)

        # ---- 灵敏度 ----
        sec_sens = Section("频谱灵敏度")
        self.slider_sens = QSlider(Qt.Horizontal)
        self.slider_sens.setRange(10, 500)
        self.lbl_sens = QLabel()
        self.slider_sens.valueChanged.connect(self._on_sensitivity)
        sen_row = QHBoxLayout()
        sen_row.addWidget(self.slider_sens)
        sen_row.addWidget(self.lbl_sens)
        sec_sens.body.addLayout(sen_row)
        vbox.addWidget(sec_sens)

        # ---- 频谱条数 ----
        sec_bar = Section("频谱条数")
        self.spin_bars = QSpinBox()
        self.spin_bars.setRange(10, 200)
        self.spin_bars.setSingleStep(2)
        self.spin_bars.valueChanged.connect(self._on_bar_count)
        bar_row = QHBoxLayout()
        bar_row.addWidget(self.spin_bars)
        bar_row.addStretch()
        sec_bar.body.addLayout(bar_row)
        vbox.addWidget(sec_bar)

        # ---- 底部光效高度 ----
        sec_bh = Section("底部光效高度")
        self.slider_bh = QSlider(Qt.Horizontal)
        self.slider_bh.setRange(10, 160)
        self.lbl_bh = QLabel()
        self.slider_bh.valueChanged.connect(self._on_bottom_height)
        bh_row = QHBoxLayout()
        bh_row.addWidget(self.slider_bh)
        bh_row.addWidget(self.lbl_bh)
        sec_bh.body.addLayout(bh_row)
        vbox.addWidget(sec_bh)

        # ---- 显示模式 ----
        sec_mode = Section("显示模式")
        self.combo_mode = QComboBox()
        self.combo_mode.addItem("柱状", "bars")
        self.combo_mode.addItem("水波", "wave")
        self.combo_mode.currentIndexChanged.connect(self._on_mode)
        mode_row = QHBoxLayout()
        mode_row.addWidget(self.combo_mode)
        mode_row.addStretch()
        sec_mode.body.addLayout(mode_row)
        vbox.addWidget(sec_mode)

        # ---- 帧率 ----
        sec_fps = Section("帧率")
        self.slider_fps = QSlider(Qt.Horizontal)
        self.slider_fps.setRange(15, 120)
        self.lbl_fps = QLabel()
        self.slider_fps.valueChanged.connect(self._on_fps)
        fps_row = QHBoxLayout()
        fps_row.addWidget(self.slider_fps)
        fps_row.addWidget(self.lbl_fps)
        sec_fps.body.addLayout(fps_row)
        vbox.addWidget(sec_fps)

        # ---- 流动方向 ----
        sec_dir = Section("流动方向")
        self.combo_dir = QComboBox()
        self.combo_dir.addItem("向右流动", "right")
        self.combo_dir.addItem("向左流动", "left")
        self.combo_dir.currentIndexChanged.connect(self._on_direction)
        dir_row = QHBoxLayout()
        dir_row.addWidget(self.combo_dir)
        dir_row.addStretch()
        sec_dir.body.addLayout(dir_row)
        vbox.addWidget(sec_dir)

        # ---- 颜色预设 ----
        sec_preset = Section("颜色预设（点击一键应用）")
        preset_grid = QGridLayout()
        preset_grid.setSpacing(6)
        self._presets = [
            ("赛博霓虹", ["#00d4ff", "#7b2ff7", "#ff4da6", "#ffb300"],
             ["#00ff9d", "#00d4ff", "#7b2ff7", "#ff4da6"]),
            ("极光绿", ["#00ff9d", "#00d4ff", "#7cffb2"],
             ["#00ff9d", "#7cffb2", "#00d4ff"]),
            ("日落暖阳", ["#ff4d4d", "#ffb300", "#ff7b00"],
             ["#ff5e3a", "#ffb300", "#ff2d78"]),
            ("海洋蓝", ["#0072ff", "#00c6ff", "#4facfe"],
             ["#00d4ff", "#0072ff", "#00ffde"]),
            ("樱花紫粉", ["#ff4da6", "#b76bff", "#ff9ad5"],
             ["#ff4da6", "#c86bff", "#ff77e1"]),
            ("熔岩红金", ["#ff1e56", "#ffac1e", "#ff6347"],
             ["#ff3860", "#ffac1e"]),
            ("极简蓝紫", ["#4f8cff", "#9b6bff"],
             ["#4fd1ff", "#9b6bff"]),
            ("彩虹全息", ["#ff004d", "#ffbe0b", "#00f5d4", "#9b5de5"],
             ["#f15bb5", "#fee440", "#00bbf9", "#00f5d4"]),
        ]
        for idx, (name, _t, _b) in enumerate(self._presets):
            btn = QPushButton(name)
            btn.clicked.connect(lambda _=False, i=idx: self._apply_preset(i))
            preset_grid.addWidget(btn, idx // 2, idx % 2)
        sec_preset.body.addLayout(preset_grid)
        vbox.addWidget(sec_preset)

        # ---- 开机自启 / 奥创联动 ----
        sec_auto = Section("系统")
        self.cb_autostart = QCheckBox("开机自动启动")
        self.cb_autostart.setEnabled(AutoStart.is_supported())
        self.cb_autostart.toggled.connect(self._on_autostart)
        sec_auto.body.addWidget(self.cb_autostart)

        self.cb_aura = QCheckBox("跟随奥创神光同步（只读联动，奥创主控）")
        self.cb_aura.toggled.connect(self._on_aura_follow)
        sec_auto.body.addWidget(self.cb_aura)
        self.lbl_aura = QLabel()
        self.lbl_aura.setWordWrap(True)
        self.lbl_aura.setStyleSheet("color: #8a8a95; font-size: 12px;")
        sec_auto.body.addWidget(self.lbl_aura)
        vbox.addWidget(sec_auto)

        vbox.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll)

    def _load_values(self) -> None:
        cfg = self.config
        self.cb_top.setChecked(bool(cfg.get("top_enabled", True)))
        self.cb_bottom.setChecked(bool(cfg.get("bottom_enabled", True)))
        bright = int(cfg.get("brightness", 0.8) * 100)
        self.slider_bright.setValue(bright)
        self.lbl_bright.setText(f"{bright}%")
        sens = int(cfg.get("sensitivity", 1.0) * 100)
        self.slider_sens.setValue(sens)
        self.lbl_sens.setText(f"{sens}%")
        self.spin_bars.setValue(int(cfg.get("bar_count", 96)))
        bh = int(cfg.get("bottom_height", 48))
        self.slider_bh.setValue(bh)
        self.lbl_bh.setText(f"{bh}px")
        opacity = int(cfg.get("opacity", 1.0) * 100)
        self.slider_opacity.setValue(opacity)
        self.lbl_opacity.setText(f"{opacity}%")
        # 新增：显示模式 / 帧率 / 流动方向
        mode = cfg.get("display_mode", "bars")
        idx = self.combo_mode.findData(mode)
        self.combo_mode.setCurrentIndex(max(0, idx))
        fps = int(cfg.get("fps", 60))
        self.slider_fps.setValue(max(15, min(120, fps)))
        self.lbl_fps.setText(f"{fps} fps")
        direction = cfg.get("flow_direction", "right")
        didx = self.combo_dir.findData(direction)
        self.combo_dir.setCurrentIndex(max(0, didx))
        self.cb_autostart.setChecked(AutoStart.is_enabled())
        self.cb_aura.setChecked(bool(cfg.get("follow_aura", False)))
        self._refresh_aura_status()

    # ------------------------------------------------------------------
    # 事件回调（改动即生效）
    # ------------------------------------------------------------------
    def _on_top_toggle(self, checked: bool) -> None:
        self.config.set("top_enabled", checked)
        self._commit()

    def _on_bottom_toggle(self, checked: bool) -> None:
        self.config.set("bottom_enabled", checked)
        self._commit()

    def _on_top_color(self, index: int, color: str) -> None:
        colors = list(self.config.get("top_colors", []))
        if index < len(colors):
            colors[index] = color
            self.config.set("top_colors", colors)
        self._commit()

    def _add_top_color(self) -> None:
        c = QColorDialog.getColor(QColor("#ffb300"), self, "选择颜色")
        if c.isValid():
            colors = list(self.config.get("top_colors", []))
            colors.append(c.name())
            self.config.set("top_colors", colors)
            btn = ColorButton(c.name())
            btn.color_changed.connect(
                lambda col, idx=len(colors) - 1: self._on_top_color(idx, col)
            )
            # 插入到 + 按钮前
            self.top_buttons.append(btn)
            self._commit()

    def _on_bottom_color(self, index: int, color: str) -> None:
        colors = list(self.config.get("bottom_colors") or [
            self.config.get("bottom_color", "#00ff9d"),
        ])
        if index < len(colors):
            colors[index] = color
            self.config.set("bottom_colors", colors)
        self._commit()

    def _add_bottom_color(self) -> None:
        c = QColorDialog.getColor(QColor("#00d4ff"), self, "选择颜色")
        if c.isValid():
            colors = list(self.config.get("bottom_colors") or [
                self.config.get("bottom_color", "#00ff9d"),
            ])
            colors.append(c.name())
            self.config.set("bottom_colors", colors)
            btn = ColorButton(c.name())
            btn.color_changed.connect(
                lambda col, idx=len(colors) - 1: self._on_bottom_color(idx, col)
            )
            self.bot_buttons.append(btn)
            self._commit()

    def _follow_top_colors(self) -> None:
        """把底部颜色设为与顶部一致（跟随顶部颜色）。"""
        top_colors = list(self.config.get("top_colors", []))
        if not top_colors:
            return
        self.config.set("bottom_colors", top_colors)
        # 刷新底部色块 UI
        for btn in self.bot_buttons:
            btn.deleteLater()
        self.bot_buttons.clear()
        bot_row = self.btn_add_bot.parentWidget().layout()
        # 重建色块，插到 + 按钮前
        insert_idx = bot_row.indexOf(self.btn_add_bot)
        for i, c in enumerate(top_colors):
            btn = ColorButton(c)
            btn.color_changed.connect(
                lambda col, idx=i: self._on_bottom_color(idx, col)
            )
            self.bot_buttons.append(btn)
            bot_row.insertWidget(insert_idx + i, btn)
        self._commit()

    def _on_brightness(self, val: int) -> None:
        self.config.set("brightness", val / 100.0)
        self.lbl_bright.setText(f"{val}%")
        self._commit()

    def _on_opacity(self, val: int) -> None:
        self.config.set("opacity", val / 100.0)
        self.lbl_opacity.setText(f"{val}%")
        self._commit()

    def _on_sensitivity(self, val: int) -> None:
        self.config.set("sensitivity", val / 100.0)
        self.lbl_sens.setText(f"{val}%")
        self._commit()

    def _on_bar_count(self, val: int) -> None:
        self.config.set("bar_count", val)
        self._commit()

    def _on_bottom_height(self, val: int) -> None:
        self.config.set("bottom_height", val)
        self.lbl_bh.setText(f"{val}px")
        self._commit()

    def _on_mode(self, index: int) -> None:
        self.config.set("display_mode", self.combo_mode.itemData(index))
        self._commit()

    def _on_fps(self, val: int) -> None:
        self.config.set("fps", val)
        self.lbl_fps.setText(f"{val} fps")
        self._commit()

    def _on_direction(self, index: int) -> None:
        self.config.set("flow_direction", self.combo_dir.itemData(index))
        self._commit()

    def _apply_preset(self, idx: int) -> None:
        """一键应用颜色预设：同时设置顶部与底部颜色。"""
        name, top, bottom = self._presets[idx]
        self.config.set("top_colors", list(top))
        self.config.set("bottom_colors", list(bottom))
        # 刷新顶部色块 UI
        self._rebuild_top_buttons()
        # 刷新底部色块 UI
        self._rebuild_bottom_buttons()
        self._commit()

    def _rebuild_top_buttons(self) -> None:
        """按当前配置重建顶部颜色色块。"""
        for btn in self.top_buttons:
            btn.deleteLater()
        self.top_buttons.clear()
        colors = list(self.config.get("top_colors", []))
        insert_idx = self._top_row.indexOf(self.btn_add_top)
        for i, c in enumerate(colors):
            btn = ColorButton(c)
            btn.color_changed.connect(
                lambda col, idx=i: self._on_top_color(idx, col)
            )
            self.top_buttons.append(btn)
            self._top_row.insertWidget(insert_idx + i, btn)

    def _rebuild_bottom_buttons(self) -> None:
        """按当前配置重建底部颜色色块。"""
        for btn in self.bot_buttons:
            btn.deleteLater()
        self.bot_buttons.clear()
        colors = list(self.config.get("bottom_colors") or [
            self.config.get("bottom_color", "#00ff9d"),
        ])
        insert_idx = self._bot_row.indexOf(self.btn_add_bot)
        for i, c in enumerate(colors):
            btn = ColorButton(c)
            btn.color_changed.connect(
                lambda col, idx=i: self._on_bottom_color(idx, col)
            )
            self.bot_buttons.append(btn)
            self._bot_row.insertWidget(insert_idx + i, btn)

    def _on_autostart(self, checked: bool) -> None:
        ok = AutoStart.set_enabled(checked)
        self.cb_autostart.setChecked(AutoStart.is_enabled())
        if ok:
            self.config.set("autostart", checked)
        self._commit()

    def _on_aura_follow(self, checked: bool) -> None:
        self.config.set("follow_aura", checked)
        self._refresh_aura_status()
        self._commit()

    def _refresh_aura_status(self) -> None:
        """显示奥创当前灯效状态（跟随开启/未检测两种提示）。"""
        aura = getattr(self.light_window, "aura", None)
        if aura is None:
            self.lbl_aura.setText("奥创跟随器未初始化")
            return
        if not aura.available:
            self.lbl_aura.setText(
                "未检测到奥创灯效服务（LightingService），请确认已安装 Armoury Crate"
            )
        else:
            prefix = "跟随中：" if self.cb_aura.isChecked() else "检测到奥创灯效："
            self.lbl_aura.setText(f"{prefix}{aura.describe()}")

    def _commit(self) -> None:
        self.config.save()
        self.light_window.refresh_config()
