"""单目录单实例互斥锁（对齐 YES-BD2 src/compat/single_instance.py）。

关闭 ok-script 5 秒后强杀已有实例的 check_mutex 逻辑，改为通过 Windows Local\\ 互斥锁检测；
已运行则仅将其前置提示，绝不中断正在执行的日常任务。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import os
import sys
import time
from typing import Any, Callable

TITLE = "YES-NK"
ERROR_ALREADY_EXISTS = 183
ERROR_ACCESS_DENIED = 5
WAIT_TRIES = 20
WAIT_SECONDS = 0.25
ALREADY_OPEN = (
    "YES-NK 已经开着了，不用再开一次（看看任务栏或右下角托盘图标）。"
    "如果它卡住了，请先在任务管理器里结束它再重新打开。"
)
_handle: int | None = None
_handle_close: Callable[[int], Any] | None = None


def mutex_name(folder: str | None = None) -> str:
    folder = os.getcwd() if folder is None else folder
    digest = hashlib.md5(
        os.path.normcase(folder).encode("utf-8"), usedforsecurity=False
    ).hexdigest()
    return f"Local\\{TITLE}-{digest}"


def _create_mutex(name: str) -> tuple[int | None, int]:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    handle = kernel32.CreateMutexW(None, False, name)
    return handle, ctypes.get_last_error()


def _close(handle: int) -> None:
    ctypes.windll.kernel32.CloseHandle(ctypes.c_void_p(handle))


def release(close: Callable[[int], Any] | None = None) -> None:
    """显式释放已持有的进程互斥锁（主要用于测试清理）。"""
    global _handle, _handle_close
    if _handle is not None:
        closer = (_handle_close or _close) if close is None else close
        try:
            if closer is not _close or sys.platform == "win32":
                closer(_handle)
        except Exception:
            pass
        _handle = None
        _handle_close = None


def _try_acquire(
    create: Callable[[str], tuple[int | None, int]],
    close: Callable[[int], Any],
    folder: str | None = None,
) -> bool:
    global _handle, _handle_close
    handle, error = create(mutex_name(folder))
    if handle and error != ERROR_ALREADY_EXISTS:
        _handle = handle
        _handle_close = close
        return True
    if handle:
        close(handle)
        return False
    return error != ERROR_ACCESS_DENIED


def acquire(
    create: Callable[[str], tuple[int | None, int]] | None = None,
    close: Callable[[int], Any] = _close,
    sleep: Callable[[float], Any] = time.sleep,
    folder: str | None = None,
) -> bool:
    """确认当前目录在同一 Windows 会话下没有其他运行中的 YES-NK 实例。"""
    if _handle is not None:
        return True
    if create is None:
        if sys.platform != "win32":
            return True
        create = _create_mutex
    for attempt in range(WAIT_TRIES):
        if attempt:
            sleep(WAIT_SECONDS)
        if _try_acquire(create, close, folder=folder):
            return True
    return False


def _process_name(pid: int) -> str:
    try:
        import psutil

        return psutil.Process(pid).name().lower()
    except Exception:
        return ""


def _tool_window() -> Any:
    user32 = ctypes.windll.user32
    names = {os.path.basename(sys.executable).lower(), "python.exe", "pythonw.exe", "yes-nk.exe"}
    found: list[Any] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(handle: Any, _param: Any) -> bool:
        hwnd = wintypes.HWND(handle)
        if not user32.IsWindowVisible(hwnd):
            return True
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title, 256)
        if title.value != TITLE and not title.value.startswith(f"{TITLE} "):
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value != os.getpid() and _process_name(pid.value) in names:
            found.append(hwnd)
            return False
        return True

    user32.EnumWindows(visit, 0)
    return found[0] if found else None


def bring_to_front() -> bool:
    if sys.platform != "win32":
        return False
    try:
        hwnd = _tool_window()
        if hwnd is None:
            return False
        user32 = ctypes.windll.user32
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _in_clone() -> bool:
    try:
        from yes_nk.utils.desktop_clone import in_clone

        return bool(in_clone())
    except Exception:
        return False


def _message_box(text: str) -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x40 | 0x10000)
    except Exception:
        pass


def show_existing(
    front: Callable[[], bool] = bring_to_front,
    in_clone: Callable[[], bool] = _in_clone,
    message_box: Callable[[str], Any] = _message_box,
) -> None:
    """优先激活已有窗口；在桌面分身内部静默不弹窗。"""
    if front() or in_clone():
        return
    message_box(ALREADY_OPEN)
