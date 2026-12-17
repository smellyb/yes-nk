"""1080P 物理显示器与 16:9 客户区几何校验工具。

专门解决 1920x1080 显示器下运行 PC 自动化常见的两大问题：
1. 窗口化运行时标题栏与 Windows 任务栏挤压客户区高度（如 1920x1009），破坏 16:9 比例；
2. 125% / 150% 系统 DPI 缩放导致逻辑坐标与物理截图坐标错位。
"""

from __future__ import annotations

from dataclasses import dataclass
import sys
import threading
import time
from typing import Optional

BASE_WIDTH = 1920
BASE_HEIGHT = 1080
TARGET_RATIO = 16.0 / 9.0
MIN_CLIENT_WIDTH = 1280
MIN_CLIENT_HEIGHT = 720
RATIO_TOLERANCE = 0.015  # 允许 ±1.5% 的极小边框误差

PID_NAME_CACHE_TTL_SECONDS = 5.0
PID_NAME_CACHE_MAX = 256
_pid_name_cache: dict[tuple[int, int], tuple[float, str]] = {}
_pid_name_cache_lock = threading.Lock()


def clear_pid_name_cache() -> None:
    """清空 find_nikke_hwnd 的 pid -> 进程名 TTL 缓存（供单测与显式刷新）。"""
    with _pid_name_cache_lock:
        _pid_name_cache.clear()


def _process_name_cached(psutil_mod: object, pid: int) -> str:
    """带 TTL 与容量上限的 pid -> 小写进程名查询，避免每秒重复 psutil.Process(pid).name()。

    缓存键包含 ``id(psutil_mod.Process)``：单测替换/修改 psutil.Process 时自动隔离，不会串味。
    查询异常（进程已退出、AccessDenied 等）按空名负缓存 TTL 秒，避免每轮重复 OpenProcess 失败。
    """
    process_cls = getattr(psutil_mod, "Process", None)
    if process_cls is None:
        return ""
    key = (int(pid), id(process_cls))
    now = time.monotonic()
    with _pid_name_cache_lock:
        entry = _pid_name_cache.get(key)
        if entry is not None and (now - entry[0]) < PID_NAME_CACHE_TTL_SECONDS:
            return entry[1]
    try:
        name = str(process_cls(pid).name() or "").lower()
    except Exception:
        name = ""
    with _pid_name_cache_lock:
        if len(_pid_name_cache) >= PID_NAME_CACHE_MAX and key not in _pid_name_cache:
            expired = [
                k
                for k, v in _pid_name_cache.items()
                if (now - v[0]) >= PID_NAME_CACHE_TTL_SECONDS
            ]
            for k in expired:
                _pid_name_cache.pop(k, None)
            if len(_pid_name_cache) >= PID_NAME_CACHE_MAX:
                oldest = min(_pid_name_cache, key=lambda k: _pid_name_cache[k][0])
                _pid_name_cache.pop(oldest, None)
        _pid_name_cache[key] = (now, name)
    return name


def _is_hung_window(user32: object, hwnd: int) -> bool:
    """IsHungAppWindow 安全包装：窗口已挂起（不泵消息）时返回 True，避免跨进程等待。"""
    probe = getattr(user32, "IsHungAppWindow", None)
    if not callable(probe):
        return False
    try:
        return bool(probe(hwnd))
    except Exception:
        return False


@dataclass(frozen=True)
class WindowGeometryReport:
    client_width: int
    client_height: int
    dpi_scale_percent: int
    aspect_ratio: float
    ratio_error: float
    scale_x: float
    scale_y: float
    status: str  # "optimal_1080p" | "valid_scaled_16_9" | "non_16_9" | "too_small"
    is_valid: bool
    recommendation: str


def evaluate_client_geometry(
    client_width: int,
    client_height: int,
    dpi_scale_percent: int = 100,
) -> WindowGeometryReport:
    """评估游戏窗口客户区（Client Area）是否满足 YES-NK 16:9 识别标准。"""
    if client_width <= 0 or client_height <= 0:
        return WindowGeometryReport(
            client_width=client_width,
            client_height=client_height,
            dpi_scale_percent=dpi_scale_percent,
            aspect_ratio=0.0,
            ratio_error=1.0,
            scale_x=0.0,
            scale_y=0.0,
            status="too_small",
            is_valid=False,
            recommendation="未检测到有效客户区尺寸，请确认游戏窗口未最小化。",
        )

    aspect_ratio = client_width / client_height
    ratio_error = abs(aspect_ratio - TARGET_RATIO) / TARGET_RATIO
    scale_x = client_width / BASE_WIDTH
    scale_y = client_height / BASE_HEIGHT

    dpi_hint = (
        f" 当前系统 DPI 为 {dpi_scale_percent}%，已启用 Per-Monitor DPI v2 感知，建议同时在 nikke.exe 属性中勾选“替代高 DPI 缩放行为（应用程序）”。"
        if dpi_scale_percent > 100
        else ""
    )

    if client_width < MIN_CLIENT_WIDTH or client_height < MIN_CLIENT_HEIGHT:
        return WindowGeometryReport(
            client_width=client_width,
            client_height=client_height,
            dpi_scale_percent=dpi_scale_percent,
            aspect_ratio=round(aspect_ratio, 4),
            ratio_error=round(ratio_error, 4),
            scale_x=round(scale_x, 4),
            scale_y=round(scale_y, 4),
            status="too_small",
            is_valid=False,
            recommendation=(
                f"当前客户区 {client_width}x{client_height} 小于最低 1280x720 要求，"
                "请将游戏调整为 1600x900 窗口化或在桌面分身内设为 1920x1080 无边框全屏。"
                + dpi_hint
            ),
        )

    if ratio_error > RATIO_TOLERANCE:
        return WindowGeometryReport(
            client_width=client_width,
            client_height=client_height,
            dpi_scale_percent=dpi_scale_percent,
            aspect_ratio=round(aspect_ratio, 4),
            ratio_error=round(ratio_error, 4),
            scale_x=round(scale_x, 4),
            scale_y=round(scale_y, 4),
            status="non_16_9",
            is_valid=False,
            recommendation=(
                f"当前客户区 {client_width}x{client_height} 非标准 16:9（偏差 {ratio_error * 100:.1f}%），"
                "常见于 1080P 屏幕上窗口化被任务栏与标题栏挤压。建议切换为桌面分身内 1920x1080 无边框，"
                "或在主桌面校准为 1600x900 / 1280x720 窗口。"
                + dpi_hint
            ),
        )

    if client_width == BASE_WIDTH and client_height == BASE_HEIGHT:
        return WindowGeometryReport(
            client_width=client_width,
            client_height=client_height,
            dpi_scale_percent=dpi_scale_percent,
            aspect_ratio=round(aspect_ratio, 4),
            ratio_error=round(ratio_error, 4),
            scale_x=1.0,
            scale_y=1.0,
            status="optimal_1080p",
            is_valid=True,
            recommendation="客户区为标准 1920x1080 (16:9) 基准分辨率，COCO 模板 1:1 零缩放匹配。"
            + dpi_hint,
        )

    return WindowGeometryReport(
        client_width=client_width,
        client_height=client_height,
        dpi_scale_percent=dpi_scale_percent,
        aspect_ratio=round(aspect_ratio, 4),
        ratio_error=round(ratio_error, 4),
        scale_x=round(scale_x, 4),
        scale_y=round(scale_y, 4),
        status="valid_scaled_16_9",
        is_valid=True,
        recommendation=(
            f"客户区 {client_width}x{client_height} 满足 16:9 比例（缩放系数 {scale_x:.2f}x），"
            "适合 1080P 主桌面窗口化运行，所有 ROI 与模板将自动等比缩放。"
            + dpi_hint
        ),
    )


def enable_per_monitor_dpi_awareness() -> bool:
    """在 Windows 下主动声明 Per-Monitor DPI v2 感知，避免高分屏坐标漂移。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        user32 = ctypes.windll.user32
        result = user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        if result:
            return True
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return True
    except Exception:
        return False


def get_window_client_size(hwnd: int) -> Optional[tuple[int, int]]:
    """读取 Windows 窗口客户区物理像素尺寸（不含标题栏与外边框）。"""
    if sys.platform != "win32" or hwnd <= 0:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        if ctypes.windll.user32.GetClientRect(hwnd, ctypes.byref(rect)):
            return (rect.right - rect.left, rect.bottom - rect.top)
    except Exception:
        return None
    return None


def find_nikke_hwnd(window_title: str = "") -> int:
    """按自定义标题或 nikke.exe 进程与常见国服/国际服标题查找最大可见游戏窗口句柄。"""
    if sys.platform != "win32":
        return 0
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return 0

    user32 = ctypes.windll.user32
    custom = str(window_title or "").strip()
    if custom and custom.casefold() not in {"nikke", "胜利女神：新的希望", "auto", "自动", "自动识别"}:
        hwnd = int(user32.FindWindowW(None, custom))
        if hwnd > 0 and not _is_hung_window(user32, hwnd):
            size = get_window_client_size(hwnd)
            if size and size[0] > 10 and size[1] > 10:
                return hwnd

    try:
        import psutil
    except ImportError:
        psutil = None  # type: ignore[assignment]

    matches: list[tuple[int, int]] = []
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    @enum_proc
    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or not user32.IsWindowEnabled(hwnd):
            return True
        # 已挂起（无响应）的窗口不泵消息，跨进程 GetWindowText* 会无限阻塞，
        # 必须在任何标题/属性查询之前直接跳过（防 GUI 线程 Application Hang 1002）。
        if _is_hung_window(user32, hwnd):
            return True
        size = get_window_client_size(hwnd)
        if not size or size[0] <= 10 or size[1] <= 10:
            return True

        exe_match = False
        if psutil is not None:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value > 0:
                try:
                    exe_match = _process_name_cached(psutil, int(pid.value)) == "nikke.exe"
                except Exception:
                    exe_match = False

        if not exe_match:
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if title not in {"胜利女神：新的希望", "NIKKE"}:
                return True

        matches.append((size[0] * size[1], int(hwnd)))
        return True

    user32.EnumWindows(_cb, 0)
    if not matches:
        for fallback_title in ("胜利女神：新的希望", "NIKKE"):
            hwnd = int(user32.FindWindowW(None, fallback_title))
            if hwnd > 0 and not _is_hung_window(user32, hwnd):
                return hwnd
        return 0
    matches.sort(reverse=True)
    return matches[0][1]


def resize_client_to_16_9(hwnd: int, target_width: int = 1600, target_height: int = 900) -> bool:
    """将游戏窗口校准为精确 16:9 客户区（1920x1080 自动去边框铺满，1600x900/1280x720 居中窗口化）。"""
    if sys.platform != "win32" or hwnd <= 0:
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        gwl_style = -16
        ws_popup = 0x80000000
        ws_caption = 0x00C00000
        ws_thickframe = 0x00040000
        ws_maximize = 0x01000000
        ws_minimize = 0x20000000
        swp_nozorder = 0x0004
        swp_noactivate = 0x0010
        swp_framechanged = 0x0020
        swp_showwindow = 0x0040

        if target_width >= BASE_WIDTH and target_height >= BASE_HEIGHT:
            style = int(user32.GetWindowLongW(hwnd, gwl_style))
            borderless = (style | ws_popup) & ~(ws_caption | ws_thickframe | ws_maximize | ws_minimize)
            user32.SetWindowLongW(hwnd, gwl_style, ctypes.c_long(borderless).value)
            left, top = 0, 0
            class _MONITORINFO(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD),
                ]
            mon = user32.MonitorFromWindow(hwnd, 2)
            mi = _MONITORINFO()
            mi.cbSize = ctypes.sizeof(_MONITORINFO)
            if mon and user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                left = int(mi.rcMonitor.left)
                top = int(mi.rcMonitor.top)
            return bool(
                user32.SetWindowPos(
                    hwnd,
                    0,
                    left,
                    top,
                    target_width,
                    target_height,
                    swp_nozorder | swp_noactivate | swp_framechanged | swp_showwindow,
                )
            )

        style = int(user32.GetWindowLongW(hwnd, gwl_style))
        windowed = ((style | ws_caption) & ~(ws_popup | ws_maximize | ws_minimize))
        if windowed != style:
            user32.SetWindowLongW(hwnd, gwl_style, ctypes.c_long(windowed).value)
            user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0,
                0x0001 | 0x0002 | swp_nozorder | swp_noactivate | swp_framechanged,
            )

        win_rect = wintypes.RECT()
        cli_rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(win_rect)):
            return False
        if not user32.GetClientRect(hwnd, ctypes.byref(cli_rect)):
            return False

        border_w = (win_rect.right - win_rect.left) - (cli_rect.right - cli_rect.left)
        border_h = (win_rect.bottom - win_rect.top) - (cli_rect.bottom - cli_rect.top)
        new_w = target_width + max(0, border_w)
        new_h = target_height + max(0, border_h)

        # SWP_NOMOVE (0x0002) | SWP_NOZORDER (0x0004)
        return bool(user32.SetWindowPos(hwnd, 0, 0, 0, new_w, new_h, 0x0002 | swp_nozorder | swp_framechanged))
    except Exception:
        return False
