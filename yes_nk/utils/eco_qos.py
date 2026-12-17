"""Opt out of Windows EcoQoS (Efficiency Mode) for this tool's processes.

Windows 10/11 may put background, occluded or non-foreground processes into
EcoQoS and throttle their CPU scheduling speed.  A tool that must keep its
timers and input handling responsive can opt out explicitly through
``SetProcessInformation(..., ProcessPowerThrottling, ...)`` by naming the
execution-speed throttle in ``ControlMask`` while leaving its ``StateMask``
bit clear.

The module is safe to call anywhere: every failure (not Windows, an old
system without the API, a denied handle, ...) simply returns ``False`` and
never raises.
"""

from __future__ import annotations

import ctypes
import sys
from typing import Any

# PROCESS_INFORMATION_CLASS.ProcessPowerThrottling
PROCESS_POWER_THROTTLING = 4
# PROCESS_POWER_THROTTLING_CURRENT_VERSION
PROCESS_POWER_THROTTLING_CURRENT_VERSION = 1
# PROCESS_POWER_THROTTLING_EXECUTION_SPEED (the EcoQoS CPU throttle)
PROCESS_POWER_THROTTLING_EXECUTION_SPEED = 0x1
# Process access right needed for SetProcessInformation
PROCESS_SET_INFORMATION = 0x0200
# sizeof(PROCESS_POWER_THROTTLING_STATE): three ULONGs
_POWER_THROTTLING_STATE_SIZE = 12

_kernel32: Any = None


class _PROCESS_POWER_THROTTLING_STATE(ctypes.Structure):
    _fields_ = [
        ("Version", ctypes.c_uint32),
        ("ControlMask", ctypes.c_uint32),
        ("StateMask", ctypes.c_uint32),
    ]


def _get_kernel32() -> Any:
    """The kernel32 functions this module calls, with 64-bit safe prototypes."""
    global _kernel32
    if _kernel32 is None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.GetCurrentProcess.argtypes = []
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.CloseHandle.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.SetProcessInformation.restype = ctypes.c_int
        k32.SetProcessInformation.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        _kernel32 = k32
    return _kernel32


def disable_eco_qos(pid: int | None = None) -> bool:
    """Ask Windows not to put the process into EcoQoS (Efficiency Mode).

    ``pid`` of ``None`` means the current process; any other value is opened
    with ``PROCESS_SET_INFORMATION``.  Returns ``True`` only when Windows
    accepted the request, ``False`` on any failure (and always on systems
    other than Windows).  Never raises.
    """
    if sys.platform != "win32":
        return False
    handle: Any = None
    owned = False
    try:
        k32 = _get_kernel32()
        if pid is None:
            handle = k32.GetCurrentProcess()
        else:
            handle = k32.OpenProcess(PROCESS_SET_INFORMATION, 0, int(pid))
            owned = True
            if not handle:
                return False
        state = _PROCESS_POWER_THROTTLING_STATE()
        state.Version = PROCESS_POWER_THROTTLING_CURRENT_VERSION
        state.ControlMask = PROCESS_POWER_THROTTLING_EXECUTION_SPEED
        state.StateMask = 0
        ok = k32.SetProcessInformation(
            handle,
            PROCESS_POWER_THROTTLING,
            ctypes.byref(state),
            ctypes.sizeof(state),
        )
        return bool(ok)
    except Exception:
        return False
    finally:
        if owned and handle:
            try:
                k32.CloseHandle(handle)
            except Exception:
                pass