"""应用配置：加载/保存/默认值。

可移植性设计：
- 优先在程序所在目录读写 config.json（随 exe 移动，符合可移植要求）
- 若程序目录不可写（如安装到 Program Files），回退到 %APPDATA%\\AmbientLight
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any


def app_dir() -> Path:
    """程序所在目录（兼容 PyInstaller 打包后的 exe 路径）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent.parent


def config_dir() -> Path:
    """配置目录：优先程序目录，不可写则回退 %APPDATA%。"""
    local = app_dir()
    try:
        test = local / ".ambient_write_test"
        test.write_text("ok", encoding="utf-8")
        test.unlink()
        return local
    except OSError:
        fallback = Path(os.environ.get("APPDATA", str(Path.home()))) / "AmbientLight"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


class AppConfig:
    """轻量配置管理器，dict 式访问 + JSON 持久化。"""

    DEFAULTS: dict[str, Any] = {
        "top_enabled": True,
        "bottom_enabled": True,
        "top_colors": ["#00d4ff", "#7b2ff7", "#ff4da6", "#ffb300"],
        "bottom_color": "#00ff9d",
        "bottom_colors": ["#00ff9d", "#00d4ff", "#7b2ff7", "#ff4da6"],
        "brightness": 0.8,
        "opacity": 1.0,
        "sensitivity": 1.0,
        "bar_count": 96,
        "bottom_height": 48,
        "display_mode": "bars",      # bars=柱状 / wave=水波
        "flow_direction": "right",   # right=向右流动 / left=向左流动
        "follow_aura": False,        # 跟随奥创神光同步（只读奥创灯效颜色）
        "autostart": True,
        "fps": 60,
    }

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or (config_dir() / "config.json")
        self._data: dict[str, Any] = dict(self.DEFAULTS)
        self.load()

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> None:
        if not self._path.exists():
            self.save()  # 首次运行生成默认配置
            return
        try:
            loaded = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self._data.update({k: v for k, v in loaded.items()
                                   if k in self.DEFAULTS})
        except (json.JSONDecodeError, OSError):
            # 配置损坏时保留默认，不崩溃
            pass

    def save(self) -> None:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass  # 写失败不阻塞运行

    # dict 风格访问
    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any) -> None:
        if key in self.DEFAULTS:
            self._data[key] = value

    def update(self, **kwargs: Any) -> None:
        for k, v in kwargs.items():
            self.set(k, v)

    def as_dict(self) -> dict[str, Any]:
        return dict(self._data)
