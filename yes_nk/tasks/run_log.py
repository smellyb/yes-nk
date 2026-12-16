"""Every task run of the game day, for the 今日报表 page.

``run_report`` keeps only the last 一键日常 / 一键周常 run and ``run_history``
only each task's last result, so a re-run hid the first one.  Here every
finished run is one entry: batch children as their rows end, single runs
when the executor reports them.  Entries live per game day (04:00 UTC+8) in
``configs/run_log.json``; the last few days are kept and account-scoped.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import threading
import time

from yes_nk.compat.safe_json import read_json_file, write_text_atomic
from yes_nk.utils import accounts
from yes_nk.utils.game_day import game_day_key, week_start_ts
from yes_nk.utils.plain_text import plain

logger = logging.getLogger(__name__)

LOG_FILE = ("configs", "run_log.json")
REPORT_FILE = ("configs", "run_reports.json")
ROOT = Path(__file__).resolve().parents[2]
KEEP_DAYS = 7

# Entry states, the same words as run_report rows.
DONE = "done"
FAIL = "fail"
SKIP = "skip"

# Where a run came from when it was not part of a batch.
SINGLE = "单独执行"

_lock = threading.RLock()


def _log_path(folder: str | Path | None) -> Path:
    if folder is not None:
        return Path(folder) / LOG_FILE[-1]
    # Each game account has its own day log.
    return Path(accounts.scoped(ROOT / "configs" / LOG_FILE[-1]))


def _report_path(folder: str | Path | None) -> Path:
    if folder is not None:
        return Path(folder) / REPORT_FILE[-1]
    return Path(accounts.scoped(ROOT / "configs" / REPORT_FILE[-1]))


def day_key(ts: float | None = None) -> str:
    return game_day_key(ts)


def _read(folder: str | Path | None) -> dict:
    try:
        data = read_json_file(_log_path(folder))
    except Exception:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("days"), dict):
        return {"days": {}}
    return data


def _write(data: dict, folder: str | Path | None) -> None:
    days = data.get("days")
    if not isinstance(days, dict):
        days = data["days"] = {}
    for old in sorted(days)[:-KEEP_DAYS]:
        days.pop(old, None)
    try:
        write_text_atomic(
            _log_path(folder),
            json.dumps(data, ensure_ascii=False, indent=1),
        )
    except Exception as exc:  # never let the log break a run
        logger.error(f"save run log failed: {exc}")


def add(
    name: str,
    state: str,
    *,
    started: float | None,
    finished: float | None = None,
    note: str = "",
    via: str = SINGLE,
    images: dict | None = None,
    trade: dict | None = None,
    folder: str | Path | None = None,
) -> None:
    finished = time.time() if finished is None else finished
    entry = {
        "name": str(name),
        "state": state,
        "started": started,
        "finished": finished,
        "duration": max(0.0, finished - float(started)) if started else None,
        "note": plain(str(note or "")),
        "via": str(via or SINGLE),
        "images": {
            kind: list(paths)
            for kind, paths in (images or {}).items()
            if paths
        },
    }
    if trade:
        entry["trade"] = trade
    if state == FAIL:
        tools = _fps_tools()
        if tools:
            entry["fps_tools"] = tools
    with _lock:
        data = _read(folder)
        key = day_key(finished)
        if key not in data["days"] or not isinstance(data["days"].get(key), list):
            data["days"][key] = _backfill(key, folder)
        data["days"][key].append(entry)
        _write(data, folder)


def _fps_tools() -> list[str]:
    try:
        from yes_nk.utils import fps_tools

        return fps_tools.running()
    except Exception:
        return []


def entries(day: str | None = None, folder: str | Path | None = None) -> list[dict]:
    """The runs of a game day (today by default), oldest first."""
    key = day or day_key()
    with _lock:
        data = _read(folder)
        found = data["days"].get(key)
        if found is None:
            found = _backfill(key, folder)
            if found:
                data["days"][key] = found
                _write(data, folder)
    if not isinstance(found, list):
        return []
    return sorted(
        (entry for entry in found if isinstance(entry, dict)),
        key=lambda entry: entry.get("finished") or 0,
    )


def week_seconds(now: float | None = None, folder: str | Path | None = None) -> float:
    """How long tasks ran this game week (since Monday's 04:00 reset)."""
    now = time.time() if now is None else now
    start = week_start_ts(now)
    total = 0.0
    for offset in range(7):
        moment = start + offset * 86400
        if moment > now:
            break
        for entry in entries(day_key(moment), folder):
            try:
                total += max(0.0, float(entry.get("duration") or 0))
            except (TypeError, ValueError):
                continue
    return total


def _backfill(key: str, folder: str | Path | None) -> list[dict]:
    """Runs of that day already in the saved batch reports (before this log)."""
    try:
        reports = read_json_file(_report_path(folder))
    except Exception:
        return []
    if not isinstance(reports, dict):
        return []
    found = []
    for report in reports.values():
        if not isinstance(report, dict) or not report.get("finished"):
            continue
        if day_key(report["finished"]) != key:
            continue
        for row in report.get("rows") or []:
            if not isinstance(row, dict) or not row.get("started"):
                continue
            if row.get("state") not in (DONE, FAIL, SKIP):
                continue
            found.append(
                {
                    "name": str(row.get("name") or row.get("key") or ""),
                    "state": row["state"],
                    "started": row.get("started"),
                    "finished": row.get("finished") or report["finished"],
                    "duration": row.get("duration"),
                    "note": str(row.get("note") or ""),
                    "via": str(report.get("label") or ""),
                    "images": {},
                }
            )
    return found


def group_by_task(day_entries: list[dict]) -> list[tuple[str, list[dict]]]:
    """(task name, its runs oldest first), tasks in the order they first ran."""
    groups: dict[str, list[dict]] = {}
    for entry in day_entries:
        groups.setdefault(str(entry.get("name") or ""), []).append(entry)
    return list(groups.items())


__all__ = [
    "DONE",
    "FAIL",
    "KEEP_DAYS",
    "LOG_FILE",
    "REPORT_FILE",
    "SINGLE",
    "SKIP",
    "add",
    "day_key",
    "entries",
    "group_by_task",
    "week_seconds",
]
