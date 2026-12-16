"""Tray preference, clone viewer flag and Windows taskbar integration."""

from __future__ import annotations

import ctypes
import json
import sys
from pathlib import Path

from yes_nk.compat.safe_json import read_json_file
from yes_nk.config import PROJECT_ROOT
from yes_nk.utils import test_run

import logging

logger = logging.getLogger(__name__)

ROOT = (test_run.scratch() if test_run.active() else PROJECT_ROOT)
SETTINGS_FILE = ROOT / "configs" / "tray_mode.json"
MINIMIZE_KEY = "minimize_to_tray"
TIP_KEY = "tip_shown"
# Read by tools/desktop_clone/CloneDesktop.cs (trayPath): there while it is on.
VIEWER_FLAG_NAME = "tray-minimize.txt"


def _read() -> dict:
    try:
        saved = read_json_file(SETTINGS_FILE)
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def _write(saved: dict) -> None:
    from yes_nk.compat.safe_json import write_text_atomic

    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(SETTINGS_FILE, json.dumps(saved, ensure_ascii=False, indent=2))
    except OSError as error:
        logger.warning(f"tray setting not saved: {error}")


def enabled() -> bool:
    return bool(_read().get(MINIMIZE_KEY, False))


def set_enabled(on: bool) -> None:
    saved = _read()
    saved[MINIMIZE_KEY] = bool(on)
    _write(saved)
    sync_viewer()


def tip_shown() -> bool:
    return bool(_read().get(TIP_KEY, False))


def mark_tip_shown() -> None:
    saved = _read()
    saved[TIP_KEY] = True
    _write(saved)


def viewer_flag() -> Path:
    from yes_nk.utils.desktop_clone import DATA_DIR

    return (test_run.scratch() if test_run.active() else DATA_DIR) / VIEWER_FLAG_NAME


def sync_viewer(on: bool | None = None) -> None:
    """Tell the 桌面分身 viewer (open now or opened later) the setting."""
    on = enabled() if on is None else on
    try:
        flag = viewer_flag()
        if on:
            flag.parent.mkdir(parents=True, exist_ok=True)
            from yes_nk.compat.safe_json import write_text_atomic
            write_text_atomic(flag, "1")
        else:
            flag.unlink(missing_ok=True)
    except Exception as error:
        logger.warning(f"tray setting not passed to the 桌面分身 window: {error}")


# ---------------------------------------------------------------- taskbar

# ITaskbarList (shobjidl.h): CLSID_TaskbarList / IID_ITaskbarList.
CLSID_TASKBAR_LIST = "{56FDF344-FD6D-11d0-958A-006097C9A090}"
IID_TASKBAR_LIST = "{56FDF342-FD6D-11d0-958A-006097C9A090}"
# Vtable slots after IUnknown's QueryInterface, AddRef, Release.
_HR_INIT, _ADD_TAB, _DELETE_TAB = 3, 4, 5
_CLSCTX_INPROC_SERVER = 0x1


class _Guid(ctypes.Structure):
    _fields_ = [
        ("data1", ctypes.c_uint32),
        ("data2", ctypes.c_uint16),
        ("data3", ctypes.c_uint16),
        ("data4", ctypes.c_ubyte * 8),
    ]


def _guid(text: str) -> _Guid:
    guid = _Guid()
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(guid))
    return guid


def _call(pointer, slot: int, *args) -> int:
    vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    prototype = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *[ctypes.c_void_p] * len(args))
    return prototype(vtable[slot])(pointer, *args)


def _taskbar_tab(hwnd: int, slot: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    pointer = ctypes.c_void_p()
    try:
        # Only called on Qt's GUI thread, where Qt has already set up COM.
        ole32 = ctypes.oledll.ole32
        clsid, iid = _guid(CLSID_TASKBAR_LIST), _guid(IID_TASKBAR_LIST)
        ole32.CoCreateInstance(
            ctypes.byref(clsid), None, _CLSCTX_INPROC_SERVER, ctypes.byref(iid), ctypes.byref(pointer)
        )
        if not pointer.value:
            return False
        if _call(pointer, _HR_INIT) < 0:
            return False
        return _call(pointer, slot, ctypes.c_void_p(int(hwnd))) >= 0
    except Exception as error:
        logger.warning(f"taskbar button change failed: {error}")
        return False
    finally:
        if pointer.value:
            try:
                _call(pointer, 2)  # Release
            except Exception:
                pass


def hide_taskbar_button(hwnd: int) -> bool:
    """Take the window's button off the taskbar (the window itself stays)."""
    return _taskbar_tab(hwnd, _DELETE_TAB)


def show_taskbar_button(hwnd: int) -> bool:
    return _taskbar_tab(hwnd, _ADD_TAB)


minimize_enabled = enabled
set_minimize_enabled = set_enabled
