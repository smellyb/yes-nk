"""按游戏日（05:00 UTC+8）落盘的实时执行报表与今日流水模块（对齐 YES-BD2 run_report）。

维护：
1. 进行中内存报表 `_active`（供首页 Hero 卡片、今日报表页、桌面分身同步）；
2. 最新完成报表 `configs/run_reports.json`（按 mtime 缓存刷新）；
3. 按游戏日分片的执行流水 `configs/run_log_<YYYY-MM-DD>.json`。
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import threading
import time
from typing import Any

from yes_nk.config import PROJECT_ROOT
from yes_nk.tasks.run_history import game_day_key

WAIT = "wait"
RUN = "run"
DONE = "done"
SKIP = "skip"
FAIL = "fail"

ENDED_DONE = "done"
ENDED_FAILED = "failed"
ENDED_STOPPED = "stopped"
ENDED_ERROR = "error"

DEFAULT_STORAGE_DIR = PROJECT_ROOT / "configs"
REPORT_FILENAME = "run_reports.json"

_lock = threading.RLock()
_storage_dir: Path | None = None
_active: dict[str, Any] | None = None
_latest_stamp: tuple[Path, int, int] | None = None
_latest_cache: dict[str, Any] | None = None


def _get_storage_dir() -> Path:
    return _storage_dir if _storage_dir is not None else DEFAULT_STORAGE_DIR


def _report_path() -> Path:
    return _get_storage_dir() / REPORT_FILENAME


def _log_path(day_key: str) -> Path:
    return _get_storage_dir() / f"run_log_{day_key}.json"


def set_storage_dir(path: Path | None = None) -> None:
    """设置报表与今日流水存储目录（传入 None 恢复默认 configs/，主要用于测试隔离）。"""
    global _storage_dir, _latest_stamp, _latest_cache, _active
    with _lock:
        _storage_dir = Path(path) if path is not None else None
        _latest_stamp = None
        _latest_cache = None
        _active = None


def _file_stamp(path: Path) -> tuple[Path, int, int] | None:
    try:
        st = path.stat()
        return (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _write_atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, path)


def _read_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _find_row(key: str) -> dict[str, Any] | None:
    if _active is None:
        return None
    for row in _active["rows"]:
        if row["key"] == key:
            return row
    return None


def _append_log_row(row: dict[str, Any], label: str | None) -> None:
    if not row.get("started"):
        return
    stamp_ts = float(row.get("started") or time.time())
    day_key = game_day_key(stamp_ts)
    path = _log_path(day_key)
    existing = _read_json(path)
    entries: list[dict[str, Any]] = list(existing) if isinstance(existing, list) else []
    entries.append(
        {
            "key": str(row.get("key") or ""),
            "name": str(row.get("name") or row.get("key") or ""),
            "state": str(row.get("state") or SKIP),
            "started": row.get("started"),
            "finished": row.get("finished"),
            "duration": row.get("duration"),
            "note": str(row.get("note") or ""),
            "via": str(label or ""),
        }
    )
    _write_atomic_json(path, entries)


def begin(label: str, mode: str, rows: list[tuple[str, str]]) -> dict[str, Any]:
    """初始化一份进行中的运行报表并返回深拷贝。"""
    global _active
    with _lock:
        _active = {
            "label": str(label),
            "mode": str(mode),
            "started": time.time(),
            "finished": None,
            "ended": None,
            "current": None,
            "rows": [
                {
                    "key": str(key),
                    "name": str(name),
                    "state": WAIT,
                    "started": None,
                    "finished": None,
                    "duration": None,
                    "note": "",
                }
                for key, name in rows
            ],
        }
        return copy.deepcopy(_active)


def row_started(key: str) -> None:
    """标记指定子任务开始执行。"""
    with _lock:
        row = _find_row(key)
        if row is None or _active is None:
            return
        row["state"] = RUN
        row["started"] = time.time()
        row["finished"] = None
        row["duration"] = None
        row["note"] = ""
        _active["current"] = key


def row_ended(key: str, state: str, note: str = "") -> None:
    """标记指定子任务结束；若实际执行过则写入当日游戏日流水。"""
    with _lock:
        row = _find_row(key)
        if row is None or _active is None:
            return
        now = time.time()
        row["state"] = str(state)
        if row.get("started"):
            row["finished"] = now
            row["duration"] = max(0.0, now - float(row["started"]))
        existing_note = str(row.get("note") or "")
        new_note = str(note or "")
        row["note"] = "，".join(part for part in (existing_note, new_note) if part)
        if _active.get("current") == key:
            _active["current"] = None
        _append_log_row(row, _active.get("label"))


def finish(ended: str) -> dict[str, Any] | None:
    """结束当前进行中的报表并原子持久化到 configs/run_reports.json。"""
    global _active, _latest_stamp, _latest_cache
    with _lock:
        if _active is None:
            return None
        report = _active
        _active = None
        now = time.time()
        report["finished"] = now
        report["ended"] = str(ended)
        report["current"] = None
        for row in report["rows"]:
            if row["state"] == RUN:
                row["state"] = FAIL if ended == ENDED_ERROR else SKIP
                if row.get("started"):
                    row["finished"] = now
                    row["duration"] = max(0.0, now - float(row["started"]))
                if ended == ENDED_STOPPED and not row.get("note"):
                    row["note"] = "手动停止"
                _append_log_row(row, report.get("label"))

        saved = copy.deepcopy(report)
        path = _report_path()
        data = _read_json(path)
        if not isinstance(data, dict):
            data = {}
        data[str(saved.get("label") or "")] = saved
        _write_atomic_json(path, data)
        _latest_stamp = _file_stamp(path)
        _latest_cache = saved
        return copy.deepcopy(saved)


def active() -> dict[str, Any] | None:
    """返回当前进行中报表的深拷贝（空闲时返回 None）。"""
    with _lock:
        return copy.deepcopy(_active) if _active is not None else None


def latest() -> dict[str, Any] | None:
    """读取最近一次结束并落盘的报表（按文件 mtime 自动刷新）。"""
    global _latest_stamp, _latest_cache
    with _lock:
        path = _report_path()
        stamp = _file_stamp(path)
        if stamp is None:
            _latest_stamp = None
            _latest_cache = None
            return None
        if stamp != _latest_stamp or _latest_cache is None:
            data = _read_json(path)
            if isinstance(data, dict):
                reports = [
                    r for r in data.values() if isinstance(r, dict) and r.get("finished")
                ]
                _latest_cache = max(
                    reports, key=lambda r: float(r.get("finished") or 0.0), default=None
                )
            else:
                _latest_cache = None
            _latest_stamp = stamp
        return copy.deepcopy(_latest_cache) if _latest_cache is not None else None


def today_entries(now: float | None = None) -> list[dict[str, Any]]:
    """读取指定时间所属游戏日（05:00 UTC+8）的全部流水条目。"""
    with _lock:
        day_key = game_day_key(now)
        data = _read_json(_log_path(day_key))
        if not isinstance(data, list):
            return []
        return [copy.deepcopy(item) for item in data if isinstance(item, dict)]
