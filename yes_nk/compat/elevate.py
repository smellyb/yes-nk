"""启动阶段 UAC 提权辅助（对齐 YES-BD2 src/compat/elevate.py）。"""

from __future__ import annotations

import ctypes
import os
import subprocess
import sys

NO_ELEVATE_ENV = "YES_NK_NO_ELEVATE"


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return True


def _in_clone() -> bool:
    try:
        from yes_nk.utils.desktop_clone import in_clone

        return bool(in_clone())
    except Exception:
        return False


def relaunch_as_admin() -> bool:
    """若已成功通过 UAC 拉起提权进程则返回 True（调用方应随后退出当前进程）。"""
    if sys.platform != "win32" or os.environ.get(NO_ELEVATE_ENV) or _is_admin() or _in_clone():
        return False
    arguments = [os.path.abspath(sys.argv[0]), *sys.argv[1:]]
    if getattr(sys, "frozen", False):
        arguments = sys.argv[1:]
    try:
        shell_execute = ctypes.windll.shell32.ShellExecuteW
        shell_execute.restype = ctypes.c_void_p
        result = shell_execute(
            None,
            "runas",
            sys.executable,
            subprocess.list2cmdline(arguments),
            os.getcwd(),
            1,
        )
        return (result or 0) > 32
    except Exception:
        return False


_warned = {"done": False}


def allow_game_start_in_clone(start_controller=None, in_clone=None, log=None) -> None:
    """ok-script refuses to open the PC game without Administrator and asks
    for a restart (a dialog and a Windows confirmation nobody answers in the
    clone).  In the clone it opens the game anyway, at the tool's own level."""
    if start_controller is None:
        from importlib import import_module

        start_controller = import_module("ok.core.start_controller")
    original = start_controller.is_admin
    if getattr(original, "_clone_allowed", False):
        return
    in_clone = in_clone or _in_clone

    def is_admin():
        if original():
            return True
        if not in_clone():
            return False
        if not _warned["done"]:
            _warned["done"] = True
            text = (
                "clone: the tool runs without Administrator here, opening the game "
                "without it (same level as the tool, so input still works)"
            )
            if log is not None:
                log(text)
            else:
                try:
                    from ok import Logger

                    Logger.get_logger(__name__).warning(text)
                except Exception:
                    pass
        return True

    is_admin._clone_allowed = True
    start_controller.is_admin = is_admin
