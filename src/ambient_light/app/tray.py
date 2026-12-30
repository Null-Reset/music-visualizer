"""系统托盘图标。

用代码绘制一个渐变光效图标（不依赖外部资源文件，保证可移植），
提供右键菜单：显示/隐藏、开关顶光、开关频谱、设置、开机自启、退出。
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QIcon, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from ..utils.autostart import AutoStart


def _make_icon(size: int = 64) -> QIcon:
    """程序化绘制渐变光效图标。"""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    grad = QLinearGradient(0, 0, size, size)
    grad.setColorAt(0.0, "#00d4ff")
    grad.setColorAt(0.5, "#7b2ff7")
    grad.setColorAt(1.0, "#ff4da6")
    p.setBrush(grad)
    p.setPen(Qt.NoPen)
    # 圆角方形 + 底部一条光带，呼应"顶部流光+底部频谱"主题
    p.drawRoundedRect(4, 4, size - 8, size - 8, 12, 12)
    p.setBrush("#00ff9d")
    p.drawRoundedRect(10, size - 16, size - 20, 8, 4, 4)
    p.end()
    return QIcon(pm)


class TrayIcon(QSystemTrayIcon):
    """托盘图标与右键菜单。"""

    def __init__(self, app: QApplication, window, settings, config) -> None:
        super().__init__()
        self.app = app
        self.light_window = window
        self.settings = settings
        self.config = config

        self.setIcon(_make_icon())
        self.setToolTip("氛围光效")
        self._build_menu()
        self.activated.connect(self._on_activated)

    def _build_menu(self) -> None:
        menu = QMenu()
        self.act_toggle_light = QAction("显示/隐藏光效", menu)
        self.act_toggle_light.triggered.connect(self._toggle_light)

        self.act_top = QAction("顶部流光", menu)
        self.act_top.setCheckable(True)
        self.act_top.setChecked(bool(self.config.get("top_enabled", True)))
        self.act_top.triggered.connect(self._toggle_top)

        self.act_bottom = QAction("底部频谱", menu)
        self.act_bottom.setCheckable(True)
        self.act_bottom.setChecked(bool(self.config.get("bottom_enabled", True)))
        self.act_bottom.triggered.connect(self._toggle_bottom)

        self.act_settings = QAction("设置...", menu)
        self.act_settings.triggered.connect(self._open_settings)

        self.act_autostart = QAction("开机自启", menu)
        self.act_autostart.setCheckable(True)
        self.act_autostart.setChecked(AutoStart.is_enabled())
        self.act_autostart.setEnabled(AutoStart.is_supported())
        self.act_autostart.triggered.connect(self._toggle_autostart)

        self.act_quit = QAction("退出", menu)
        self.act_quit.triggered.connect(self.app.quit)

        menu.addAction(self.act_toggle_light)
        menu.addSeparator()
        menu.addAction(self.act_top)
        menu.addAction(self.act_bottom)
        menu.addSeparator()
        menu.addAction(self.act_settings)
        menu.addAction(self.act_autostart)
        menu.addSeparator()
        menu.addAction(self.act_quit)
        self.setContextMenu(menu)

    # ------------------------------------------------------------------
    # 动作
    # ------------------------------------------------------------------
    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.DoubleClick:
            self._toggle_light()

    def _toggle_light(self) -> None:
        w = self.light_window
        if w.isVisible():
            w.hide()
            self.config.set("top_enabled", False)
            self.config.set("bottom_enabled", False)
        else:
            w.show()
            self.config.set("top_enabled", True)
            self.config.set("bottom_enabled", True)
        w.set_enabled(w.isVisible())
        self.config.save()

    def _toggle_top(self, checked: bool) -> None:
        self.config.set("top_enabled", checked)
        self.light_window.refresh_config()
        self.config.save()

    def _toggle_bottom(self, checked: bool) -> None:
        self.config.set("bottom_enabled", checked)
        self.light_window.refresh_config()
        self.config.save()

    def _open_settings(self) -> None:
        self.settings.show()
        self.settings.raise_()
        self.settings.activateWindow()

    def _toggle_autostart(self, checked: bool) -> None:
        ok = AutoStart.set_enabled(checked)
        self.act_autostart.setChecked(AutoStart.is_enabled())
        self.config.set("autostart", checked)
        self.config.save()
        if not ok:
            # 注册失败提示（托盘气泡）
            self.showMessage(
                "氛围光效",
                "开机自启设置失败（需以 exe 方式运行）",
                QSystemTrayIcon.Warning,
                3000,
            )

    def refresh_autostart_state(self) -> None:
        self.act_autostart.setChecked(AutoStart.is_enabled())
