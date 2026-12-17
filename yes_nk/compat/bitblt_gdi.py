"""基于纯 GDI 句柄的线程安全 BitBlt 截图补丁（对齐 YES-BD2 src/compat/bitblt_gdi.py）。

避免 pywin32 MFC 临时 CDC 对象绑定创建线程并在工作线程退出后被释放，
从而引发 mfc140u.dll 访问冲突崩溃。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import importlib
import logging
import sys
from typing import Any

import numpy as np

try:  # OpenCV 仅用于把 GetDIBits 的 32bpp BGRA 缓冲转成 C 连续 3 通道 BGR；缺失时退回 NumPy
    import cv2
except Exception:  # pragma: no cover
    cv2 = None  # type: ignore[assignment]

try:
    from ok.util.logger import Logger

    logger = Logger.get_logger(__name__)
except Exception:  # pragma: no cover
    logger = logging.getLogger(__name__)

PW_RENDERFULLCONTENT = 0x00000002
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0
BGRA_CHANNEL_COUNT = 4
_PATCH_MARKER = "_ok_nk_plain_gdi_bitblt"


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


class _Gdi:
    """使用独立 WinDLL 句柄的强类型 user32/gdi32 调用，不污染全局 ctypes.windll。"""

    def __init__(self, user32: Any = None, gdi32: Any = None) -> None:
        if user32 is None:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
        if gdi32 is None:
            gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        HANDLE = ctypes.c_void_p
        self._typed(user32, "GetWindowDC", HANDLE, [HANDLE])
        self._typed(user32, "GetDC", HANDLE, [HANDLE])
        self._typed(user32, "ReleaseDC", ctypes.c_int, [HANDLE, HANDLE])
        self._typed(user32, "PrintWindow", wintypes.BOOL, [HANDLE, HANDLE, wintypes.UINT])
        self._typed(gdi32, "CreateCompatibleDC", HANDLE, [HANDLE])
        self._typed(gdi32, "CreateCompatibleBitmap", HANDLE, [HANDLE, ctypes.c_int, ctypes.c_int])
        self._typed(gdi32, "SelectObject", HANDLE, [HANDLE, HANDLE])
        self._typed(gdi32, "DeleteObject", wintypes.BOOL, [HANDLE])
        self._typed(gdi32, "DeleteDC", wintypes.BOOL, [HANDLE])
        self._typed(
            gdi32,
            "BitBlt",
            wintypes.BOOL,
            [
                HANDLE,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                HANDLE,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.DWORD,
            ],
        )
        self._typed(
            gdi32,
            "GetDIBits",
            ctypes.c_int,
            [
                HANDLE,
                HANDLE,
                wintypes.UINT,
                wintypes.UINT,
                ctypes.c_void_p,
                ctypes.POINTER(BITMAPINFO),
                wintypes.UINT,
            ],
        )

    def _typed(self, dll: Any, name: str, restype: Any, argtypes: list[Any]) -> None:
        function = getattr(dll, name)
        function.restype = restype
        function.argtypes = argtypes
        setattr(self, name, function)


_gdi: _Gdi | None = None


def _api() -> _Gdi:
    global _gdi
    if _gdi is None:
        _gdi = _Gdi()
    return _gdi


def _handle(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    getter = getattr(value, "GetHandle", None) or getattr(value, "GetSafeHdc", None)
    try:
        return int(getter()) if getter else 0
    except Exception:
        return 0


def _release_cached(context: Any) -> None:
    gdi = _api()
    memory_dc = _handle(getattr(context, "compatible_dc", None))
    bitmap = _handle(getattr(context, "bitmap", None))
    if memory_dc:
        gdi.DeleteDC(memory_dc)
    if bitmap:
        gdi.DeleteObject(bitmap)
    window_dc = _handle(getattr(context, "window_dc", None))
    if window_dc:
        gdi.ReleaseDC(getattr(context, "last_hwnd", 0) or 0, window_dc)
    context.window_dc = None
    context.dc_object = None
    context.compatible_dc = None
    context.bitmap = None
    context.last_width = 0
    context.last_height = 0


def clean_up_bitblt(context: Any) -> None:
    try:
        _release_cached(context)
    except Exception as exc:
        logger.warning(f"clean_up_bitblt: {exc}")
    context.last_hwnd = 0


def clean_up_desktop_bitblt(context: Any) -> None:
    try:
        _release_cached(context)
    except Exception as exc:
        logger.warning(f"clean_up_desktop_bitblt: {exc}")


def _ensure_buffer(context: Any, source_dc: int, width: int, height: int) -> None:
    if (
        getattr(context, "compatible_dc", None)
        and getattr(context, "bitmap", None)
        and getattr(context, "last_width", 0) == width
        and getattr(context, "last_height", 0) == height
    ):
        return
    _release_cached(context)
    gdi = _api()
    memory_dc = gdi.CreateCompatibleDC(source_dc)
    if not memory_dc:
        raise OSError("CreateCompatibleDC failed")
    bitmap = gdi.CreateCompatibleBitmap(source_dc, width, height)
    if not bitmap:
        gdi.DeleteDC(memory_dc)
        raise OSError("CreateCompatibleBitmap failed")
    context.compatible_dc = int(memory_dc)
    context.bitmap = int(bitmap)
    context.last_width = width
    context.last_height = height


def _copy_pixels(context: Any, source_dc: int, width: int, height: int, x: int, y: int) -> np.ndarray:
    gdi = _api()
    _ensure_buffer(context, source_dc, width, height)
    memory_dc = context.compatible_dc
    old_bitmap = gdi.SelectObject(memory_dc, context.bitmap)
    if not old_bitmap:
        raise OSError("Select bitmap object failed")
    try:
        if not gdi.BitBlt(memory_dc, 0, 0, width, height, source_dc, x, y, SRCCOPY):
            raise OSError(f"BitBlt failed ({ctypes.get_last_error()})")
    finally:
        gdi.SelectObject(memory_dc, old_bitmap)
    info = BITMAPINFO()
    info.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    info.bmiHeader.biWidth = width
    info.bmiHeader.biHeight = -height
    info.bmiHeader.biPlanes = 1
    info.bmiHeader.biBitCount = 32
    info.bmiHeader.biCompression = BI_RGB
    image = np.empty((height, width, BGRA_CHANNEL_COUNT), dtype=np.uint8)
    lines = gdi.GetDIBits(
        memory_dc,
        context.bitmap,
        0,
        height,
        image.ctypes.data,
        ctypes.byref(info),
        DIB_RGB_COLORS,
    )
    if lines != height:
        raise OSError(f"GetDIBits read {lines}/{height} rows")
    # 返回 C 连续 3 通道 BGR（与 ok 其它抓帧法一致，alpha 字节本来也恒为 0）：
    # ok 的 BaseCaptureMethod.get_frame() 只会把 4 通道帧切成 frame[:, :, :3] 的非连续
    # strided 视图，下游每次 cv2/NumPy 全帧操作都会隐式拷贝整帧 1920×1080×3（实测 ~12 ms）；
    # 这里一次性用 SIMD cvtColor(BGRA->BGR) 去掉 alpha（实测 ~1.7 ms），base.get_frame()
    # 的 shape[2] == 4 分支不再触发，FrozenWatch/note_frame/matchTemplate 全部零拷贝消费。
    if cv2 is not None:
        return cv2.cvtColor(image, cv2.COLOR_BGRA2BGR)
    return np.ascontiguousarray(image[..., :3])


def capture_by_bitblt(
    context: Any,
    hwnd: int,
    width: int,
    height: int,
    x: int,
    y: int,
    render_full_content: bool,
) -> np.ndarray | None:
    if hwnd <= 0 or width <= 0 or height <= 0:
        logger.debug(f"capture_by_bitblt invalid params: hwnd={hwnd}, w={width}, h={height}")
        return None
    gdi = _api()
    if getattr(context, "last_hwnd", 0) != hwnd:
        _release_cached(context)
        context.last_hwnd = hwnd
    for attempt in range(2):
        window_dc = gdi.GetWindowDC(hwnd)
        if not window_dc:
            logger.error(f"capture_by_bitblt: GetWindowDC failed for hwnd={hwnd}")
            return None
        try:
            if render_full_content:
                gdi.PrintWindow(hwnd, window_dc, PW_RENDERFULLCONTENT)
            return _copy_pixels(context, window_dc, width, height, x, y)
        except Exception as exc:
            logger.error(f"capture_by_bitblt exception (try {attempt + 1}): {exc}")
            _release_cached(context)
        finally:
            gdi.ReleaseDC(hwnd, window_dc)
    return None


def capture_desktop_by_bitblt(
    context: Any, width: int, height: int, x: int, y: int
) -> np.ndarray | None:
    if width <= 0 or height <= 0:
        logger.error(f"capture_desktop_by_bitblt invalid params: w={width}, h={height}")
        return None
    gdi = _api()
    for attempt in range(2):
        screen_dc = gdi.GetDC(None)
        if not screen_dc:
            logger.error("capture_desktop_by_bitblt: GetDC failed")
            return None
        try:
            return _copy_pixels(context, screen_dc, width, height, x, y)
        except Exception as exc:
            logger.error(f"capture_desktop_by_bitblt exception (try {attempt + 1}): {exc}")
            _release_cached(context)
        finally:
            gdi.ReleaseDC(None, screen_dc)
    return None


_REPLACED = {
    "capture_by_bitblt": capture_by_bitblt,
    "clean_up_bitblt": clean_up_bitblt,
    "capture_desktop_by_bitblt": capture_desktop_by_bitblt,
    "clean_up_desktop_bitblt": clean_up_desktop_bitblt,
}

_OK_MODULES = (
    "ok.device.capture_methods.bitblt_utils",
    "ok.device.capture_methods.bitblt",
    "ok.device.capture_methods.windows_graphics",
    "ok.device.capture_methods",
)


def install() -> bool:
    """将 ok-script 的 win32ui BitBlt 辅助函数替换为纯 GDI 句柄实现。"""
    if sys.platform != "win32":
        return False
    try:
        utils = importlib.import_module("ok.device.capture_methods.bitblt_utils")
    except Exception:
        return False
    if getattr(utils, _PATCH_MARKER, False):
        return True
    for name in _OK_MODULES:
        try:
            module = importlib.import_module(name)
        except Exception:
            continue
        for attr, replacement in _REPLACED.items():
            if hasattr(module, attr):
                setattr(module, attr, replacement)
    setattr(utils, _PATCH_MARKER, True)
    return True
