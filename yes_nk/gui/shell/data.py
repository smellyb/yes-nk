"""Shell 只读查询与游戏连接状态探测（对齐 YES-BD2 shell/data.py）。

不强制在模块顶层导入 ok / PySide6，支持在无 GUI / 无 ok-script 环境下注入 fake og 单测。
"""

from __future__ import annotations

from collections.abc import MutableMapping
import sys
from typing import Any

from yes_nk.tasks import run_history
from yes_nk.utils.window_1080p import find_nikke_hwnd, get_window_client_size

DAILY_TASK_NAME = "全量日常一条龙"

_og_override: Any = None


def set_og_override(fake_og: Any = None) -> None:
    """注入或清除测试用 fake ok.og 实例。"""
    global _og_override
    _og_override = fake_og


def og() -> Any:
    if _og_override is not None:
        return _og_override
    try:
        from ok import og as _og

        return _og
    except Exception:
        return None


def executor() -> Any:
    return getattr(og(), "executor", None)


def device_manager() -> Any:
    return getattr(og(), "device_manager", None)


def onetime_tasks() -> list[Any]:
    return list(getattr(executor(), "onetime_tasks", None) or [])


def trigger_tasks() -> list[Any]:
    return list(getattr(executor(), "trigger_tasks", None) or [])


def task_by_name(name: str) -> Any:
    for task in onetime_tasks() + trigger_tasks():
        if str(getattr(task, "name", "")) == name:
            return task
    return None


def daily_task() -> Any:
    task = task_by_name(DAILY_TASK_NAME)
    if task is not None:
        return task
    for candidate in onetime_tasks():
        if type(candidate).__name__ == "DailyTask":
            return candidate
    return None


def current_task() -> Any:
    return getattr(executor(), "current_task", None)


def busy() -> bool:
    """是否存在正在执行的用户一次性任务（忽略后台触发器自身巡检）。"""
    task = current_task()
    if task is None:
        return False
    return not any(task is trig for trig in trigger_tasks())


def sync_toggles_to_daily_task(toggles: dict[str, bool]) -> bool:
    """将界面勾选状态实时同步到内存中的 DailyTask.config。"""
    task = daily_task()
    cfg = getattr(task, "config", None)
    if task is None or not isinstance(cfg, MutableMapping):
        return False
    for key, val in toggles.items():
        cfg[key] = bool(val)
    return True


def _probe_win32_window(window_title: str) -> tuple[int, int, int] | None:
    if sys.platform != "win32":
        return None
    hwnd = find_nikke_hwnd(window_title)
    if hwnd <= 0:
        return None
    size = get_window_client_size(hwnd)
    if size and size[0] > 0 and size[1] > 0:
        return hwnd, size[0], size[1]
    return None


def game_connection_status(
    window_title: str = "", fallback_res: str = "1920x1080"
) -> dict[str, Any]:
    """探测游戏连接状态与客户区分辨率，用于驱动侧边栏底部 StatusFooter。"""
    dm = device_manager()
    if dm is not None:
        capture = getattr(dm, "capture_method", None)
        hwnd_win = getattr(dm, "hwnd_window", None)
        hwnd = int(getattr(hwnd_win, "hwnd", 0) or 0)
        connected_attr = getattr(capture, "connected", None) if capture is not None else None
        is_connected = False
        if capture is not None:
            if callable(connected_attr):
                try:
                    is_connected = bool(connected_attr())
                except Exception:
                    is_connected = False
            elif connected_attr is not None:
                is_connected = bool(connected_attr)
            elif hwnd > 0:
                is_connected = True

        w = int(getattr(hwnd_win, "width", 0) or getattr(capture, "width", 0) or 0)
        h = int(getattr(hwnd_win, "height", 0) or getattr(capture, "height", 0) or 0)
        if (w <= 0 or h <= 0) and hwnd > 0:
            size = get_window_client_size(hwnd)
            if size:
                w, h = size
        if is_connected or (hwnd > 0 and w > 0 and h > 0):
            res = f"{w}×{h}" if (w > 0 and h > 0) else fallback_res
            return {
                "connected": True,
                "headline": "已连接游戏",
                "line1": f"窗口：{window_title or 'nikke.exe'}",
                "line2": f"客户区 {res}",
                "resolution": res,
            }

    probed = _probe_win32_window(window_title)
    if probed is not None:
        _hwnd, w, h = probed
        res = f"{w}×{h}"
        return {
            "connected": True,
            "headline": "已检测到游戏窗口",
            "line1": "准备就绪，点击即可开始",
            "line2": f"客户区 {res}",
            "resolution": res,
        }

    return {
        "connected": False,
        "headline": "未连接游戏",
        "line1": "开始时会自动连接 nikke.exe",
        "line2": f"目标 {fallback_res}",
        "resolution": fallback_res,
    }


def done_today(key: str) -> bool:
    return run_history.default_store().done_today(key)


def remaining_tasks(toggles: dict[str, bool]) -> list[str]:
    return [key for key, enabled in toggles.items() if enabled and not done_today(key)]


def today_progress(toggles: dict[str, bool]) -> tuple[int, int]:
    enabled_keys = [key for key, enabled in toggles.items() if enabled]
    done_count = sum(1 for key in enabled_keys if done_today(key))
    return done_count, len(enabled_keys)
