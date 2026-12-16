"""可选 Windows 合成触控指针（WM_POINTER）交互后端（免驱且不抢物理鼠标光标，需游戏置前）。

设计原理（参考 MaaFramework AnchoredTouchInput 与 Windows Synthetic Pointer API）：
- 首个触控接触点会被系统提升为鼠标消息并抢占光标；先创建一个 4x4 极低透明度锚点窗口
  占住主指针（pointerId=1），再把真实操作点作为第二接触点（pointerId=2）注入；
- 独立后台 worker 线程序列化指令，支持按住 100ms 保活（防止 >400ms 被系统回收）及
  5 秒超时自动释放；
- 注入前将物理屏幕坐标减去虚拟桌面左上角偏移 (SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN)，
  正确支持多显示器负坐标环境。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import logging
import queue
import random
import sys
import threading
import time
from typing import Any

try:
    from ok.device.interaction_methods.base import BaseInteraction
    from ok.util.logger import Logger

    logger = Logger.get_logger(__name__)
except Exception:  # pragma: no cover - 无 ok-script 环境兜底
    logger = logging.getLogger(__name__)

    class BaseInteraction:  # type: ignore[no-redef]
        def __init__(self, capture: Any = None) -> None:
            self.capture = capture

        def send_key(self, key: Any, down_time: float = 0.02) -> None:
            _ = (key, down_time)

        def move(self, x: int, y: int) -> None:
            _ = (x, y)

        def swipe(self, from_x: int, from_y: int, to_x: int, to_y: int, duration: float, settle_time: float = 0) -> None:
            _ = (from_x, from_y, to_x, to_y, duration, settle_time)

        def click(self, x: int = -1, y: int = -1, move_back: bool = False, name: str | None = None, **kwargs: Any) -> None:
            _ = (x, y, move_back, name, kwargs)


PT_TOUCH = 2
POINTER_FEEDBACK_NONE = 3

POINTER_FLAG_INRANGE = 0x00000002
POINTER_FLAG_INCONTACT = 0x00000004
POINTER_FLAG_CONFIDENCE = 0x00000400
POINTER_FLAG_DOWN = 0x00010000
POINTER_FLAG_UPDATE = 0x00020000
POINTER_FLAG_UP = 0x00040000

FLAG_DOWN = POINTER_FLAG_DOWN | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT | POINTER_FLAG_CONFIDENCE
FLAG_UPDATE = POINTER_FLAG_UPDATE | POINTER_FLAG_INRANGE | POINTER_FLAG_INCONTACT | POINTER_FLAG_CONFIDENCE
FLAG_UP = POINTER_FLAG_UP

TOUCH_FLAG_NONE = 0x00000000
TOUCH_MASK = 0x00000001 | 0x00000002 | 0x00000004

ANCHOR_SIZE = 4
ANCHOR_MARGIN = 8
ANCHOR_ALPHA = 1
ANCHOR_POINTER_ID = 1
CONTACT_POINTER_ID = 2

HOLD_KEEPALIVE_SECONDS = 0.1
HOLD_TIMEOUT_SECONDS = 5.0

WS_POPUP = 0x80000000
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_LAYERED = 0x00080000
LWA_ALPHA = 0x00000002
SW_SHOWNOACTIVATE = 4

WM_NCHITTEST = 0x0084
WM_MOUSEACTIVATE = 0x0021
WM_POINTERACTIVATE = 0x024B
_POINTER_MSGS = frozenset({0x0241, 0x0242, 0x0243, 0x0245, 0x0246, 0x0247, 0x0249, 0x024A, 0x024C, 0x024D})

HTCLIENT = 1
MA_NOACTIVATE = 3
PA_NOACTIVATE = 3
PM_REMOVE = 0x0001
SM_CXSCREEN = 0
SM_CYSCREEN = 1
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


def to_virtual_screen_coord(abs_x: int, abs_y: int, virt_x: int = 0, virt_y: int = 0) -> tuple[int, int]:
    """将屏幕绝对坐标换算为相对虚拟屏幕左上角的 SyntheticPointer 坐标。"""
    return int(abs_x) - int(virt_x), int(abs_y) - int(virt_y)


if sys.platform == "win32":
    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class _RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    class _POINTER_INFO(ctypes.Structure):
        _fields_ = [
            ("pointerType", wintypes.UINT),
            ("pointerId", wintypes.UINT),
            ("frameId", wintypes.UINT),
            ("pointerFlags", wintypes.UINT),
            ("sourceDevice", wintypes.HANDLE),
            ("hwndTarget", wintypes.HWND),
            ("ptPixelLocation", _POINT),
            ("ptHimetricLocation", _POINT),
            ("ptPixelLocationRaw", _POINT),
            ("ptHimetricLocationRaw", _POINT),
            ("dwTime", wintypes.DWORD),
            ("historyCount", wintypes.UINT),
            ("InputData", ctypes.c_int32),
            ("dwKeyStates", wintypes.DWORD),
            ("PerformanceCount", ctypes.c_uint64),
            ("ButtonChangeType", ctypes.c_int32),
        ]

    class _POINTER_TOUCH_INFO(ctypes.Structure):
        _fields_ = [
            ("pointerInfo", _POINTER_INFO),
            ("touchFlags", wintypes.UINT),
            ("touchMask", wintypes.UINT),
            ("rcContact", _RECT),
            ("rcContactRaw", _RECT),
            ("orientation", wintypes.UINT),
            ("pressure", wintypes.UINT),
        ]

    class _POINTER_TYPE_INFO(ctypes.Structure):
        _fields_ = [("type", wintypes.UINT), ("touchInfo", _POINTER_TOUCH_INFO)]

    class _MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("message", wintypes.UINT),
            ("wParam", wintypes.WPARAM),
            ("lParam", wintypes.LPARAM),
            ("time", wintypes.DWORD),
            ("pt", _POINT),
            ("lPrivate", wintypes.DWORD),
        ]

    _WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t)

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
            ("hIconSm", wintypes.HICON),
        ]

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _user32.CreateSyntheticPointerDevice.restype = wintypes.HANDLE
    _user32.CreateSyntheticPointerDevice.argtypes = [wintypes.UINT, wintypes.ULONG, wintypes.UINT]
    _user32.InjectSyntheticPointerInput.restype = wintypes.BOOL
    _user32.InjectSyntheticPointerInput.argtypes = [wintypes.HANDLE, ctypes.POINTER(_POINTER_TYPE_INFO), wintypes.UINT]
    _user32.DestroySyntheticPointerDevice.restype = None
    _user32.DestroySyntheticPointerDevice.argtypes = [wintypes.HANDLE]
    _user32.DefWindowProcW.restype = ctypes.c_ssize_t
    _user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
    _user32.RegisterClassExW.restype = wintypes.ATOM
    _user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
    _user32.CreateWindowExW.restype = wintypes.HWND
    _user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    _user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
    _user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.COLORREF, wintypes.BYTE, wintypes.DWORD]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.DestroyWindow.restype = wintypes.BOOL
    _user32.DestroyWindow.argtypes = [wintypes.HWND]
    _user32.UnregisterClassW.restype = wintypes.BOOL
    _user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
    _user32.PeekMessageW.restype = wintypes.BOOL
    _user32.PeekMessageW.argtypes = [ctypes.POINTER(_MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT]
    _user32.TranslateMessage.restype = wintypes.BOOL
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(_MSG)]
    _user32.DispatchMessageW.restype = ctypes.c_ssize_t
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    _user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    _kernel32.GetModuleHandleW.restype = wintypes.HMODULE
    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]

    @_WNDPROC
    def _anchor_wnd_proc(hwnd: Any, msg: int, wparam: int, lparam: int) -> int:
        if msg in _POINTER_MSGS:
            return 0
        if msg == WM_NCHITTEST:
            return HTCLIENT
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE
        if msg == WM_POINTERACTIVATE:
            return PA_NOACTIVATE
        return _user32.DefWindowProcW(hwnd, msg, wparam, lparam)
else:  # pragma: no cover
    _POINTER_TYPE_INFO = None  # type: ignore[assignment,misc]
    _user32 = None
    _kernel32 = None


def _build_touch_contact(pointer_id: int, ix: int, iy: int, flags: int, radius: int = 2) -> Any:
    info = _POINTER_TYPE_INFO()
    info.type = PT_TOUCH
    p = info.touchInfo.pointerInfo
    p.pointerType = PT_TOUCH
    p.pointerId = int(pointer_id)
    p.pointerFlags = int(flags)
    p.ptPixelLocation.x = int(ix)
    p.ptPixelLocation.y = int(iy)
    t = info.touchInfo
    t.touchFlags = TOUCH_FLAG_NONE
    t.touchMask = TOUCH_MASK
    t.rcContact.left = int(ix) - radius
    t.rcContact.top = int(iy) - radius
    t.rcContact.right = int(ix) + radius
    t.rcContact.bottom = int(iy) + radius
    t.orientation = 90
    t.pressure = 512 if (flags & POINTER_FLAG_INCONTACT) else 0
    return info


class SyntheticTouchInteraction(BaseInteraction):
    """可选 Windows WM_POINTER 合成触控交互后端（不抢占物理鼠标光标）。"""

    def __init__(self, capture: Any = None, hwnd_window: Any = None, *args: Any, **kwargs: Any) -> None:
        _ = (args, kwargs)
        super().__init__(capture)
        self.hwnd_window = hwnd_window
        self._cmd_queue: queue.Queue[tuple[str, Any, threading.Event | None]] = queue.Queue()
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._device: Any = None
        self._anchor_hwnd: Any = None
        self._anchor_class: str = ""
        self._holding: tuple[int, int] | None = None
        self._hold_deadline: float = 0.0
        self._anchor_pos: tuple[int, int] = (ANCHOR_MARGIN, ANCHOR_MARGIN)

    def _ensure_worker(self) -> bool:
        if sys.platform != "win32" or _user32 is None:
            return False
        if self._worker is not None and self._worker.is_alive():
            return self._device is not None
        self._stop_event.clear()
        self._ready_event.clear()
        self._worker = threading.Thread(target=self._worker_loop, name="YesNkSyntheticTouch", daemon=True)
        self._worker.start()
        self._ready_event.wait(timeout=2.0)
        return self._device is not None

    def _init_device_in_worker(self) -> bool:
        try:
            _user32.SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
        except Exception:
            pass
        hinst = _kernel32.GetModuleHandleW(None)
        cls_name = f"YesNkAnchor_{id(self)}"
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = _anchor_wnd_proc
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        atom = _user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            return False
        sw = max(100, int(_user32.GetSystemMetrics(SM_CXSCREEN) or 1920))
        sh = max(100, int(_user32.GetSystemMetrics(SM_CYSCREEN) or 1080))
        vx = int(_user32.GetSystemMetrics(SM_XVIRTUALSCREEN) or 0)
        vy = int(_user32.GetSystemMetrics(SM_YVIRTUALSCREEN) or 0)
        ax, ay = sw - ANCHOR_MARGIN - ANCHOR_SIZE, sh - ANCHOR_MARGIN - ANCHOR_SIZE
        hwnd = _user32.CreateWindowExW(
            WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_LAYERED,
            cls_name,
            "",
            WS_POPUP,
            ax,
            ay,
            ANCHOR_SIZE,
            ANCHOR_SIZE,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            _user32.UnregisterClassW(cls_name, hinst)
            return False
        _user32.SetLayeredWindowAttributes(hwnd, 0, ANCHOR_ALPHA, LWA_ALPHA)
        _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
        dev = _user32.CreateSyntheticPointerDevice(PT_TOUCH, 2, POINTER_FEEDBACK_NONE)
        if not dev:
            _user32.DestroyWindow(hwnd)
            _user32.UnregisterClassW(cls_name, hinst)
            return False
        self._anchor_hwnd = hwnd
        self._anchor_class = cls_name
        self._device = dev
        self._anchor_pos = to_virtual_screen_coord(ax + ANCHOR_SIZE // 2, ay + ANCHOR_SIZE // 2, vx, vy)
        return True

    def _cleanup_worker(self) -> None:
        if self._device:
            _user32.DestroySyntheticPointerDevice(self._device)
            self._device = None
        if self._anchor_hwnd:
            _user32.DestroyWindow(self._anchor_hwnd)
            self._anchor_hwnd = None
        if self._anchor_class and _kernel32 is not None:
            _user32.UnregisterClassW(self._anchor_class, _kernel32.GetModuleHandleW(None))
            self._anchor_class = ""

    def _inject(self, contacts: list[Any]) -> bool:
        if not self._device or not contacts:
            return False
        arr = (_POINTER_TYPE_INFO * len(contacts))(*contacts)
        return bool(_user32.InjectSyntheticPointerInput(self._device, arr, len(contacts)))

    def _to_abs_inject(self, x: int, y: int) -> tuple[int, int]:
        abs_x, abs_y = int(x), int(y)
        cap = getattr(self, "capture", None)
        if cap is not None and callable(getattr(cap, "get_abs_cords", None)):
            abs_x, abs_y = cap.get_abs_cords(int(x), int(y))
        vx = int(_user32.GetSystemMetrics(SM_XVIRTUALSCREEN) or 0)
        vy = int(_user32.GetSystemMetrics(SM_YVIRTUALSCREEN) or 0)
        return to_virtual_screen_coord(abs_x, abs_y, vx, vy)

    def _bring_to_front(self) -> None:
        hwnd = getattr(self.hwnd_window, "top_hwnd", None) or getattr(self.hwnd_window, "hwnd", 0)
        if not hwnd:
            return
        try:
            import win32con
            import win32gui

            if win32gui.GetForegroundWindow() == hwnd:
                return
            if win32gui.IsIconic(hwnd):
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass

    def _pump(self) -> None:
        msg = _MSG()
        while _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, PM_REMOVE):
            _user32.TranslateMessage(ctypes.byref(msg))
            _user32.DispatchMessageW(ctypes.byref(msg))

    def _worker_loop(self) -> None:
        ok = self._init_device_in_worker()
        self._ready_event.set()
        if not ok:
            return
        try:
            while not self._stop_event.is_set():
                self._pump()
                timeout = HOLD_KEEPALIVE_SECONDS if self._holding is not None else 0.5
                try:
                    cmd, args, ev = self._cmd_queue.get(timeout=timeout)
                except queue.Empty:
                    if self._holding is not None:
                        if time.monotonic() >= self._hold_deadline:
                            hx, hy = self._holding
                            self._inject([
                                _build_touch_contact(ANCHOR_POINTER_ID, *self._anchor_pos, FLAG_UP),
                                _build_touch_contact(CONTACT_POINTER_ID, hx, hy, FLAG_UP),
                            ])
                            self._holding = None
                        else:
                            hx, hy = self._holding
                            self._inject([
                                _build_touch_contact(ANCHOR_POINTER_ID, *self._anchor_pos, FLAG_UPDATE),
                                _build_touch_contact(CONTACT_POINTER_ID, hx, hy, FLAG_UPDATE),
                            ])
                    continue

                try:
                    if cmd == "stop":
                        break
                    if cmd == "down":
                        ix, iy = self._to_abs_inject(*args)
                        self._bring_to_front()
                        self._inject([
                            _build_touch_contact(ANCHOR_POINTER_ID, *self._anchor_pos, FLAG_DOWN),
                            _build_touch_contact(CONTACT_POINTER_ID, ix, iy, FLAG_DOWN),
                        ])
                        self._holding = (ix, iy)
                        self._hold_deadline = time.monotonic() + HOLD_TIMEOUT_SECONDS
                    elif cmd == "move":
                        ix, iy = self._to_abs_inject(*args)
                        if self._holding is not None:
                            self._inject([
                                _build_touch_contact(ANCHOR_POINTER_ID, *self._anchor_pos, FLAG_UPDATE),
                                _build_touch_contact(CONTACT_POINTER_ID, ix, iy, FLAG_UPDATE),
                            ])
                            self._holding = (ix, iy)
                            self._hold_deadline = time.monotonic() + HOLD_TIMEOUT_SECONDS
                    elif cmd == "up":
                        ix, iy = self._holding if self._holding is not None else self._anchor_pos
                        self._inject([
                            _build_touch_contact(ANCHOR_POINTER_ID, *self._anchor_pos, FLAG_UP),
                            _build_touch_contact(CONTACT_POINTER_ID, ix, iy, FLAG_UP),
                        ])
                        self._holding = None
                    elif cmd == "click":
                        x, y, down_time = args
                        ix, iy = self._to_abs_inject(x + random.randint(-2, 2), y + random.randint(-2, 2))
                        self._bring_to_front()
                        self._inject([
                            _build_touch_contact(ANCHOR_POINTER_ID, *self._anchor_pos, FLAG_DOWN),
                            _build_touch_contact(CONTACT_POINTER_ID, ix, iy, FLAG_DOWN),
                        ])
                        time.sleep(max(0.03, float(down_time)))
                        self._inject([
                            _build_touch_contact(ANCHOR_POINTER_ID, *self._anchor_pos, FLAG_UP),
                            _build_touch_contact(CONTACT_POINTER_ID, ix, iy, FLAG_UP),
                        ])
                finally:
                    if ev is not None:
                        ev.set()
        finally:
            self._cleanup_worker()

    def _dispatch(self, cmd: str, args: Any = None, wait: bool = True) -> None:
        if not self._ensure_worker():
            return
        ev = threading.Event() if wait else None
        self._cmd_queue.put((cmd, args, ev))
        if ev is not None:
            ev.wait(timeout=3.0)

    def mouse_down(self, x: int = -1, y: int = -1, key: str = "left") -> None:
        _ = key
        self._dispatch("down", (int(x), int(y)), wait=True)

    def move(self, x: int, y: int) -> None:
        self._dispatch("move", (int(x), int(y)), wait=True)

    def mouse_up(self, key: str = "left") -> None:
        _ = key
        self._dispatch("up", None, wait=True)

    def click(
        self,
        x: int = -1,
        y: int = -1,
        move_back: bool = False,
        name: str | None = None,
        down_time: float = 0.05,
        key: str = "left",
        **kwargs: Any,
    ) -> None:
        _ = (move_back, name, key, kwargs)
        self._dispatch("click", (int(x), int(y), float(down_time)), wait=True)

    def swipe(
        self,
        from_x: int,
        from_y: int,
        to_x: int,
        to_y: int,
        duration: float = 0.4,
        settle_time: float = 0,
    ) -> None:
        steps = max(8, int(round(max(0.15, float(duration)) * 40)))
        self.mouse_down(from_x, from_y)
        try:
            for i in range(1, steps + 1):
                t = i / steps
                self.move(round(from_x + (to_x - from_x) * t), round(from_y + (to_y - from_y) * t))
                time.sleep(max(0.005, float(duration) / steps))
            if settle_time > 0:
                time.sleep(float(settle_time))
        finally:
            self.mouse_up()

    def on_destroy(self) -> None:
        self._stop_event.set()
        try:
            self._cmd_queue.put_nowait(("stop", None, None))
        except Exception:
            pass
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=1.5)
        self._worker = None
