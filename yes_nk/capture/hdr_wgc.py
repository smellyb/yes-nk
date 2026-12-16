"""Windows HDR 下保持 SDR 色彩准确度的 WGC 截图封装（对齐 YES-BD2 src/capture/hdr_wgc.py）。

开启 Windows HDR 时，系统在线性 scRGB 中按 SDR 白电平缩放渲染。若按常规 8-bit WGC 采图，
高亮度通道会被裁剪过曝；本模块自动检测显示器 HDR 状态，切换为 16-bit float scRGB 采图
并经预计算 sRGB LUT 还原为游戏原始 SDR BGRA 帧。
"""

from __future__ import annotations

import ctypes
import logging
import time
from typing import Any

import numpy as np

from yes_nk.compat.windows_graphics import apply_pending_reset, request_reset_after_frame

try:
    import cv2
except Exception:  # pragma: no cover - 无 OpenCV 环境回退纯 NumPy 转换
    cv2 = None  # type: ignore[assignment]

try:
    from ok.device.capture_methods.bitblt_utils import PBYTE
    from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod
    from ok.util.logger import Logger

    logger = Logger.get_logger(__name__)
    _HAS_OK_WGC = True
except Exception:  # pragma: no cover - 无 ok-script 环境下允许独立导入并单测纯函数
    PBYTE = ctypes.POINTER(ctypes.c_ubyte)
    WindowsGraphicsCaptureMethod = object  # type: ignore[assignment,misc]
    logger = logging.getLogger(__name__)
    _HAS_OK_WGC = False

DXGI_FORMAT_R16G16B16A16_FLOAT = 10
FORMAT_8BIT = "8bit"
FORMAT_FLOAT = "fp16"
HDR_CHECK_SECONDS = 3.0
STALE_SURFACE_RESET_FRAMES = 3
DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL = 11


def srgb_lut_for_float16(white: float) -> np.ndarray:
    """为所有 float16 编码预生成线性 scRGB -> uint8 sRGB 查找表。"""
    values = (
        np.arange(65536, dtype=np.uint32)
        .astype(np.uint16)
        .view(np.float16)
        .astype(np.float64)
    )
    values = np.nan_to_num(values, nan=0.0, posinf=white, neginf=0.0)
    linear = np.clip(values / max(float(white), 1e-3), 0.0, 1.0)
    encoded = np.where(
        linear <= 0.0031308,
        linear * 12.92,
        1.055 * np.power(linear, 1.0 / 2.4) - 0.055,
    )
    return np.clip(np.round(encoded * 255.0), 0, 255).astype(np.uint8)


def float16_rgba_to_bgra(raw: np.ndarray, lut: np.ndarray) -> np.ndarray:
    """将 (H, W, 4) uint16 打包的 float16 RGBA 查表并转换为 (H, W, 4) uint8 BGRA。"""
    rgb = lut[raw[:, :, :3]]
    if cv2 is not None:
        return cv2.cvtColor(rgb, cv2.COLOR_RGB2BGRA)
    bgra = np.empty((rgb.shape[0], rgb.shape[1], 4), dtype=np.uint8)
    bgra[:, :, 0] = rgb[:, :, 2]
    bgra[:, :, 1] = rgb[:, :, 1]
    bgra[:, :, 2] = rgb[:, :, 0]
    bgra[:, :, 3] = 255
    return bgra


def display_hdr_white(hwnd: int) -> tuple[bool, float, str]:
    """查询目标窗口所在显示器的 (HDR开启, SDR白电平倍率, 说明)。"""
    try:
        from ok.util import gpu_driver_settings as gds

        device_name = gds._monitor_device_name_from_hwnd(hwnd)
        for path in gds._query_active_display_paths():
            source_name = gds._displayconfig_source_name(path.sourceInfo)
            if device_name and source_name.lower() != device_name.lower():
                continue
            colour = gds._displayconfig_advanced_color_info(path.targetInfo)
            if colour is None or not colour.value & 0x2:
                return False, 1.0, f"{source_name or '?'}: HDR off"
            white = _sdr_white_level(gds, path.targetInfo)
            return True, white, f"{source_name or '?'}: HDR on, SDR white {white * 80:.0f} nits"
        return False, 1.0, f"no display path for {device_name or 'window'}"
    except Exception as exc:
        return False, 1.0, f"HDR check failed: {exc}"


def _sdr_white_level(gds: Any, target_info: Any) -> float:
    class SdrWhiteLevel(ctypes.Structure):
        _fields_ = [
            ("header", gds.DISPLAYCONFIG_DEVICE_INFO_HEADER),
            ("SDRWhiteLevel", ctypes.c_uint32),
        ]

    info = SdrWhiteLevel()
    info.header.type = DISPLAYCONFIG_DEVICE_INFO_GET_SDR_WHITE_LEVEL
    info.header.size = ctypes.sizeof(SdrWhiteLevel)
    info.header.adapterId = target_info.adapterId
    info.header.id = target_info.id
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.DisplayConfigGetDeviceInfo.argtypes = [ctypes.POINTER(gds.DISPLAYCONFIG_DEVICE_INFO_HEADER)]
    user32.DisplayConfigGetDeviceInfo.restype = ctypes.c_long
    status = user32.DisplayConfigGetDeviceInfo(
        ctypes.cast(ctypes.byref(info), ctypes.POINTER(gds.DISPLAYCONFIG_DEVICE_INFO_HEADER))
    )
    if status != 0 or not info.SDRWhiteLevel:
        return 1.0
    return max(0.5, info.SDRWhiteLevel / 1000.0)


class HdrAwareWindowsGraphicsCapture(WindowsGraphicsCaptureMethod):  # type: ignore[valid-type,misc]
    """自动感知 HDR 状态并在 fp16 / 8-bit 帧池间切换的 WGC 截图类。"""

    pull_frames = True

    def __init__(self, hwnd_window: Any) -> None:
        self._pixel_format = FORMAT_8BIT
        self._hdr_white: float | None = None
        self._hdr_lut: np.ndarray | None = None
        self._hdr_checked_at = 0.0
        self._cputex_key = None
        self._stale_surface_frames = 0
        self._ok_nk_pending_reset = None
        if _HAS_OK_WGC:
            super().__init__(hwnd_window)
        else:
            self.hwnd_window = hwnd_window

    def start_or_stop(self, capture_cursor: bool = False) -> Any:
        if not _HAS_OK_WGC:
            return False
        with self.lock:
            apply_pending_reset(self)
            old_pool = self.frame_pool
        started = super().start_or_stop(capture_cursor)
        if started and getattr(self, "frame_pool", None) is not None:
            if self.frame_pool is not old_pool:
                self._pixel_format = FORMAT_8BIT
            self._sync_hdr(force=self.frame_pool is not old_pool)
        return started

    def _sync_hdr(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._hdr_checked_at < HDR_CHECK_SECONDS:
            return
        self._hdr_checked_at = now
        enabled, white, detail = display_hdr_white(self.get_capture_hwnd())
        if enabled and (self._hdr_white is None or abs(white - self._hdr_white) > 1e-3):
            self._hdr_lut = srgb_lut_for_float16(white)
            logger.info(f"HDR capture: {detail}")
        self._hdr_white = white if enabled else None
        wanted = FORMAT_FLOAT if enabled else FORMAT_8BIT
        if wanted != self._pixel_format:
            logger.info(f"WGC pixel format {self._pixel_format} -> {wanted} ({detail})")
            self._pixel_format = wanted
            with self.lock:
                if self.frame_pool is not None and self.last_size is not None:
                    self.reset_framepool(self.last_size)

    def reset_framepool(self, size, reset_device=False):
        if getattr(self, "_ok_nk_frame_open", False):
            request_reset_after_frame(self, size, reset_device)
            return
        from ok.rotypes.Windows.Graphics.DirectX import DirectXPixelFormat

        logger.info(f"reset_framepool {self._pixel_format}")
        self._ok_nk_pending_reset = None
        self._stale_surface_frames = 0
        if self.cputex:
            self.cputex.Release()
            self.cputex = None
            self._cputex_key = None
        if reset_device:
            self.create_device()
        pixel_format = (
            DirectXPixelFormat.R16G16B16A16Float
            if self._pixel_format == FORMAT_FLOAT
            else DirectXPixelFormat.B8G8R8A8UIntNormalized
        )
        self.frame_pool.Recreate(self.rtdevice, pixel_format, 2, size)

    def convert_dx_frame(self, frame):
        """The base conversion, reading 16-bit float frames too.

        Never reads past the texture it mapped, and never recreates the frame
        pool or the device while ``frame`` is open (player crash logs 12-13 and
        12-14: access violation here and in the frame's Close())."""

        dxdevice = getattr(self, "dxdevice", None)
        immediate_dc = getattr(self, "immediatedc", None)
        if not frame or dxdevice is None or immediate_dc is None:
            return None

        if frame.ContentSize.Width != self.last_size.Width or frame.ContentSize.Height != self.last_size.Height:
            logger.info("need_reset_framepool")
            self.last_size = frame.ContentSize
            request_reset_after_frame(self, frame.ContentSize)
            return None

        tex = None
        mapped = False
        try:
            tex = frame.Surface.astype(self.IDirect3DDxgiInterfaceAccess).GetInterface(
                self.d3d11.ID3D11Texture2D.GUID).astype(self.d3d11.ID3D11Texture2D)
            desc = tex.GetDesc()
            height, width = self.last_size.Height, self.last_size.Width
            if desc.Width < width or desc.Height < height:
                # The frame's picture is smaller than the window: a frame the
                # pool had queued before it was recreated for a bigger window
                # (it already carries the new ContentSize).  Reading
                # ContentSize rows from it runs past the mapped memory.
                self._note_stale_surface(desc, width, height)
                return None
            self._stale_surface_frames = 0
            key = (desc.Format, desc.Width, desc.Height)
            if self.cputex is None or self._cputex_key != key:
                # A copy target of another size is a copy D3D drops while
                # the read below still uses the window size.
                if self.cputex is not None:
                    self.cputex.Release()
                    self.cputex = None
                    self._cputex_key = None
                desc.Usage = self.d3d11.D3D11_USAGE_STAGING
                desc.CPUAccessFlags = self.d3d11.D3D11_CPU_ACCESS_READ
                desc.BindFlags = 0
                desc.MiscFlags = 0
                self.cputex = dxdevice.CreateTexture2D(ctypes.byref(desc), None)
                self._cputex_key = key

            immediate_dc.CopyResource(self.cputex, tex)
            mapinfo = immediate_dc.Map(self.cputex, 0, self.d3d11.D3D11_MAP_READ, 0)
            mapped = True
            is_float = key[0] == DXGI_FORMAT_R16G16B16A16_FLOAT
            pixel_bytes = 8 if is_float else 4
            if not mapinfo.pData or mapinfo.RowPitch < width * pixel_bytes:
                logger.info(
                    f"WGC skipped a frame: row pitch {mapinfo.RowPitch} for {width}x{height}"
                )
                return None
            if is_float:
                raw = np.ctypeslib.as_array(
                    ctypes.cast(mapinfo.pData, ctypes.POINTER(ctypes.c_uint16)),
                    (height, mapinfo.RowPitch // 8, 4),
                )[:, :width]
                lut = self._hdr_lut if self._hdr_lut is not None else srgb_lut_for_float16(1.0)
                return float16_rgba_to_bgra(raw, lut)
            return np.ctypeslib.as_array(
                ctypes.cast(mapinfo.pData, PBYTE), (height, mapinfo.RowPitch // 4, 4)
            )[:, :width].copy()
        except OSError as e:
            if e.winerror == self.d3d11.DXGI_ERROR_DEVICE_REMOVED or e.winerror == self.d3d11.DXGI_ERROR_DEVICE_RESET:
                logger.error("convert_dx_frame win error", e)
                request_reset_after_frame(self, frame.ContentSize, reset_device=True)
            else:
                raise
        finally:
            if mapped:
                immediate_dc.Unmap(self.cputex, 0)
            if tex is not None:
                tex.Release()
        return None

    def _note_stale_surface(self, desc, width: int, height: int) -> None:
        self._stale_surface_frames += 1
        if self._stale_surface_frames == 1:
            logger.info(
                f"WGC skipped a frame: picture {desc.Width}x{desc.Height} "
                f"is smaller than the window {width}x{height}"
            )
        if self._stale_surface_frames >= STALE_SURFACE_RESET_FRAMES:
            # Not one queued frame but a pool that stayed small: rebuild it
            # (after this frame is closed) at the window size.
            logger.info(
                f"WGC picture stayed {desc.Width}x{desc.Height} for "
                f"{self._stale_surface_frames} frames: frame pool rebuilt at {width}x{height}"
            )
            self._stale_surface_frames = 0
            request_reset_after_frame(self, self.last_size)


def install() -> bool:
    """将 ok-script 中的 WGC 截图类替换为支持 HDR 自动还原的版本。"""
    if not _HAS_OK_WGC:
        return False
    try:
        from ok.device.capture_methods import update
        from yes_nk.compat.windows_graphics import patch_windows_graphics_capture_class

        patch_windows_graphics_capture_class(WindowsGraphicsCaptureMethod)

        if update.WindowsGraphicsCaptureMethod is not HdrAwareWindowsGraphicsCapture:
            update.WindowsGraphicsCaptureMethod = HdrAwareWindowsGraphicsCapture
        return True
    except Exception:
        return False
