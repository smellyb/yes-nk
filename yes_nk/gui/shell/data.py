"""Shell 只读查询与游戏连接状态探测（对齐 YES-BD2 shell/data.py）。

不强制在模块顶层导入 ok / PySide6，支持在无 GUI / 无 ok-script 环境下注入 fake og 单测。
"""

from __future__ import annotations

from collections.abc import Iterable, MutableMapping
import sys
import time
from typing import Any

from yes_nk.tasks import run_history
from yes_nk.utils.window_1080p import find_nikke_hwnd, get_window_client_size

DAILY_TASK_NAME = "全量日常一条龙"
DEFAULT_TASK_SECONDS = 45.0

# 无历史记录时按任务给出的保守耗时估算（秒）。
_FALLBACK_TASK_SECONDS: dict[str, float] = {
    "启动登录与签到奖励": 25.0,
    "邮箱一键领取": 15.0,
    "好友友情点互赠": 12.0,
    "前哨基地收菜与一举歼灭": 30.0,
    "公告栏派遣收取与重派": 15.0,
    "付费商店免费礼包领取": 15.0,
    "道具商店每日采购": 35.0,
    "社交点招募（日常 1 抽）": 15.0,
    "妮姬咨询与好感送礼": 20.0,
    "装备升级（日常 1 次）": 15.0,
    "同步器与循环室升级": 20.0,
    "更生馆每日进度领取": 15.0,
    "拦截战挑战与快速扫荡": 60.0,
    "模拟室每日快速通关": 45.0,
    "竞技场（新人 + 特殊 + 冠军）": 45.0,
    "无限之塔（企业塔每日推进）": 45.0,
    "协同作战自动匹配": 60.0,
}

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


def waiting_for_login() -> bool:
    """一键日常是否正在排队等待自动登录（游戏打开或登录中）。"""
    for task in onetime_tasks():
        if getattr(task, "_start_after_login", False):
            return True
    return False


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


# 无设备管理器/未连接时 ``_probe_win32_window``（EnumWindows + psutil）的轻量 TTL 缓存：
# 空闲时 install/sidebar/home 三个定时器会在同一秒内重复探测，TTL 内直接复用结果。
_PROBE_CACHE_TTL = 0.8
_probe_cache: dict[str, Any] = {"key": None, "at": 0.0, "result": None}


def _clear_connection_cache() -> None:
    """清空游戏窗口探测缓存（测试或窗口状态强制刷新时使用）。"""
    _probe_cache["key"] = None
    _probe_cache["at"] = 0.0
    _probe_cache["result"] = None


def _probe_cache_key(window_title: str) -> tuple[Any, ...]:
    probe = _probe_win32_window
    return (
        str(window_title),
        id(probe),
        getattr(probe, "__func__", None),
        id(find_nikke_hwnd),
        id(get_window_client_size),
    )


def _cached_probe_win32_window(window_title: str) -> tuple[int, int, int] | None:
    now = time.monotonic()
    key = _probe_cache_key(window_title)
    if _probe_cache["key"] == key and now - _probe_cache["at"] < _PROBE_CACHE_TTL:
        return _probe_cache["result"]
    result = _probe_win32_window(window_title)
    _probe_cache["key"] = key
    _probe_cache["at"] = time.monotonic()
    _probe_cache["result"] = result
    return result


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

    probed = _cached_probe_win32_window(window_title)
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


def connection_status(
    window_title: str = "", fallback_res: str = "1920x1080"
) -> dict[str, Any]:
    """``game_connection_status`` 的兼容别名。"""
    return game_connection_status(window_title, fallback_res)


def done_today(key: str) -> bool:
    try:
        return bool(run_history.default_store().done_today(key))
    except Exception:
        return False


def done_this_week(key: str) -> bool:
    try:
        return bool(run_history.default_store().done_this_week(key))
    except Exception:
        return False


def last_run(key: str) -> dict[str, Any] | None:
    try:
        return run_history.default_store().get(key)
    except Exception:
        return None


def recent_days(key: str, count: int = 7) -> list[bool | None]:
    """最近 ``count`` 个游戏日的完成状态点阵（由远及近）。"""
    days_count = max(0, int(count))
    try:
        return list(run_history.default_store().recent_days(key, count=days_count))
    except Exception:
        return [None] * days_count


def remaining_tasks(toggles: dict[str, bool]) -> list[str]:
    return [key for key, enabled in toggles.items() if enabled and not done_today(key)]


def today_progress(toggles: dict[str, bool]) -> tuple[int, int]:
    enabled_keys = [key for key, enabled in toggles.items() if enabled]
    done_count = sum(1 for key in enabled_keys if done_today(key))
    return done_count, len(enabled_keys)


def today_summary(toggles: dict[str, bool] | None = None) -> dict[str, Any]:
    """今日完成度汇总（供首页与状态栏复用）。"""
    if toggles is None:
        cfg = getattr(daily_task(), "config", None)
        if isinstance(cfg, dict):
            toggles = {
                str(k): bool(v) for k, v in cfg.items() if isinstance(v, bool)
            }
        else:
            toggles = {}
    enabled = [key for key, on in toggles.items() if on]
    done_keys = [key for key in enabled if done_today(key)]
    remaining = [key for key in enabled if key not in done_keys]
    return {
        "done": len(done_keys),
        "total": len(enabled),
        "enabled": len(enabled),
        "done_keys": done_keys,
        "remaining": remaining,
        "progress": (len(done_keys), len(enabled)),
    }


def _log_durations(key: str) -> list[float]:
    durations: list[float] = []
    try:
        from yes_nk.tasks import run_log

        for entry in run_log.entries():
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("name") or entry.get("key") or "")
            if name != key:
                continue
            duration = entry.get("duration")
            if isinstance(duration, (int, float)) and duration > 0:
                durations.append(float(duration))
    except Exception:
        pass
    if durations:
        return durations
    try:
        from yes_nk.tasks import run_report

        for report in run_report.saved() or []:
            if not isinstance(report, dict):
                continue
            for row in report.get("rows") or []:
                if not isinstance(row, dict):
                    continue
                name = str(row.get("name") or row.get("key") or "")
                if name != key:
                    continue
                duration = row.get("duration")
                if isinstance(duration, (int, float)) and duration > 0:
                    durations.append(float(duration))
    except Exception:
        pass
    return durations


def _task_durations(key: str) -> list[float]:
    """汇总 run_history 与 run_log / run_report 中该任务的历史耗时。"""
    durations: list[float] = []
    record = last_run(key)
    if isinstance(record, dict):
        duration = record.get("duration")
        if isinstance(duration, (int, float)) and duration > 0:
            durations.append(float(duration))
    durations.extend(_log_durations(key))
    return durations


def estimate_seconds(keys: Iterable[str]) -> float:
    """按历史平均耗时估算一组任务的总耗时，无记录时使用保守默认值。"""
    total = 0.0
    for key in keys or ():
        name = str(key)
        durations = _task_durations(name)
        if durations:
            total += sum(durations) / len(durations)
        else:
            total += _FALLBACK_TASK_SECONDS.get(name, DEFAULT_TASK_SECONDS)
    return total


def week_seconds() -> float:
    """本周（游戏周）全部任务累计执行秒数。"""
    try:
        from yes_nk.tasks import run_log

        return float(run_log.week_seconds())
    except Exception:
        return 0.0


def today_entries() -> list[dict[str, Any]]:
    """今日运行流水（优先 run_report，回退 run_log）。"""
    try:
        from yes_nk.tasks import run_report

        entries = run_report.today_entries()
        if entries:
            return list(entries)
    except Exception:
        pass
    try:
        from yes_nk.tasks import run_log

        return list(run_log.entries())
    except Exception:
        return []


def grouped_today_runs() -> list[tuple[str, list[dict[str, Any]]]]:
    """今日流水按任务名聚合：``[(task_name, [entry, ...]), ...]``。"""
    try:
        from yes_nk.tasks import run_log

        entries = list(run_log.entries())
        if entries:
            return list(run_log.group_by_task(entries))
    except Exception:
        pass
    groups: dict[str, list[dict[str, Any]]] = {}
    for entry in today_entries():
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or entry.get("key") or "")
        groups.setdefault(name, []).append(entry)
    return list(groups.items())


def problem_records(limit: int = 20) -> list[dict[str, Any]]:
    """最近的问题回报记录列表。"""
    try:
        from yes_nk.tasks import problem_report

        return list(problem_report.records(max(1, int(limit))))
    except Exception:
        return []


def game_window_status() -> dict[str, Any]:
    """综合 game_process / device_manager / window_1080p 探测游戏窗口与 16:9 状态。"""
    result: dict[str, Any] = {
        "connected": False,
        "running": None,
        "hwnd": 0,
        "width": 0,
        "height": 0,
        "size": None,
        "resolution": "",
        "aspect_ok": None,
        "fixed": False,
        "supported": None,
        "message": "",
    }
    running: bool | None = None
    try:
        from yes_nk.utils import game_process

        running = game_process.game_running()
    except Exception:
        running = None
    result["running"] = running

    width = height = hwnd = 0
    try:
        dm = device_manager()
        hwnd_win = getattr(dm, "hwnd_window", None) if dm is not None else None
        if hwnd_win is not None:
            hwnd = int(getattr(hwnd_win, "hwnd", 0) or getattr(hwnd_win, "top_hwnd", 0) or 0)
            width = int(getattr(hwnd_win, "width", 0) or 0)
            height = int(getattr(hwnd_win, "height", 0) or 0)
            if (width <= 0 or height <= 0) and hwnd > 0:
                size = get_window_client_size(hwnd)
                if size:
                    width, height = int(size[0]), int(size[1])
    except Exception:
        pass

    if (width <= 0 or height <= 0) and sys.platform == "win32":
        probed = _probe_win32_window("")
        if probed is not None:
            hwnd, width, height = probed

    result["hwnd"] = hwnd
    if width > 0 and height > 0:
        result["width"] = width
        result["height"] = height
        result["size"] = (width, height)
        result["resolution"] = f"{width}×{height}"
        ratio = width / float(max(1, height))
        aspect_ok = abs(ratio - 16.0 / 9.0) <= 0.015
        result["aspect_ok"] = aspect_ok
        try:
            from yes_nk.utils import game_size

            result["supported"] = bool(game_size.supported(width, height))
            result["fixed"] = bool(result["supported"] and aspect_ok)
        except Exception:
            result["supported"] = None
            result["fixed"] = False
        result["connected"] = True
        result["message"] = (
            f"当前 {width}×{height}（16:9 正常）"
            if aspect_ok
            else f"当前 {width}×{height}（非 16:9 告警）"
        )
    elif running is False or running is None:
        result["message"] = "未运行 · 未检测到 NIKKE 窗口"

    if running is True and not result["connected"]:
        result["connected"] = True
    return result


def current_account_info() -> dict[str, Any]:
    """当前多账号状态摘要（无 accounts 数据时回退为默认账号 1）。"""
    info: dict[str, Any] = {
        "id": "1",
        "name": "账号 1",
        "raw_name": "",
        "number": 1,
        "count": 1,
        "has_several": False,
        "avatar": "",
        "unreadable": "",
        "available": False,
    }
    try:
        from yes_nk.utils import accounts

        info["available"] = True
        info["unreadable"] = str(accounts.unreadable() or "")
        current_id = str(accounts.current_id() or "1")
        rows = list(accounts.accounts())
        if rows:
            info["count"] = len(rows)
        info["has_several"] = len(rows) > 1
        info["id"] = current_id
        current = next(
            (row for row in rows if str(getattr(row, "id", "")) == current_id),
            None,
        )
        if current is not None:
            raw_name = str(getattr(current, "name", "") or "")
            try:
                number = int(getattr(current, "number", 0) or 0)
            except (TypeError, ValueError):
                number = 0
            if number <= 0:
                number = int(current_id) if current_id.isdigit() else 1
            info["raw_name"] = raw_name
            info["number"] = number
            info["name"] = raw_name or f"账号 {number}"
            info["avatar"] = str(getattr(current, "avatar", "") or "")
    except Exception:
        pass
    return info


# 供需要毫秒时间戳的调用方复用（避免额外导入 time）。
def now_ts() -> float:
    return time.time()
