"""开机自启管理（Windows 注册表 Run 键）。

使用 HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run 写入，
仅对当前用户生效（无需管理员权限），指向可执行文件自身路径。

打包为单文件 exe 时，sys.executable 即为 exe 路径，注册后即可开机自启。
开发模式下（非 frozen）自动禁用，避免残留 python 引用。
"""
from __future__ import annotations

import sys

try:
    import winreg
    _HAS_WINREG = True
except ImportError:  # pragma: no cover - 非 Windows 环境
    _HAS_WINREG = False

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_APP_NAME = "AmbientLightTool"


class AutoStart:
    """管理当前用户的开机自启注册表项。"""

    @staticmethod
    def is_supported() -> bool:
        """仅支持 Windows 且打包为 exe 时可用。"""
        return _HAS_WINREG and bool(getattr(sys, "frozen", False))

    @staticmethod
    def _target_command() -> str:
        if getattr(sys, "frozen", False):
            return f'"{sys.executable}"'
        # 开发模式：无法自启，返回空
        return ""

    @classmethod
    def is_enabled(cls) -> bool:
        if not cls.is_supported():
            return False
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
                winreg.QueryValueEx(key, _APP_NAME)
                return True
        except OSError:
            return False

    @classmethod
    def enable(cls) -> bool:
        """启用开机自启。返回是否成功。"""
        if not cls.is_supported():
            return False
        cmd = cls._target_command()
        if not cmd:
            return False
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.SetValueEx(key, _APP_NAME, 0, winreg.REG_SZ, cmd)
            return True
        except OSError:
            return False

    @classmethod
    def disable(cls) -> bool:
        """禁用开机自启。返回是否成功。"""
        if not cls.is_supported():
            return False
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.DeleteValue(key, _APP_NAME)
            return True
        except OSError:
            return False

    @classmethod
    def set_enabled(cls, enabled: bool) -> bool:
        return cls.enable() if enabled else cls.disable()
