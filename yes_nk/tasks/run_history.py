"""按游戏日（04:00 UTC+8 / 05:00 UTC+9）落盘的任务执行历史账本（对齐 YES-BD2 run_history）。

用于记录每日/每周各流水线与子任务的最近完成时间，支撑：
1. 首页环形进度条与瓷砖当日完成态展示；
2. DailyTask 的 ``incomplete``（「只跑今日剩余」）断点续跑模式；
3. 主桌面与桌面分身子会话进程间通过文件 mtime 自动同步完成记录；
4. 单任务结束信号自动记账并驱动调度器（``scheduler``）退避。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any

from yes_nk.compat.safe_json import read_text_retrying, write_text_atomic
from yes_nk.config import PROJECT_ROOT
from yes_nk.utils import accounts, test_run
from yes_nk.utils.game_day import (
    BEIJING_TZ,
    DAILY_REFRESH_HOUR,
    GAME_TZ,
    day_start_ts,
    game_day_key,
    month_start_ts,
    week_start_ts,
)

logger = logging.getLogger(__name__)

STORE_VERSION = 1
KEEP_DAYS = 14
DEFAULT_FILE = ("configs", "task_run_history.json")
DEFAULT_HISTORY_PATH = PROJECT_ROOT / "configs" / "task_run_history.json"

NOT_STARTED_KEY = "没有开始"
_FAILURE_MARKERS = ("中止", "失败")
_NO_FAILURE_VALUES = frozenset({"", "-", "0", "无", "[]", "none", "false"})

_lock = threading.RLock()
_custom_default_path: Path | None = None
_default_store: RunHistoryStore | None = None
_default_store_own = True


def _task_info_snapshot(task: Any) -> dict[str, Any]:
    try:
        from yes_nk.tasks import BaseNikkeTask as _base_mod

        snap = getattr(_base_mod, "task_info_snapshot", None)
        if callable(snap):
            return dict(snap(task))
    except Exception:
        pass
    snap_method = getattr(task, "info_snapshot", None)
    if callable(snap_method):
        try:
            return dict(snap_method())
        except Exception:
            pass
    info = getattr(task, "info", None)
    return dict(info) if isinstance(info, dict) else {}


def _is_successful_run(info: dict[str, Any]) -> bool:
    if info.get("Error"):
        return False
    status = str(info.get("状态", ""))
    if any(marker in status for marker in _FAILURE_MARKERS):
        return False
    failure = str(info.get("失败", "")).strip()
    if failure and failure.casefold() not in _NO_FAILURE_VALUES:
        return False
    return "失败" not in str(info.get("结果", ""))


def is_successful_run(info: dict[str, Any]) -> bool:
    """公共成功判定，供 scheduler 等模块复用。"""
    return _is_successful_run(info)


def contains_joined_name(joined: Any, name: str) -> bool:
    """以 '、' 为边界的子串成员检查（兼容名称本身含 '、' 的任务）。"""
    if not isinstance(joined, str) or not name:
        return False
    start = joined.find(name)
    while start >= 0:
        end = start + len(name)
        before_ok = start == 0 or joined[start - 1] == "、"
        after_ok = end == len(joined) or joined[end] == "、"
        if before_ok and after_ok:
            return True
        start = joined.find(name, start + 1)
    return False


def _merge_days(previous: dict[str, Any] | None, finished: float, ok: bool) -> dict[str, bool]:
    days: dict[str, bool] = {}
    if isinstance(previous, dict) and isinstance(previous.get("days"), dict):
        days = {str(k): bool(v) for k, v in previous["days"].items()}
    key = game_day_key(finished)
    days[key] = bool(days.get(key)) or bool(ok)
    for old_key in sorted(days)[:-KEEP_DAYS]:
        days.pop(old_key, None)
    return days


class RunHistoryStore:
    """基于 JSON 原子落盘的任务执行历史存储，读取前按 mtime 自动刷新。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else DEFAULT_HISTORY_PATH
        self._records: dict[str, dict[str, Any]] = {}
        self._stamp: tuple[int, int] | None = None
        self._lock = threading.RLock()
        self._load()

    def _file_stamp(self) -> tuple[int, int] | None:
        try:
            st = self.path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _refresh(self) -> None:
        if self._file_stamp() != self._stamp:
            self._load()

    def _load(self) -> None:
        self._stamp = self._file_stamp()
        if not self.path.exists():
            self._records = {}
            return
        try:
            data = json.loads(read_text_retrying(self.path))
        except (OSError, ValueError):
            self._records = {}
            return
        if not isinstance(data, dict) or data.get("version") != STORE_VERSION:
            self._records = {}
            return
        raw_tasks = data.get("tasks")
        if not isinstance(raw_tasks, dict):
            self._records = {}
            return
        self._records = {
            str(name): dict(rec)
            for name, rec in raw_tasks.items()
            if isinstance(rec, dict) and isinstance(rec.get("finished"), (int, float))
        }

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(
                self.path,
                json.dumps(
                    {"version": STORE_VERSION, "tasks": self._records},
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            self._stamp = self._file_stamp()
        except Exception as exc:
            logger.error(f"save run history failed: {exc}")

    def record(
        self,
        name: str,
        ok: bool,
        finished: float | None = None,
        note: str = "",
        duration: float | None = None,
    ) -> dict[str, Any]:
        """写入一条任务完成/失败记录并原子持久化。"""
        with self._lock:
            self._refresh()
            ts = time.time() if finished is None else float(finished)
            prev = self._records.get(name)
            entry: dict[str, Any] = {
                "finished": ts,
                "duration": None if duration is None else max(0.0, float(duration)),
                "ok": bool(ok),
                "note": str(note or ""),
                "status": str(note or ""),
                "days": _merge_days(prev, ts, bool(ok)),
            }
            self._records[str(name)] = entry
            self._save()
            return dict(entry)

    def get(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            self._refresh()
            rec = self._records.get(name)
            return dict(rec) if rec is not None else None

    def last_run(self, task_name: str) -> dict[str, Any] | None:
        return self.get(task_name)

    def done_today(self, name: str, now: float | None = None) -> bool:
        with self._lock:
            rec = self.get(name)
            if not rec or not rec.get("ok"):
                return False
            return float(rec["finished"]) >= day_start_ts(now)

    def is_completed_today(self, name: str, now: float | None = None) -> bool:
        return self.done_today(name, now=now)

    def done_this_week(self, name: str, now: float | None = None) -> bool:
        with self._lock:
            rec = self.get(name)
            if not rec or not rec.get("ok"):
                return False
            return float(rec["finished"]) >= week_start_ts(now)

    def is_completed_this_week(self, name: str, now: float | None = None) -> bool:
        return self.done_this_week(name, now=now)

    def done_this_month(self, name: str, now: float | None = None) -> bool:
        """判断任务在本自然游戏月（每月 1 日 04:00 UTC+8 起）内是否已完成。"""
        with self._lock:
            rec = self.get(name)
            if not rec or not rec.get("ok"):
                return False
            return float(rec["finished"]) >= month_start_ts(now)

    def done_in_period(self, name: str, period: str = "day", now: float | None = None) -> bool:
        """按指定周期（day / week / month）判断任务当前周期是否已完成。"""
        p = str(period or "day").strip().lower()
        if p == "week":
            return self.done_this_week(name, now=now)
        if p == "month":
            return self.done_this_month(name, now=now)
        return self.done_today(name, now=now)

    def recent_days(
        self, name: str, count: int = 7, now: float | None = None
    ) -> list[bool | None]:
        """由远及近返回最近 ``count`` 个游戏日状态：True(完成)/False(失败)/None(未跑)。"""
        with self._lock:
            self._refresh()
            record = self._records.get(name) or {}
            days = record.get("days") if isinstance(record.get("days"), dict) else {}
            if not days and record.get("finished"):
                days = {game_day_key(float(record["finished"])): bool(record.get("ok"))}
            today = day_start_ts(now)
            result: list[bool | None] = []
            for offset in range(count - 1, -1, -1):
                key = game_day_key(today - offset * 86400 + 1)
                val = days.get(key)
                result.append(None if val is None else bool(val))
            return result

    def record_task_done(self, task: Any, finished: float | None = None) -> None:
        """记录单次完成任务；若为批处理任务则同步扇出子任务记录。"""
        finished_ts = time.time() if finished is None else float(finished)
        started = float(getattr(task, "start_time", 0) or 0)
        duration = max(0.0, finished_ts - started) if started else None
        info = _task_info_snapshot(task)
        ok = _is_successful_run(info)
        status_text = str(info.get("状态", ""))
        task_name = str(getattr(task, "name", "") or "")

        with self._lock:
            self._refresh()
            if task_name:
                self._records[task_name] = {
                    "finished": finished_ts,
                    "duration": duration,
                    "status": status_text,
                    "note": status_text,
                    "ok": ok,
                    "days": _merge_days(self._records.get(task_name), finished_ts, ok),
                }
            child_tasks = getattr(task, "child_tasks", None)
            if child_tasks:
                self._record_batch_children(task, child_tasks, info, finished_ts, duration)
            else:
                _log_single_run(
                    task,
                    info,
                    ok,
                    started or None,
                    finished_ts,
                    str(self.path.parent),
                )
            self._save()

    def record_stopped_batch(self, task: Any, stopped: float | None = None) -> None:
        """手动停止批处理时保留已完成子任务的记录。"""
        child_tasks = getattr(task, "child_tasks", None)
        if not child_tasks:
            return
        stopped_ts = time.time() if stopped is None else float(stopped)
        started = float(getattr(task, "start_time", 0) or 0)
        duration = max(0.0, stopped_ts - started) if started else None
        info = _task_info_snapshot(task)
        with self._lock:
            self._refresh()
            if self._record_batch_children(task, child_tasks, info, stopped_ts, duration):
                self._save()

    def _record_batch_children(
        self,
        task: Any,
        child_tasks: Any,
        info: dict[str, Any],
        finished: float,
        duration: float | None,
    ) -> bool:
        done_text = info.get("完成")
        fail_text = info.get("失败")
        name_by_config_key = self._child_display_names(task, child_tasks)
        child_finished = getattr(task, "_child_finished", None) or {}
        child_started = getattr(task, "_child_started", None) or {}
        week_done_already = getattr(task, "_week_done_already", None) or {}
        recorded = False
        for child in child_tasks:
            config_key = getattr(child, "config_key", None)
            if config_key is None and isinstance(child, (tuple, list)) and child:
                config_key = str(child[0])
            if not config_key:
                continue
            completed = contains_joined_name(done_text, config_key)
            failed = contains_joined_name(fail_text, config_key)
            already = not completed and not failed and config_key in week_done_already
            if already:
                completed = True
            if completed == failed:
                continue
            recorded = True
            name = name_by_config_key.get(config_key, config_key)
            child_end = float(child_finished.get(config_key, finished))
            child_start_raw = child_started.get(config_key)
            child_start = float(child_start_raw) if child_start_raw else None
            child_duration = (
                max(0.0, child_end - child_start) if child_start is not None else duration
            )
            stamp = child_end
            if child_start is not None and day_start_ts(child_start) != day_start_ts(child_end):
                stamp = child_start
            status = (
                f"随全量日常跳过（{week_done_already[config_key]}）"
                if already
                else "随全量日常完成"
                if completed
                else "随全量日常失败"
            )
            self._records[name] = {
                "finished": stamp,
                "duration": child_duration,
                "status": status,
                "note": status,
                "ok": completed,
                "days": _merge_days(self._records.get(name), stamp, completed),
            }
        return recorded

    @staticmethod
    def _child_display_names(task: Any, child_tasks: Any) -> dict[str, str]:
        names: dict[str, str] = {}
        executor = getattr(task, "executor", None)
        for child in child_tasks:
            config_key = getattr(child, "config_key", None)
            task_class = getattr(child, "task_class", None)
            if config_key is None and isinstance(child, (tuple, list)) and child:
                config_key = str(child[0])
                task_class = child[3] if len(child) > 3 else None
            if not config_key:
                continue
            child_task = None
            if executor is not None and task_class is not None:
                try:
                    child_task = executor.get_task_by_class(task_class)
                except Exception:
                    child_task = None
            names[config_key] = str(getattr(child_task, "name", None) or config_key)
        return names

    def clear_key(self, name: str) -> bool:
        """删除单个任务完成记录并原子落盘，返回是否实际删除。"""
        with self._lock:
            self._refresh()
            if name not in self._records:
                return False
            self._records.pop(name, None)
            self._save()
            return True

    def clear_prefix(self, prefix: str) -> int:
        """按前缀批量清理完成记录（仅当有命中时落盘），返回清理条数。"""
        with self._lock:
            self._refresh()
            matched = [k for k in self._records if k.startswith(prefix)]
            if not matched:
                return 0
            for k in matched:
                self._records.pop(k, None)
            self._save()
            return len(matched)

    def today_records(self, now: float | None = None) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._refresh()
            anchor = day_start_ts(now)
            return {
                name: dict(rec)
                for name, rec in self._records.items()
                if float(rec.get("finished", 0.0)) >= anchor
            }

    def all_records(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._refresh()
            return {name: dict(rec) for name, rec in self._records.items()}

    def clear(self) -> None:
        with self._lock:
            self._records = {}
            try:
                self.path.unlink()
            except OSError:
                pass
            self._stamp = self._file_stamp()


def _log_single_run(
    task: Any,
    info: dict[str, Any],
    ok: bool,
    started: float | None,
    finished: float,
    folder: str,
) -> None:
    try:
        from yes_nk.tasks import run_log, run_report

        notes = (
            run_report.loose_note(started, finished),
            "" if ok else str(info.get("状态", "")),
        )
        run_log.add(
            str(getattr(task, "name", "") or ""),
            run_log.DONE if ok else run_log.FAIL,
            started=started,
            finished=finished,
            note="，".join(part for part in notes if part),
            images=run_report.loose_pictures(started, finished),
            trade=run_report.loose_trade(started, finished),
            folder=folder,
        )
    except Exception as exc:
        logger.error(f"run log failed: {exc}")


def set_default_path(path: Path | None = None) -> None:
    """设置默认 RunHistoryStore 路径（传入 None 恢复默认账号隔离路径）。"""
    global _custom_default_path, _default_store, _default_store_own
    with _lock:
        _custom_default_path = Path(path) if path is not None else None
        _default_store = None
        _default_store_own = True


def set_default_store(store: RunHistoryStore | None) -> None:
    """覆盖进程级默认存储实例（测试用）；传入 None 恢复惰性创建。"""
    global _default_store, _default_store_own
    with _lock:
        _default_store = store
        _default_store_own = store is None


def _default_path() -> Path:
    if _custom_default_path is not None:
        return _custom_default_path
    base = (
        test_run.scratch() / "configs" / DEFAULT_FILE[-1]
        if test_run.active()
        else DEFAULT_HISTORY_PATH
    )
    return Path(accounts.scoped(base))


def default_store() -> RunHistoryStore:
    """获取当前账号作用域的 RunHistoryStore 单例。"""
    global _default_store
    with _lock:
        target = _default_path()
        if _default_store is None or (_default_store_own and _default_store.path != target):
            _default_store = RunHistoryStore(target)
        return _default_store


def install_run_history_recorder() -> bool:
    """连接 ok-script task_done 信号，自动记录任务完成历史与调度器退避。"""
    if getattr(install_run_history_recorder, "_installed", False):
        return False
    try:
        from ok.core.events import communicate
        from PySide6.QtCore import QObject
    except Exception:
        return False

    class _Recorder(QObject):
        def on_task_done(self, task: Any) -> None:
            try:
                from yes_nk.tasks import problem_report

                if problem_report.is_trigger(task):
                    return
            except Exception:
                pass
            name = str(getattr(task, "name", ""))
            try:
                if _task_info_snapshot(task).get(NOT_STARTED_KEY):
                    return
            except Exception:
                pass
            try:
                default_store().record_task_done(task)
                record = default_store().last_run(name)
            except Exception as exc:
                logger.error(f"record run history failed: {exc}")
                record = None
            try:
                from yes_nk.tasks import scheduler as task_scheduler

                if record is not None:
                    ok = bool(record.get("ok"))
                else:
                    ok = is_successful_run(_task_info_snapshot(task))
                task_scheduler.default_store().delay_after_run(name, ok=ok)
            except Exception as exc:
                logger.error(f"record schedule failed: {exc}")

    try:
        recorder = _Recorder()
        communicate.task_done.connect(recorder.on_task_done)
    except Exception:
        return False
    install_run_history_recorder._recorder = recorder  # type: ignore[attr-defined]
    install_run_history_recorder._installed = True  # type: ignore[attr-defined]
    return True
