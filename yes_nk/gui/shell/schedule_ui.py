"""定时启动计划：数据读写、下一次触发计算、定时弹窗与运行时检查器。

- 优先感知 Wave 3A 的 ``yes_nk.utils.scheduled_start``（若已安装则复用其持久化对象）；
- 未安装时回退到本地 ``configs/scheduled_start.json``，保证页面与弹窗独立可用；
- :class:`ScheduleDialog` 管理总开关、唤醒电脑、桌面分身运行、做完关闭游戏/关机与最多 5 个时段；
- :func:`start_watch` 在应用打开时每 15 秒检查一次到期时段并触发今日剩余日常。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import time
from typing import Any

from yes_nk.compat.safe_json import write_text_atomic
from yes_nk.config import PROJECT_ROOT

DEFAULT_SETTINGS_FILE = PROJECT_ROOT / "configs" / "scheduled_start.json"
SETTINGS_FILE = DEFAULT_SETTINGS_FILE
_file_override: Path | None = None

MINUTE_STEP = 15
MAX_SLOTS = 5
RESET_HOUR = 4  # NIKKE 每日重置 04:00（UTC+8），延后 5 分钟避开重置弹窗
RESET_MINUTE = 5
WATCH_MS = 15_000
WEEKDAYS = "一二三四五六日"
KIND_TIME = "time"
KIND_RESET = "reset"

# 最近一次保存/加载时的非致命提示（Windows 任务计划被拒等），"" 表示正常。
problem = ""

_fired: dict[str, float] = {}
_watch_timer: Any = None

# settings() 的轻量缓存：首页每秒多次读取同一份 scheduled-start.json，按 (path, mtime_ns, size)
# 命中时直接返回克隆，避免重复 json.loads；store()/_write_json()/set_settings_file() 会使其失效。
_settings_cache: dict[str, Any] = {"key": None, "value": None}


def _invalidate_settings_cache() -> None:
    _settings_cache["key"] = None
    _settings_cache["value"] = None


@dataclass
class Slot:
    """单个定时时段。``kind == "reset"`` 表示「每日重置后（04:05）」。"""

    hour: int = 21
    minute: int = 0
    days: list[int] = field(default_factory=lambda: list(range(7)))  # 0 = 周一
    on: bool = True
    account: str = ""
    tasks: list[str] | None = None
    kind: str = KIND_TIME
    settings: dict[str, dict[str, Any]] = field(default_factory=dict)

    def effective_time(self) -> tuple[int, int]:
        if self.kind == KIND_RESET:
            return RESET_HOUR, RESET_MINUTE
        try:
            return int(self.hour) % 24, int(self.minute) % 60
        except (TypeError, ValueError):
            return 21, 0

    def time_text(self) -> str:
        hour, minute = self.effective_time()
        return f"{hour:02d}:{minute:02d}"

    def week_minutes(self) -> list[int]:
        hour, minute = self.effective_time()
        return [day * 1440 + hour * 60 + minute for day in self.days]

    def clone(self) -> "Slot":
        return Slot(
            hour=self.hour,
            minute=self.minute,
            days=list(self.days),
            on=self.on,
            account=self.account,
            tasks=list(self.tasks) if self.tasks is not None else None,
            kind=self.kind,
            settings={k: dict(v) for k, v in self.settings.items()},
        )

    def to_dict(self) -> dict[str, Any]:
        hour, minute = self.effective_time()
        value: dict[str, Any] = {
            "kind": self.kind if self.kind in (KIND_TIME, KIND_RESET) else KIND_TIME,
            "time": f"{hour:02d}:{minute:02d}",
            "hour": hour,
            "minute": minute,
            "days": sorted({int(d) for d in self.days if 0 <= int(d) <= 6}),
            "on": bool(self.on),
        }
        if self.account:
            value["account"] = str(self.account)
        if self.tasks is not None:
            value["tasks"] = [str(task) for task in self.tasks]
        if self.settings:
            value["settings"] = {
                str(key): dict(own)
                for key, own in self.settings.items()
                if isinstance(own, dict) and own
            }
        return value

    @classmethod
    def from_dict(cls, value: Any) -> "Slot | None":
        if isinstance(value, Slot):
            return value.clone()
        if not isinstance(value, dict):
            return None
        kind = KIND_RESET if str(value.get("kind") or "").lower() == KIND_RESET else KIND_TIME
        hour: int | None = None
        minute: int | None = None
        if isinstance(value.get("hour"), (int, float)) and isinstance(value.get("minute"), (int, float)):
            hour, minute = int(value["hour"]), int(value["minute"])
        else:
            raw_time = str(value.get("time") or "")
            parts = raw_time.split(":")
            if len(parts) == 2:
                try:
                    hour, minute = int(parts[0]), int(parts[1])
                except ValueError:
                    hour = minute = None
        if kind == KIND_RESET:
            hour, minute = RESET_HOUR, RESET_MINUTE
        if hour is None or minute is None or not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
        raw_days = value.get("days")
        days: list[int] = []
        if isinstance(raw_days, (list, tuple)):
            for day in raw_days:
                try:
                    number = int(day)
                except (TypeError, ValueError):
                    continue
                if 0 <= number <= 6:
                    days.append(number)
        days = sorted(set(days))
        if kind == KIND_RESET and not days:
            days = list(range(7))
        raw_tasks = value.get("tasks")
        tasks: list[str] | None = None
        if isinstance(raw_tasks, list):
            tasks = [str(task) for task in raw_tasks if task is not None]
        raw_settings = value.get("settings")
        item_settings: dict[str, dict[str, Any]] = {}
        if isinstance(raw_settings, dict):
            for key, own in raw_settings.items():
                if isinstance(own, dict) and own:
                    item_settings[str(key)] = dict(own)
        return cls(
            hour=int(hour),
            minute=int(minute),
            days=days,
            on=bool(value.get("on", True)),
            account=str(value.get("account") or ""),
            tasks=tasks,
            kind=kind,
            settings=item_settings,
        )


@dataclass
class Settings:
    enabled: bool = False
    wake: bool = False
    in_clone: bool = False
    close_game: bool = False
    shutdown: bool = False
    slots: list[Slot] = field(default_factory=list)

    paused: list[str] = field(default_factory=list)

    def active_slots(self) -> list[Slot]:
        return [slot for slot in self.slots if slot.on]

    def clone(self) -> "Settings":
        return Settings(
            enabled=self.enabled,
            wake=self.wake,
            in_clone=self.in_clone,
            close_game=self.close_game,
            shutdown=self.shutdown,
            slots=[slot.clone() for slot in self.slots],
            paused=list(self.paused),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "wake": bool(self.wake),
            "in_clone": bool(self.in_clone),
            "close_game": bool(self.close_game),
            "shutdown": bool(self.shutdown),
            "slots": [slot.to_dict() for slot in self.slots[:MAX_SLOTS]],
            **({"paused": list(self.paused)} if self.paused else {}),
        }

    @classmethod
    def from_dict(cls, value: Any) -> "Settings":
        if not isinstance(value, dict):
            return cls()
        raw_slots = value.get("slots")
        slots: list[Slot] = []
        if isinstance(raw_slots, list):
            for item in raw_slots:
                slot = Slot.from_dict(item)
                if slot is not None:
                    slots.append(slot)
        return cls(
            enabled=bool(value.get("enabled", False)),
            wake=bool(value.get("wake", False)),
            in_clone=bool(value.get("in_clone", False)),
            close_game=bool(value.get("close_game", False)),
            shutdown=bool(value.get("shutdown", False)),
            slots=slots[:MAX_SLOTS],
            paused=[str(item) for item in (value.get("paused") or []) if item],
        )


# ---------------------------------------------------------------- persistence


def set_settings_file(path: Path | str | None) -> None:
    """测试隔离用：切换存储路径（同时作用于本地 JSON 与 scheduled_start 后端），None 恢复默认。"""
    global SETTINGS_FILE, _file_override
    if path is None:
        _file_override = None
        SETTINGS_FILE = DEFAULT_SETTINGS_FILE
    else:
        _file_override = Path(path)
        SETTINGS_FILE = _file_override
    _invalidate_settings_cache()


def _backend() -> Any:
    try:
        from yes_nk.utils import scheduled_start as module

        return module
    except Exception:
        return None


def _resolve_path(module: Any = None) -> Path:
    if _file_override is not None:
        return _file_override
    if Path(SETTINGS_FILE) != Path(DEFAULT_SETTINGS_FILE):
        return Path(SETTINGS_FILE)
    if module is not None:
        candidate = getattr(module, "SETTINGS_FILE", None)
        if isinstance(candidate, Path):
            return candidate
        if isinstance(candidate, str):
            return Path(candidate)
    return Path(DEFAULT_SETTINGS_FILE)


def _coerce_settings(obj: Any) -> Settings | None:
    if obj is None:
        return None
    if isinstance(obj, Settings):
        return obj
    if isinstance(obj, dict):
        return Settings.from_dict(obj)
    to_json = getattr(obj, "to_json", None)
    if callable(to_json):
        try:
            return Settings.from_dict(to_json())
        except Exception:
            pass
    enabled = bool(getattr(obj, "enabled", False))
    raw_slots = getattr(obj, "slots", None) or []
    slots: list[Slot] = []
    for raw in raw_slots:
        slot_dict: Any = raw
        raw_to_json = getattr(raw, "to_json", None)
        if callable(raw_to_json):
            try:
                slot_dict = raw_to_json()
            except Exception:
                slot_dict = None
        if isinstance(slot_dict, dict):
            converted = Slot.from_dict(slot_dict)
            if converted is not None:
                slots.append(converted)
        elif raw is not None and hasattr(raw, "hour"):
            kind = str(getattr(raw, "kind", KIND_TIME) or KIND_TIME)
            raw_days = list(getattr(raw, "days", []) or [])
            if kind == KIND_RESET and not raw_days:
                raw_days = list(range(7))
            converted = Slot(
                hour=int(getattr(raw, "hour", 21) or 0),
                minute=int(getattr(raw, "minute", 0) or 0),
                days=raw_days,
                on=bool(getattr(raw, "on", True)),
                account=str(getattr(raw, "account", "") or ""),
                tasks=list(getattr(raw, "tasks", None)) if getattr(raw, "tasks", None) is not None else None,
                kind=kind,
                settings=dict(getattr(raw, "settings", {}) or {}),
            )
            slots.append(converted)
    return Settings(
        enabled=enabled,
        wake=bool(getattr(obj, "wake", False)),
        in_clone=bool(getattr(obj, "in_clone", False)),
        close_game=bool(getattr(obj, "close_game", False)),
        shutdown=bool(getattr(obj, "shutdown", False)),
        slots=slots[:MAX_SLOTS],
        paused=[str(item) for item in (getattr(obj, "paused", None) or []) if item],
    )


def _read_json(path: Path) -> Settings:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()
    return Settings.from_dict(raw)


def _write_json(new: Settings, path: Path | None = None) -> None:
    target = Path(path) if path is not None else _resolve_path(_backend())
    target.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(target, json.dumps(new.to_dict(), ensure_ascii=False, indent=2))
    _invalidate_settings_cache()


def _backend_load(module: Any) -> Settings | None:
    if module is None:
        return None
    loader = getattr(module, "load", None)
    if not callable(loader):
        return None
    try:
        return _coerce_settings(loader(_resolve_path(module)))
    except TypeError:
        try:
            return _coerce_settings(loader())
        except Exception:
            return None
    except Exception:
        return None


def _to_backend(module: Any, new: Settings) -> Any:
    settings_cls = getattr(module, "Settings", None)
    slot_cls = getattr(module, "Slot", None)
    if settings_cls is None or slot_cls is None:
        return None
    module_slots = []
    for slot in new.slots[:MAX_SLOTS]:
        hour, minute = slot.effective_time()
        kind = KIND_RESET if slot.kind == KIND_RESET else KIND_TIME
        module_slots.append(
            slot_cls(
                kind=kind,
                hour=hour,
                minute=minute,
                days=list(slot.days) if kind != KIND_RESET else list(range(7)),
                on=bool(slot.on),
                account=slot.account,
                tasks=list(slot.tasks) if slot.tasks is not None else None,
                settings={k: dict(v) for k, v in slot.settings.items()},
            )
        )
    try:
        return settings_cls(
            enabled=bool(new.enabled),
            wake=bool(new.wake),
            slots=module_slots,
            close_game=bool(new.close_game),
            shutdown=bool(new.shutdown),
            paused=list(new.paused),
            in_clone=bool(new.in_clone),
        )
    except TypeError:
        return settings_cls(
            enabled=bool(new.enabled),
            wake=bool(new.wake),
            slots=module_slots,
            close_game=bool(new.close_game),
            shutdown=bool(new.shutdown),
            in_clone=bool(new.in_clone),
        )


def settings() -> Settings:
    """读取当前定时计划（优先单测/配置路径；优先 scheduled_start 后端，缺失时读取本地 JSON）。

    同一文件（path + mtime_ns + size 与加载器均未变）直接复用上次解析结果，调用方拿到副本。
    """
    module = _backend()
    path = _resolve_path(module)
    try:
        stat = path.stat()
        file_sig: tuple[Any, ...] = (int(stat.st_mtime_ns), int(stat.st_size))
    except OSError:
        file_sig = (None, None)
    loader = getattr(module, "load", None) if module is not None else None
    cache_key = (
        str(path),
        file_sig,
        id(module),
        id(loader),
        id(_file_override),
        id(_backend_load),
        id(_read_json),
    )
    cached = _settings_cache.get("value")
    if _settings_cache.get("key") == cache_key and cached is not None:
        return cached.clone()
    loaded = _backend_load(module)
    if loaded is not None:
        result = loaded
    else:
        result = _read_json(path)
    _settings_cache["key"] = cache_key
    _settings_cache["value"] = result
    return result.clone()


def _skip_windows_task() -> bool:
    """测试隔离路径或无界面测试平台下不触碰真实 Windows 任务计划程序。"""
    return _file_override is not None or os.environ.get("QT_QPA_PLATFORM") == "offscreen"


def store(new: Settings) -> str:
    """保存定时计划（优先 scheduled_start.save，缺失时落盘本地 JSON）；返回错误原因。"""
    global problem
    new = new.clone()
    module = _backend()
    path = _resolve_path(module)
    saved = False
    if module is not None and callable(getattr(module, "save", None)):
        try:
            payload = _to_backend(module, new)
            if payload is not None:
                apply_fn = getattr(module, "apply", None)
                if callable(apply_fn) and not _skip_windows_task():
                    try:
                        apply_fn(payload)
                    except Exception as exc:
                        problem = f"Windows 没有接受这个设定：{exc}"
                        return problem
                module.save(payload, path)
                saved = True
        except Exception:
            saved = False
    if not saved:
        try:
            _write_json(new, path)
        except OSError as exc:
            problem = f"定时设定未能保存：{exc}"
            return problem
    _invalidate_settings_cache()
    problem = ""
    return ""


def set_enabled(on: bool) -> str:
    current = settings().clone()
    current.enabled = bool(on)
    return store(current)


# ---------------------------------------------------------------- schedule math


def local_now() -> datetime:
    return datetime.now().replace(microsecond=0)


def next_run(settings_obj: Settings, now: datetime | None = None) -> datetime | None:
    """计算下一次触发时间；总开关关闭或没有启用时段时返回 None。"""
    if not settings_obj.enabled:
        return None
    now = (now or local_now()).replace(second=0, microsecond=0)
    best: datetime | None = None
    for slot in settings_obj.slots:
        if not slot.on:
            continue
        hour, minute = slot.effective_time()
        for day in sorted({int(d) for d in slot.days if 0 <= int(d) <= 6}):
            delta = (day - now.weekday()) % 7
            candidate = (now + timedelta(days=delta)).replace(hour=hour, minute=minute)
            if candidate <= now:
                candidate += timedelta(days=7)
            if best is None or candidate < best:
                best = candidate
    return best


def slots_at(settings_obj: Settings, moment: datetime) -> list[Slot]:
    result: list[Slot] = []
    for slot in settings_obj.slots:
        if not slot.on or moment.weekday() not in slot.days:
            continue
        if slot.effective_time() == (moment.hour, moment.minute):
            result.append(slot)
    return result


def account_name(account_id: str) -> str:
    if not account_id:
        return ""
    try:
        from yes_nk.gui.shell.accounts_ui import display_name
        from yes_nk.utils import accounts

        known = {account.id: account for account in accounts.accounts()}
        return display_name(known[account_id]) if account_id in known else ""
    except Exception:
        return ""


def account_label(account_id: str) -> str:
    return account_name(account_id) or "当前账号"


def next_text(now: datetime | None = None, current: Settings | None = None) -> tuple[str, str]:
    """返回 (下一次时间 "HH:MM", 说明 "下次 · 今天 · 账号")；无计划时返回 ("", "")。"""
    plan = current if current is not None else settings()
    now = now or local_now()
    moment = next_run(plan, now)
    if moment is None:
        return "", ""
    days = (moment.date() - now.date()).days
    if days == 0:
        word = "下次 · 今天"
    elif days == 1:
        word = "下次 · 明天"
    else:
        word = f"下次 · 周{WEEKDAYS[moment.weekday()]}"
    names = [account_name(slot.account) for slot in slots_at(plan, moment)]
    who = "、".join(dict.fromkeys(name for name in names if name))
    if who:
        word = f"{word} · {who}"
    return moment.strftime("%H:%M"), word


def active_summary(now: datetime | None = None) -> str:
    current = settings()
    clock, day = next_text(now, current)
    if not current.enabled:
        return "未开启（点这里设定几点自动跑）"
    if not clock:
        return "没有开启的时段，点这里设定"
    count = len(current.active_slots())
    return f"{day} {clock} · {count} 个时段"


# ---------------------------------------------------------------- watcher


def _log(shell: Any, message: str) -> None:
    if shell is None:
        return
    for name in ("append_log", "log", "say"):
        fn = getattr(shell, name, None)
        if callable(fn):
            try:
                fn(message)
            except Exception:
                pass
            return


def _trigger_slot(slot: Slot, plan: Settings, shell: Any = None) -> tuple[bool, str]:
    try:
        from yes_nk.gui.shell import actions, clone_flow, data
    except Exception as exc:
        return False, str(exc)

    try:
        if slot.account:
            from yes_nk.utils import accounts

            if accounts.current_id() != slot.account:
                accounts.switch(slot.account)
    except Exception:
        pass

    module = _backend()
    mark_pending = getattr(module, "mark_run_pending", None) if module is not None else None
    if callable(mark_pending):
        try:
            mark_pending(True, tasks=slot.tasks, settings=slot.settings)
        except Exception:
            pass

    if plan.in_clone and clone_flow.available():
        move_uri = None
        controller = getattr(shell, "controller", None)
        state = getattr(controller, "state", None)
        move_uri = getattr(state, "game_exe_path", None) or None
        ok, msg = clone_flow.open_clone_for_task(
            data.DAILY_TASK_NAME,
            run_mode="incomplete",
            move_uri=move_uri,
        )
    else:
        ok, msg = actions.start(data.daily_task(), run_mode="incomplete")
    _log(shell, f"[定时启动] {slot.time_text()} {msg}")
    return ok, msg


def check_due(shell: Any = None, now: datetime | None = None) -> list[str]:
    """检查当前分钟是否有到期时段并触发一次；返回本次触发的去重键列表。"""
    plan = settings()
    if not plan.enabled:
        return []
    now = now or local_now()
    now_ts = time.time()
    for stale in [key for key, at in _fired.items() if now_ts - at > 86_400]:
        _fired.pop(stale, None)
    triggered: list[str] = []
    now_naive = now.replace(tzinfo=None) if now.tzinfo is not None else now
    for slot in plan.slots:
        if not slot.on:
            continue
        hour, minute = slot.effective_time()
        due_moment = None
        # 当前分钟或 5 分钟内的迟到补跑（电脑刚从睡眠唤醒 / 工具刚打开）
        for day_offset in (0, -1):
            day_date = (now_naive + timedelta(days=day_offset)).date()
            fire_day = datetime(day_date.year, day_date.month, day_date.day, hour, minute)
            if slot.kind != KIND_RESET and fire_day.weekday() not in slot.days:
                continue
            delta = (now_naive - fire_day).total_seconds()
            if 0 <= delta <= 300:
                due_moment = fire_day
                break
        if due_moment is None:
            continue
        key = f"{due_moment.date().isoformat()}:{hour:02d}:{minute:02d}:{slot.account}"
        if key in _fired:
            continue
        _fired[key] = now_ts
        _trigger_slot(slot, plan, shell)
        triggered.append(key)
    return triggered


def reset_fired() -> None:
    """测试隔离用：清空已触发去重表。"""
    _fired.clear()


def start_watch(shell: Any, interval_ms: int = WATCH_MS) -> Any:
    """启动 15 秒定时检查器（随 shell 窗口生命周期存活）；无法导入 Qt 时返回 None。"""
    global _watch_timer
    stop_watch()
    try:
        from PySide6.QtCore import QObject, QTimer
    except ImportError:
        return None
    from yes_nk.gui.shell.safe import guarded

    owner = getattr(shell, "window", None) or getattr(shell, "root_widget", None)
    if not isinstance(owner, QObject):
        owner = shell if isinstance(shell, QObject) else None
    timer = QTimer(owner)
    timer.setInterval(max(1000, int(interval_ms)))
    timer.timeout.connect(
        guarded("schedule watch", lambda: check_due(shell), on_gone=timer.stop)
    )
    timer.start()
    _watch_timer = timer
    return timer


def stop_watch() -> None:
    global _watch_timer
    if _watch_timer is not None:
        try:
            _watch_timer.stop()
        except Exception:
            pass
        _watch_timer = None


class ScheduleDialog:
    """延迟加载 :mod:`yes_nk.gui.shell.schedule_week`，避免循环导入。"""

    def __new__(cls, parent: Any = None, **kwargs: Any):
        from yes_nk.gui.shell.schedule_week import ScheduleDialog as _Dialog

        return _Dialog(parent, **kwargs)


__all__ = [
    "KIND_RESET",
    "KIND_TIME",
    "MAX_SLOTS",
    "MINUTE_STEP",
    "RESET_HOUR",
    "RESET_MINUTE",
    "SETTINGS_FILE",
    "ScheduleDialog",
    "Settings",
    "Slot",
    "WATCH_MS",
    "WEEKDAYS",
    "account_label",
    "account_name",
    "active_summary",
    "check_due",
    "local_now",
    "next_run",
    "next_text",
    "problem",
    "reset_fired",
    "set_enabled",
    "set_settings_file",
    "settings",
    "slots_at",
    "start_watch",
    "stop_watch",
    "store",
]
