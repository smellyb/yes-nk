"""按游戏日（05:00 UTC+8）落盘的任务执行历史账本（对齐 YES-BD2 run_history）。

用于记录每日/每周各流水线与子任务的最近完成时间，支撑：
1. 首页环形进度条与瓷砖当日完成态展示；
2. DailyTask 的 ``incomplete``（「只跑今日剩余」）断点续跑模式；
3. 主桌面与桌面分身子会话进程间通过文件 mtime 自动同步完成记录。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from yes_nk.config import PROJECT_ROOT

DAILY_REFRESH_HOUR = 5
GAME_TZ = timezone(timedelta(hours=8))
STORE_VERSION = 1
KEEP_DAYS = 14
DEFAULT_HISTORY_PATH = PROJECT_ROOT / "configs" / "task_run_history.json"

_lock = threading.RLock()
_custom_default_path: Path | None = None
_default_store: RunHistoryStore | None = None


def _to_game_tz(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=GAME_TZ)


def day_start_ts(now: float | None = None) -> float:
    """返回指定时间所属游戏日的起始时间戳（北京时间每日 05:00）。"""
    moment = _to_game_tz(time.time() if now is None else now)
    anchor = moment.replace(hour=DAILY_REFRESH_HOUR, minute=0, second=0, microsecond=0)
    if moment < anchor:
        anchor -= timedelta(days=1)
    return anchor.timestamp()


def game_day_key(ts: float | None = None) -> str:
    """返回指定时间所属游戏日键（YYYY-MM-DD，按北京时间 05:00 切日）。"""
    return _to_game_tz(day_start_ts(ts)).date().isoformat()


def week_start_ts(now: float | None = None) -> float:
    """返回指定时间所属游戏周的起始时间戳（北京时间周一 05:00）。"""
    day_start = _to_game_tz(day_start_ts(now))
    monday = day_start - timedelta(days=day_start.weekday())
    return monday.timestamp()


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

    def __init__(self, path: Path | None = None) -> None:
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
            data = json.loads(self.path.read_text(encoding="utf-8"))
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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            {"version": STORE_VERSION, "tasks": self._records},
            ensure_ascii=False,
            indent=2,
        ).encode("utf-8")
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_bytes(payload)
        os.replace(tmp, self.path)
        self._stamp = self._file_stamp()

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

    def done_today(self, name: str, now: float | None = None) -> bool:
        with self._lock:
            rec = self.get(name)
            if not rec or not rec.get("ok"):
                return False
            return float(rec["finished"]) >= day_start_ts(now)

    def done_this_week(self, name: str, now: float | None = None) -> bool:
        with self._lock:
            rec = self.get(name)
            if not rec or not rec.get("ok"):
                return False
            return float(rec["finished"]) >= week_start_ts(now)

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


def set_default_path(path: Path | None = None) -> None:
    """设置默认 RunHistoryStore 路径（传入 None 恢复默认 configs/task_run_history.json）。"""
    global _custom_default_path, _default_store
    with _lock:
        _custom_default_path = Path(path) if path is not None else None
        _default_store = None


def default_store() -> RunHistoryStore:
    """获取当前进程共享的 RunHistoryStore 单例。"""
    global _default_store
    with _lock:
        target = _custom_default_path or DEFAULT_HISTORY_PATH
        if _default_store is None or _default_store.path != target:
            _default_store = RunHistoryStore(target)
        return _default_store
