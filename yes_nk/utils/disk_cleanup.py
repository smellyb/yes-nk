"""Keep the tool's own files on a player's PC small.

Run once at start.  What is already bounded elsewhere:
- logs/yes-nk*.log: ok-script rotates and keeps 7 days;
- screenshots/problem_report and screenshots/run_report keep 7 game days;
- configs/run_log.json keeps 7 game days.

What only grew, and is trimmed here:
- logs/crash-*.log: one file per start (almost always empty);
- logs/yes-nk_error.log: appended on errors, capped at 5 MB;
- screenshots/probes/*: failure pictures, 7 days / 150 MB;
- configs/run_log_<day>.json: legacy per-day logs older than 7 days;
- screenshots/recorded_frames/: keep the 5 newest sessions or <= 2 GB.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import time

DAY = 86400
CRASH_KEEP = 10
ERROR_LOG_MAX_BYTES = 5 * 1024 * 1024
PROBE_KEEP_DAYS = 7
PROBE_MAX_BYTES = 150 * 1024 * 1024
OLD_RUN_LOG_DAYS = 7
RECORDED_KEEP_SESSIONS = 5
RECORDED_MAX_BYTES = 2 * 1024 * 1024 * 1024

ROOT = Path(__file__).resolve().parents[2]


def _files(folder: Path, pattern: str) -> list[Path]:
    try:
        return sorted(
            (path for path in folder.glob(pattern) if path.is_file()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return []


def _remove(path: Path) -> int:
    try:
        size = path.stat().st_size
        path.unlink()
        return size
    except OSError:
        return 0


def _entry_size(path: Path) -> int:
    try:
        if path.is_file():
            return path.stat().st_size
    except OSError:
        return 0
    total = 0
    try:
        for item in path.rglob("*"):
            if item.is_file():
                try:
                    total += item.stat().st_size
                except OSError:
                    continue
    except OSError:
        return 0
    return total


def _remove_entry(path: Path) -> int:
    size = _entry_size(path)
    try:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink()
    except OSError:
        pass
    return size


def trim_crash_logs(logs: Path, current: Path | None = None) -> int:
    """Empty crash logs of earlier starts go; of the rest the newest few stay."""
    freed = 0
    kept = 0
    current_resolved = None
    if current is not None:
        try:
            current_resolved = Path(current).resolve()
        except OSError:
            current_resolved = None
    for path in _files(logs, "crash-*.log"):
        if current_resolved is not None:
            try:
                if path.resolve() == current_resolved:
                    continue
            except OSError:
                pass
        try:
            empty = path.stat().st_size == 0
        except OSError:
            continue
        if empty or kept >= CRASH_KEEP:
            freed += _remove(path)
        else:
            kept += 1
    return freed


def trim_log(path: Path, max_bytes: int = ERROR_LOG_MAX_BYTES) -> int:
    """Keep the last half of an over-long log file."""
    try:
        size = path.stat().st_size
        if size <= max_bytes:
            return 0
        keep = max_bytes // 2
        with open(path, "rb") as file:
            file.seek(size - keep)
            tail = file.read()
        path.write_bytes(tail)
        return size - len(tail)
    except OSError:
        return 0


def trim_error_log(logs: Path, max_bytes: int = ERROR_LOG_MAX_BYTES) -> int:
    return trim_log(logs / "yes-nk_error.log", max_bytes)


def trim_probe_outputs(folder: Path, now: float | None = None) -> int:
    """Failure pictures older than a week go, then the oldest past the cap."""
    now = time.time() if now is None else now
    freed = 0
    total = 0
    for path in _files(folder, "*"):
        try:
            stat = path.stat()
        except OSError:
            continue
        if now - stat.st_mtime > PROBE_KEEP_DAYS * DAY or total + stat.st_size > PROBE_MAX_BYTES:
            freed += _remove(path)
        else:
            total += stat.st_size
    return freed


def trim_old_run_logs(configs: Path, now: float | None = None) -> int:
    """Remove legacy ``configs/run_log_<YYYY-MM-DD>.json`` files older than 7 days."""
    now = time.time() if now is None else now
    freed = 0
    for path in _files(configs, "run_log_*.json"):
        try:
            if now - path.stat().st_mtime > OLD_RUN_LOG_DAYS * DAY:
                freed += _remove(path)
        except OSError:
            continue
    return freed


def trim_recorded_frames(
    folder: Path,
    keep_sessions: int = RECORDED_KEEP_SESSIONS,
    max_bytes: int = RECORDED_MAX_BYTES,
) -> int:
    """Keep the newest sessions and stay within the total size budget."""
    try:
        entries = []
        for entry in folder.iterdir():
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            entries.append((mtime, entry, _entry_size(entry)))
    except OSError:
        return 0
    entries.sort(key=lambda item: item[0], reverse=True)
    freed = 0
    total = 0
    for index, (_mtime, entry, size) in enumerate(entries):
        if index >= keep_sessions or total + size > max_bytes:
            freed += _remove_entry(entry)
        else:
            total += size
    return freed


def clean_up(root: Path | None = None, current_crash_log: Path | None = None) -> int:
    """Bytes freed; never raises (a failed clean-up must not stop the tool)."""
    root = ROOT if root is None else Path(root)
    freed = 0
    tasks = (
        lambda: trim_crash_logs(root / "logs", current_crash_log),
        lambda: trim_error_log(root / "logs"),
        lambda: trim_probe_outputs(root / "screenshots" / "probes"),
        lambda: trim_old_run_logs(root / "configs"),
        lambda: trim_recorded_frames(root / "screenshots" / "recorded_frames"),
    )
    for task in tasks:
        try:
            freed += int(task() or 0)
        except Exception:
            continue
    return freed


__all__ = [
    "CRASH_KEEP",
    "ERROR_LOG_MAX_BYTES",
    "PROBE_KEEP_DAYS",
    "PROBE_MAX_BYTES",
    "RECORDED_KEEP_SESSIONS",
    "RECORDED_MAX_BYTES",
    "clean_up",
    "trim_crash_logs",
    "trim_error_log",
    "trim_log",
    "trim_old_run_logs",
    "trim_probe_outputs",
    "trim_recorded_frames",
]
