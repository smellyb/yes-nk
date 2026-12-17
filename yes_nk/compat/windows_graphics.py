"""Windows 10/11 WGC 截图稳定性与尺寸去抖补丁（对齐 YES-BD2 src/compat/windows_graphics.py）。"""

from __future__ import annotations

from dataclasses import dataclass
import atexit
import ctypes
import logging
import sys
import threading
import time
from typing import Any

import numpy as np

try:
    from ok.util.logger import Logger

    logger = Logger.get_logger(__name__)
except Exception:  # pragma: no cover
    logger = logging.getLogger(__name__)

WGC_RESIZE_STABLE_SECONDS = 0.8
WGC_MIN_CAPTURE_SIZE = (1280, 720)
WGC_INVALID_SIZE_LOG_INTERVAL = 5.0
_WGC_PATCH_MARKER = "_ok_nk_resize_stability_enabled"
_HWND_PATCH_MARKER = "_ok_nk_capture_identity_enabled"


@dataclass
class ResizeStabilityGate:
    """持续观察窗口采图尺寸，稳定保持 ``delay_seconds`` 后才重建帧池。"""

    delay_seconds: float = WGC_RESIZE_STABLE_SECONDS
    observed_size: tuple[int, int] | None = None
    changed_at: float = 0.0
    active: bool = False

    def observe(self, size: tuple[int, int], now: float) -> bool:
        if not self.active or size != self.observed_size:
            self.observed_size = size
            self.changed_at = now
            self.active = True
            return False
        return now - self.changed_at >= self.delay_seconds

    def defer(self, now: float) -> None:
        self.changed_at = now

    def clear(self) -> None:
        self.observed_size = None
        self.changed_at = 0.0
        self.active = False


def _windows_graphics_available() -> bool:
    try:
        from ok.util import window as ok_window
        from ok.rotypes.roapi import GetActivationFactory
        from ok.rotypes.Windows.Graphics.Capture import IGraphicsCaptureItemInterop
    except Exception:
        return False

    if ok_window.WINDOWS_BUILD_NUMBER < ok_window.WGC_MIN_BUILD:
        return False
    try:
        GetActivationFactory("Windows.Graphics.Capture.GraphicsCaptureItem").astype(
            IGraphicsCaptureItemInterop
        )
        return True
    except Exception as exc:
        ok_window.logger.error(f"check WGC available failed: {exc}", exception=exc)
        return False


def _capture_size(size: object) -> tuple[int, int]:
    if isinstance(size, tuple):
        return int(size[0]), int(size[1])
    return int(getattr(size, "Width", 0)), int(getattr(size, "Height", 0))


def _valid_capture_size(size: object) -> bool:
    width, height = _capture_size(size)
    min_width, min_height = WGC_MIN_CAPTURE_SIZE
    return width >= min_width and height >= min_height


def _frame_has_visible_pixels(frame: object) -> bool:
    if not isinstance(frame, np.ndarray) or frame.size == 0:
        return False
    if frame.ndim >= 3 and frame.shape[2] >= 3:
        frame = frame[:, :, :3]
    return bool(np.any(frame))


def _capture_can_produce_visible_frame(capture: Any, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    blank_frames = 0
    while time.monotonic() < deadline:
        try:
            frame = capture.get_frame()
        except Exception as exc:
            logger.warning(f"{capture.get_name()} did not produce a frame: {exc}")
            return False
        if frame is not None:
            if _frame_has_visible_pixels(frame):
                return True
            blank_frames += 1
        time.sleep(0.05)
    if blank_frames:
        logger.warning(
            f"{capture.get_name()} produced only blank frames within {timeout}s; trying next capture method"
        )
    else:
        logger.warning(f"{capture.get_name()} did not produce a frame within {timeout}s")
    return False


def _capture_identity_signature(hwnd_window: object) -> tuple:
    hwnds = tuple(
        hwnd_info[0] for hwnd_info in (getattr(hwnd_window, "hwnds", None) or [])
    )
    return (
        getattr(hwnd_window, "hwnd", 0),
        getattr(hwnd_window, "top_hwnd", 0),
        hwnds,
    )


def patch_hwnd_capture_target_signature(hwnd_window_class: type) -> None:
    if getattr(hwnd_window_class, _HWND_PATCH_MARKER, False):
        return
    hwnd_window_class.capture_target_signature = property(_capture_identity_signature)  # type: ignore[attr-defined]
    setattr(hwnd_window_class, _HWND_PATCH_MARKER, True)


# ---------------------------------------------------------------- exe cache
# ok 的 HwndWindow 线程每 0.2s 调一次 find_hwnd → EnumWindows，对每个可见顶层窗口调
# get_exe_by_hwnd → GetWindowThreadProcessId + psutil.Process(pid).name()/exe()/cmdline()。
# 进程名/路径/cmdline 在数秒内不会变化，这里加一层按 (hwnd, pid) 的 TTL 缓存：
# pid 每次都现取（user32 调用，极轻），hwnd 被新进程复用时 pid 变化自然换 key。

EXE_CACHE_TTL = 3.0
EXE_CACHE_MAX_ENTRIES = 512
_EXE_CACHE_MARKER = "_ok_nk_exe_cache"


def _default_pid_of_hwnd(hwnd: Any) -> int:
    try:
        import win32process

        _, pid = win32process.GetWindowThreadProcessId(int(hwnd))
        return int(pid or 0)
    except Exception:
        return 0


def make_cached_get_exe_by_hwnd(
    original: Any,
    ttl: float = EXE_CACHE_TTL,
    clock: Any = time.monotonic,
    pid_of_hwnd: Any = None,
) -> Any:
    """包装 ``get_exe_by_hwnd(hwnd)``：按 (hwnd, pid) 缓存 ``(name, exe, cmdline)`` ``ttl`` 秒。

    ``clock`` 与 ``pid_of_hwnd`` 可注入，便于单测验证命中/过期。
    """
    pid_getter = pid_of_hwnd or _default_pid_of_hwnd
    cache: dict[tuple[int, int], tuple[float, Any]] = {}
    lock = threading.Lock()

    def cached_get_exe_by_hwnd(hwnd: Any) -> Any:
        pid = int(pid_getter(hwnd) or 0)
        if pid <= 0:
            return "", "", ""
        key = (int(hwnd or 0), pid)
        now = clock()
        with lock:
            entry = cache.get(key)
            if entry is not None and now - entry[0] < ttl:
                return entry[1]
        result = original(hwnd)
        with lock:
            cache[key] = (now, result)
            if len(cache) > EXE_CACHE_MAX_ENTRIES:
                for stale_key in [k for k, v in cache.items() if now - v[0] >= ttl]:
                    cache.pop(stale_key, None)
        return result

    setattr(cached_get_exe_by_hwnd, _EXE_CACHE_MARKER, True)
    setattr(cached_get_exe_by_hwnd, "_ok_nk_exe_cache_ttl", float(ttl))
    setattr(cached_get_exe_by_hwnd, "_ok_nk_exe_cache_entries", cache)
    return cached_get_exe_by_hwnd


def install_exe_cache_on_module(
    module: Any,
    ttl: float = EXE_CACHE_TTL,
    clock: Any = None,
    pid_of_hwnd: Any = None,
) -> bool:
    """为 ``module.get_exe_by_hwnd`` 安装 TTL 缓存（幂等；模块无该函数时返回 False）。"""
    original = getattr(module, "get_exe_by_hwnd", None)
    if original is None:
        return False
    if getattr(original, _EXE_CACHE_MARKER, False):
        return True
    options: dict[str, Any] = {"ttl": ttl}
    if clock is not None:
        options["clock"] = clock
    if pid_of_hwnd is not None:
        options["pid_of_hwnd"] = pid_of_hwnd
    setattr(module, "get_exe_by_hwnd", make_cached_get_exe_by_hwnd(original, **options))
    return True


def install_get_exe_by_hwnd_cache(ttl: float = EXE_CACHE_TTL) -> bool:
    """为 ``ok.util.window.get_exe_by_hwnd`` 及已加载 ok 模块里的直接引用安装 TTL 缓存（幂等）。"""
    try:
        from ok.util import window as ok_window
    except Exception:
        return False
    original = getattr(ok_window, "get_exe_by_hwnd", None)
    if original is None:
        return False
    if not getattr(original, _EXE_CACHE_MARKER, False):
        install_exe_cache_on_module(ok_window, ttl=ttl)
    cached = ok_window.get_exe_by_hwnd
    for module_name, module in list(sys.modules.items()):
        if module is None or not module_name.startswith("ok"):
            continue
        try:
            if getattr(module, "get_exe_by_hwnd", None) is original:
                setattr(module, "get_exe_by_hwnd", cached)
        except Exception:
            continue
    return True


def _resize_gate(capture: object) -> ResizeStabilityGate:
    gate = getattr(capture, "_ok_nk_resize_gate", None)
    if gate is None:
        gate = ResizeStabilityGate()
        setattr(capture, "_ok_nk_resize_gate", gate)
    return gate


def _supported_target_signature(capture: object) -> tuple | None:
    return getattr(capture, "_ok_nk_supported_target_signature", None)


def _remember_supported_target(capture: Any) -> None:
    window = getattr(capture, "hwnd_window", None)
    if window is not None:
        capture._ok_nk_supported_target_signature = _capture_identity_signature(window)


def request_reset_after_frame(capture, size, reset_device: bool = False) -> None:
    """Ask for a frame pool (and device) rebuild once the open frame is
    closed: rebuilding under an open frame is what the frame's Close() then
    trips over."""

    pending = getattr(capture, "_ok_nk_pending_reset", None)
    reset_device = reset_device or bool(pending and pending[1])
    capture._ok_nk_pending_reset = (size, reset_device)


def apply_pending_reset(capture) -> bool:
    """Run a rebuild asked for by request_reset_after_frame.  Call only with
    no frame open (after Close(), under the capture lock)."""

    pending = getattr(capture, "_ok_nk_pending_reset", None)
    if not pending or getattr(capture, "_ok_nk_frame_open", False):
        return False
    capture._ok_nk_pending_reset = None
    size, reset_device = pending
    if getattr(capture, "frame_pool", None) is None:
        return False
    try:
        if reset_device:
            capture.reset_framepool(size, True)
        else:
            capture.reset_framepool(size)
    except Exception as exc:  # a frame that fails again asks again
        logger.error(f"WGC frame pool rebuild failed: {exc}", exc)
        return False
    return True


def _real_frame(frame):
    """ok's TryGetNextFrame always returns a wrapper; with no frame waiting it
    wraps a NULL pointer (2K clone live test 12-14: every pull then failed
    with "NULL COM pointer access").  None for that."""

    if frame is None:
        return None
    if hasattr(frame, "value") and not frame.value:
        return None
    return frame


def process_next_frame(self, convert: bool) -> tuple[bool, object]:
    """Take one frame from the pool, convert it when ``convert``, close it,
    then run any resize/rebuild, all under the capture lock.

    Returns (a frame was taken, the converted picture or None)."""

    next_frame = None
    frame = None
    reset_size: tuple[int, int] | None = None
    close_for_invalid_size = False
    gate = _resize_gate(self)

    with self.lock:
        if self.exit_event.is_set() or getattr(self, "_ok_nk_frame_open", False):
            return False, None
        try:
            if self.frame_pool is not None:
                next_frame = _real_frame(self.frame_pool.TryGetNextFrame())
            if next_frame is not None:
                self._ok_nk_frame_open = True
                self.last_frame_time = time.time()
                observed_size = _capture_size(next_frame.ContentSize)
                current_size = _capture_size(self.last_size)
                now = time.monotonic()

                if gate.active or observed_size != current_size:
                    stable = gate.observe(observed_size, now)
                    if stable:
                        if (
                            _valid_capture_size(observed_size)
                            or _supported_target_signature(self) is None
                        ):
                            if observed_size != current_size:
                                reset_size = observed_size
                            else:
                                gate.clear()
                        else:
                            close_for_invalid_size = True
                elif convert:
                    if _valid_capture_size(observed_size):
                        _remember_supported_target(self)
                    frame = self.convert_dx_frame(next_frame)
        except Exception as exc:
            logger.error(f"WGC frame error {exc}")
            frame = None
        finally:
            if next_frame is not None:
                if hasattr(next_frame, "Close"):
                    try:
                        next_frame.Close()
                    except Exception as exc:
                        # Do not attempt Recreate on a possibly live surface.
                        logger.error(f"WGC frame close failed: {exc}")
                        self._ok_nk_pending_reset = None
                        raise
                self._ok_nk_frame_open = False

        # Recreate or close only after the current frame is closed. Keeping
        # this under the same lock prevents close() from releasing D3D
        # resources in parallel with the resize operation.
        if close_for_invalid_size or reset_size is not None or gate.active:
            # Closing, or a rebuild at the new size (now or once the size
            # holds still), replaces any rebuild convert_dx_frame asked for.
            self._ok_nk_pending_reset = None
        else:
            apply_pending_reset(self)

        if close_for_invalid_size:
            logger.info(
                "WGC closing after the established capture shrank below the "
                f"supported size: {observed_size[0]}x{observed_size[1]}"
            )
            self.close()
            return True, None

        if reset_size is not None:
            try:
                from ok.rotypes.Windows.Graphics import SizeInt32

                size = SizeInt32(*reset_size)
                self.reset_framepool(size)
                self.last_size = size
                gate.clear()
                if _valid_capture_size(reset_size):
                    _remember_supported_target(self)
                logger.info(
                    "WGC frame pool resized once after stability: "
                    f"{reset_size[0]}x{reset_size[1]}"
                )
            except Exception as exc:
                gate.defer(time.monotonic())
                logger.error(
                    f"WGC stable resize failed for {reset_size}: {exc}",
                    exception=exc,
                )

        return next_frame is not None, frame



# ---------------------------------------------------------------- pull mode
#
# Player crash logs 12-13 / 12-14 (v0.5.41-v0.5.45): "access violation" three
# times inside the FrameArrived callback - copying the frame, releasing it,
# reading one of its properties.  That callback is called by Windows on its
# own thread pool through a ctypes COM delegate.  In pull mode nothing is
# registered with Windows at all: the thread asking for a picture takes the
# newest frame from the pool itself (TryGetNextFrame), copies it and closes
# it, and the pool is created, rebuilt and closed under the same lock by the
# same callers.  No Windows thread ever runs our code or touches a frame.

# 原 0.004（250Hz 忙等）：无新帧时反复唤醒线程空转，D4 实测对 6C/12T 笔记本是明显噪声；
# 0.012（~83Hz）仍远快于游戏帧间隔，首帧响应不受影响。
WGC_PULL_INTERVAL = 0.012
# Frames left in the pool from before a request are thrown away first (they
# can be seconds old: a full pool keeps its oldest frames).
WGC_DRAIN_LIMIT = 8
WGC_PULL_RESTART_SECONDS = 10.0


def start_or_stop_pull(self, capture_cursor=False):
    """ok-script 2.0.6 WindowsGraphicsCaptureMethod.start_or_stop without
    add_FrameArrived / add_Closed (no Windows callbacks into Python)."""

    with self.lock:
        if self.exit_event.is_set():
            self.close()
            return False
        if not self.hwnd_window.exists:
            self.close()
            return False

        capture_hwnd = self.get_capture_hwnd()
        if not capture_hwnd:
            logger.warning(f"start_or_stop no valid hwnd: {self.hwnd_window}")
            self.close()
            return False

        target_signature = self.hwnd_window.capture_target_signature
        if self.frame_pool is not None and self.capture_target_signature != target_signature:
            logger.info(
                f"start_or_stop WGC target changed from {self.capture_target_signature} "
                f"to {target_signature}"
            )
            self.close()

        failure_key = capture_hwnd
        if (
            self.frame_pool is None
            and self.last_start_failure_key == failure_key
            and time.time() - self.last_start_failure_time < 5
        ):
            return False

        if self.hwnd_window.exists and self.frame_pool is None:
            logger.info("start_or_stop start WGC capture (pull frames)")
            try:
                from ok.capture.windows import d3d11
                from ok.rotypes.roapi import GetActivationFactory
                from ok.rotypes.Windows.Graphics.Capture import (
                    Direct3D11CaptureFramePool,
                    IGraphicsCaptureItem,
                    IGraphicsCaptureItemInterop,
                )
                from ok.rotypes.Windows.Graphics.DirectX import DirectXPixelFormat
                from ok.rotypes.Windows.Graphics.DirectX.Direct3D11 import (
                    IDirect3DDevice,
                    IDirect3DDxgiInterfaceAccess,
                )
                from ok.util.window import WGC_NO_BORDER_MIN_BUILD, WINDOWS_BUILD_NUMBER

                self.d3d11 = d3d11
                self.IDirect3DDxgiInterfaceAccess = IDirect3DDxgiInterfaceAccess

                interop = GetActivationFactory(
                    "Windows.Graphics.Capture.GraphicsCaptureItem"
                ).astype(IGraphicsCaptureItemInterop)
                self.rtdevice = IDirect3DDevice()
                self.dxdevice = self.d3d11.ID3D11Device()
                self.immediatedc = self.d3d11.ID3D11DeviceContext()
                self.create_device()
                self.capture_hwnd = capture_hwnd
                item = interop.CreateForWindow(capture_hwnd, IGraphicsCaptureItem.GUID)
                self.item = item
                self.last_size = item.Size
                self.evtoken = None
                self.frame_pool = Direct3D11CaptureFramePool.CreateFreeThreaded(
                    self.rtdevice,
                    DirectXPixelFormat.B8G8R8A8UIntNormalized,
                    2,
                    item.Size,
                )
                self.session = self.frame_pool.CreateCaptureSession(item)
                self.session.IsCursorCaptureEnabled = capture_cursor
                if WINDOWS_BUILD_NUMBER >= WGC_NO_BORDER_MIN_BUILD:
                    self.session.IsBorderRequired = False
                self.session.StartCapture()
                self.last_start_failure_key = None
                self.capture_target_signature = target_signature
                self._ok_nk_pull_started = time.time()
                return True
            except Exception as e:
                self.last_start_failure_key = failure_key
                self.last_start_failure_time = time.time()
                self.close()
                logger.error(f"start_or_stop failed: {self.hwnd_window}", exception=e)
                return False
        return self.hwnd_window.exists


def pull_frame(self, timeout: float = 4.0):
    """The first frame the pool gets after this call (older ones are thrown
    away), converted; None on timeout or when the capture closed."""

    generation = getattr(self, "_frame_cancel_generation", 0)
    deadline = time.monotonic() + timeout
    for _ in range(WGC_DRAIN_LIMIT):
        got, _picture = process_next_frame(self, False)
        if not got:
            break
    while True:
        if (self.exit_event.is_set() or self.frame_pool is None
                or generation != getattr(self, "_frame_cancel_generation", 0)):
            return None
        got, picture = process_next_frame(self, True)
        if picture is not None:
            return picture
        if time.monotonic() >= deadline:
            return None
        if not got:
            time.sleep(WGC_PULL_INTERVAL)


def pull_do_get_frame(self):
    """ok-script's _do_get_frame for pull mode (called under get_frame_lock)."""

    from ok.device.capture_methods import bitblt
    from ok.device.capture_methods.bitblt_utils import composite_hwnds
    from ok.device.capture_methods.windows_graphics import WGC_FRAME_WAIT_TIMEOUT

    if self.exit_event.is_set():
        return None
    if not self.start_or_stop():
        return None
    frame = pull_frame(self, WGC_FRAME_WAIT_TIMEOUT)
    if frame is None:
        # No frame at all for a long time: start the capture again next call.
        last = max(
            float(getattr(self, "last_frame_time", 0.0) or 0.0),
            float(getattr(self, "_ok_nk_pull_started", 0.0) or 0.0),
        )
        if self.frame_pool is not None and time.time() - last > WGC_PULL_RESTART_SECONDS:
            logger.warning("no WGC frame for 10 sec, try to restart")
            self.close()
        return None

    frame = self.crop_image(frame)
    frame = composite_hwnds(frame, self.hwnd_window, self.contexts, bitblt.render_full)
    if frame is not None:
        height, width = frame.shape[:2]
        if width <= 0 or height <= 0:
            logger.warning(f"get_frame size <=0 {width}x{height}")
            return None
    return frame


def patch_windows_graphics_capture_class(capture_class: type) -> None:
    """无侵入式补丁 ok-script 的 WindowsGraphicsCaptureMethod。"""
    if getattr(capture_class, _WGC_PATCH_MARKER, False):
        return

    original_init = capture_class.__init__
    original_start_or_stop = capture_class.start_or_stop
    original_close = capture_class.close
    original_reset = getattr(capture_class, "reset_framepool", None)

    def stable_reset(self, size, reset_device=False):
        # The unmodified ok-script converter also requests device resets on
        # DXGI errors, from inside convert_dx_frame.
        if getattr(self, "_ok_nk_frame_open", False):
            request_reset_after_frame(self, size, reset_device)
            return
        if reset_device:
            return original_reset(self, size, True)
        return original_reset(self, size)

    def stable_init(self: Any, *args: Any, **kwargs: Any) -> None:
        self._ok_nk_resize_gate = ResizeStabilityGate()
        self._ok_nk_last_invalid_size_log = 0.0
        self._ok_nk_supported_target_signature = None
        self._ok_nk_capture_thread_id = None
        original_init(self, *args, **kwargs)

    def stable_start_or_stop(self: Any, capture_cursor: bool = False) -> Any:
        window = getattr(self, "hwnd_window", None)
        if window is not None and getattr(window, "exists", False):
            size = (getattr(window, "width", 0), getattr(window, "height", 0))
            if (size[0] <= 0 or size[1] <= 0) and getattr(window, "hwnd", 0):
                if _restore_minimized_window_if_needed(int(window.hwnd), require_foreground=False):
                    for refresher in ("update_window_size", "update_window"):
                        fn = getattr(window, refresher, None)
                        if callable(fn):
                            try:
                                fn()
                            except Exception:
                                pass
                    size = (getattr(window, "width", 0), getattr(window, "height", 0))
            target_signature = _capture_identity_signature(window)
            supported_signature = _supported_target_signature(self)
            if supported_signature is not None and supported_signature != target_signature:
                self._ok_nk_supported_target_signature = None
                supported_signature = None
            if supported_signature is not None and not _valid_capture_size(size):
                now = time.monotonic()
                last_log = float(getattr(self, "_ok_nk_last_invalid_size_log", 0.0))
                if now - last_log >= WGC_INVALID_SIZE_LOG_INTERVAL:
                    logger.info(
                        f"WGC closing because window is below supported size: {size[0]}x{size[1]}"
                    )
                    self._ok_nk_last_invalid_size_log = now
                self.close()
                return False
        start = start_or_stop_pull if getattr(self, "pull_frames", False) else original_start_or_stop
        started = start(self, capture_cursor=capture_cursor)
        if getattr(self, "frame_pool", None) is not None and getattr(self, "_ok_nk_capture_thread_id", None) is None:
            self._ok_nk_capture_thread_id = threading.get_ident()
        return started

    def stable_frame_arrived_callback(self, *args):
        # Only used by captures that still take frames from Windows' event
        # (not HdrAwareWindowsGraphicsCapture, which pulls them itself).
        _got, frame = process_next_frame(self, self.frame_requested.is_set())
        if frame is not None:
            with self.lock:
                if self.frame_pool is None or not self.frame_requested.is_set():
                    return
                self.last_frame = frame
                self.frame_requested.clear()
                self.frame_event.set()

    original_do_get_frame = getattr(capture_class, "_do_get_frame", None)

    def stable_do_get_frame(self):
        if getattr(self, "pull_frames", False):
            return pull_do_get_frame(self)
        return original_do_get_frame(self)

    def _safe_reset_capture_fields(capture: Any) -> None:
        for attr in ("frame_pool", "session", "item", "rtdevice", "dxdevice", "immediatedc", "cputex"):
            if hasattr(capture, attr):
                setattr(capture, attr, None)
        contexts = getattr(capture, "contexts", None)
        if isinstance(contexts, dict):
            contexts.clear()
        if hasattr(capture, "capture_hwnd"):
            capture.capture_hwnd = 0
        if hasattr(capture, "capture_target_signature"):
            capture.capture_target_signature = None

    def stable_close(self: Any) -> Any:
        with self.lock:
            _resize_gate(self).clear()
            self._ok_nk_pending_reset = None
            self._ok_nk_frame_open = False
            owner_tid = getattr(self, "_ok_nk_capture_thread_id", None)
            has_live = (
                getattr(self, "frame_pool", None) is not None
                or getattr(self, "session", None) is not None
            )

        def _invoke_close() -> Any:
            try:
                return original_close(self)
            except OSError as exc:
                if getattr(exc, "winerror", None) == -2147417842 or "0x8001010E" in str(exc):
                    logger.warning(f"WGC close hit RPC_E_WRONG_THREAD, releasing references safely: {exc}")
                    _safe_reset_capture_fields(self)
                    return None
                raise

        try:
            # A nested close already owns the capture or request RLock.
            # A helper thread could never acquire it while this caller joins.
            nested = any(getattr(getattr(self, key, None), "_is_owned", lambda: False)()
                         for key in ("lock", "get_frame_lock"))
            if not nested and has_live and owner_tid is not None and owner_tid != threading.get_ident():
                err_box: list[BaseException] = []
                res_box: list[Any] = []

                def _worker() -> None:
                    try:
                        ole = ctypes.windll.ole32 if sys.platform == "win32" else None
                        initialized = ole is not None and ole.CoInitializeEx(None, 0) >= 0
                        try:
                            res_box.append(_invoke_close())
                        finally:
                            if initialized:
                                ole.CoUninitialize()
                    except BaseException as exc:  # pragma: no cover - 透传非 COM 异常
                        err_box.append(exc)

                worker = threading.Thread(target=_worker, name="wgc-close-mta", daemon=True)
                worker.start()
                worker.join(timeout=2.0)
                if worker.is_alive():
                    logger.warning("WGC cross-thread close timed out; close still in progress")
                    return None
                if err_box:
                    raise err_box[0]
                return res_box[0] if res_box else None
            return _invoke_close()
        finally:
            self._ok_nk_capture_thread_id = None

    capture_class.__init__ = stable_init  # type: ignore[method-assign]
    capture_class.start_or_stop = stable_start_or_stop  # type: ignore[attr-defined]
    capture_class.frame_arrived_callback = stable_frame_arrived_callback  # type: ignore[attr-defined]
    if original_do_get_frame is not None:
        capture_class._do_get_frame = stable_do_get_frame
    if original_reset is not None:
        capture_class.reset_framepool = stable_reset
    capture_class.close = stable_close  # type: ignore[attr-defined]
    setattr(capture_class, _WGC_PATCH_MARKER, True)


def _restore_minimized_window_if_needed(hwnd: int, require_foreground: bool = False) -> bool:
    """若目标游戏窗口处于最小化状态（0x0 客户区），先还原以防 WGC 退化为黑屏 BitBlt。"""
    if sys.platform != "win32" or int(hwnd or 0) <= 0:
        return False
    try:
        user32 = getattr(getattr(ctypes, "windll", None), "user32", None)
        if user32 is None:
            return False
        if not user32.IsIconic(int(hwnd)):
            return False
        sw_cmd = 9 if require_foreground else 4  # SW_RESTORE=9, SW_SHOWNOACTIVATE=4
        user32.ShowWindow(int(hwnd), sw_cmd)
        logger.info(f"Restored minimized target window hwnd={hwnd} (cmd={sw_cmd})")
        return True
    except Exception as exc:
        logger.warning(f"Failed to restore minimized window hwnd={hwnd}: {exc}")
        return False


_OCR_ATEXIT_INSTALLED = False


def _join_default_ocr_init_threads(timeout: float = 5.0) -> int:
    """进程退出前等待懒加载 OCR 线程结束，避免主线程与 DefaultOCRInit 死锁在 import lock。"""
    deadline = time.monotonic() + max(0.0, float(timeout))
    joined = 0
    for t in list(threading.enumerate()):
        name = str(getattr(t, "name", "") or "")
        if not name.startswith("DefaultOCRInit") or t is threading.current_thread():
            continue
        remaining = max(0.05, deadline - time.monotonic())
        try:
            t.join(timeout=remaining)
            joined += 1
        except Exception:
            pass
    return joined


def install_ocr_init_atexit_join() -> bool:
    """注册进程退出钩子，安全收尾 DefaultOCRInit 后台线程。"""
    global _OCR_ATEXIT_INSTALLED
    if _OCR_ATEXIT_INSTALLED:
        return True
    atexit.register(_join_default_ocr_init_threads)
    _OCR_ATEXIT_INSTALLED = True
    return True


def enable_windows_10_wgc() -> bool:
    """启用 Windows 10/11 WGC 稳定性增强补丁（缺少 ok-script 时安全返回 False）。"""
    try:
        import ok
        from ok.device.capture_methods import update as capture_update
        from ok.device.capture_methods.hwnd_window import HwndWindow
        from ok.device.capture_methods.windows_graphics import WindowsGraphicsCaptureMethod
        from ok.util import window as ok_window
    except Exception:
        return False

    ok.windows_graphics_available = _windows_graphics_available
    ok_window.windows_graphics_available = _windows_graphics_available
    capture_update.windows_graphics_available = _windows_graphics_available

    patch_hwnd_capture_target_signature(HwndWindow)
    install_get_exe_by_hwnd_cache()
    patch_windows_graphics_capture_class(WindowsGraphicsCaptureMethod)
    capture_update._capture_can_produce_frame = _capture_can_produce_visible_frame
    return True
