"""氛围光效工具主入口。

启动流程：
1. 加载配置（config.json，随程序目录可移植）
2. 启动音频频谱分析后台线程
3. 创建透明置顶光效窗口（顶部流光 + 底部频谱）
4. 创建系统托盘与设置面板
5. 若配置开启且系统支持，注册开机自启
6. 进入 Qt 事件循环

性能策略：
- 音频分析在独立后台线程，不阻塞 GUI
- 渲染由 QTimer 驱动，节流到 ~60fps，数据不变时降低刷新
- 窗口 Tool + TransparentForInput，不占任务栏、不拦截鼠标
"""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from .audio import SpectrumAnalyzer
from .render import LightWindow
from .app.tray import TrayIcon
from .app.settings import SettingsWindow
from .utils.config import AppConfig
from .utils.autostart import AutoStart


def main() -> int:
    # 高 DPI 支持（PySide6 6.5+ 默认开启，无需手动设置）
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # 托盘常驻，关闭设置窗口不退出

    config = AppConfig()

    # 音频分析线程
    analyzer = SpectrumAnalyzer(
        sensitivity=float(config.get("sensitivity", 1.0)),
        update_hz=30.0,
    )
    analyzer.start()

    # 光效窗口
    light_window = LightWindow(analyzer, config)
    enabled = bool(config.get("top_enabled", True)) or bool(
        config.get("bottom_enabled", True)
    )
    if enabled:
        light_window.show()
    light_window.set_enabled(enabled)
    light_window.start()

    # 设置窗口
    settings = SettingsWindow(config, light_window)

    # 托盘
    tray = TrayIcon(app, light_window, settings, config)
    tray.show()

    # 开机自启（若配置启用）
    if AutoStart.is_supported() and bool(config.get("autostart", True)):
        AutoStart.enable()
        tray.refresh_autostart_state()

    def _cleanup() -> None:
        analyzer.stop()

    app.aboutToQuit.connect(_cleanup)

    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
