"""按游戏日（04:00 UTC+8 / 05:00 UTC+9）落盘的实时执行报表与今日流水模块（对齐 YES-BD2 run_report）。

维护：
1. 进行中内存报表 `_active`（供首页 Hero 卡片、今日报表页、桌面分身同步与崩溃标活）；
2. 最新完成报表 `configs/run_reports.json`（按账号隔离、原子写盘、mtime 缓存刷新）；
3. 流水记录统一委托 `yes_nk.tasks.run_log` 写入 `configs/run_log.json`，`today_entries()` 无缝兼容；
4. 报表附件图片保存至 `screenshots/run_report/<game_day>/`（保留 7 游戏日、每类最多 8 张）。
"""

from __future__ import annotations

import copy
from datetime import datetime
import json
import logging
from pathlib import Path
import shutil
import threading
import time
from typing import Any

from yes_nk.compat.safe_json import read_json_file, write_text_atomic
from yes_nk.config import PROJECT_ROOT
from yes_nk.utils import accounts, image_io, test_run
from yes_nk.utils.game_day import GAME_TZ, game_day_key

logger = logging.getLogger(__name__)

WAIT = "wait"
RUN = "run"
DONE = "done"
SKIP = "skip"
FAIL = "fail"

DAILY_LABEL = "全量日常一条龙"

ENDED_DONE = "done"
ENDED_FAILED = "failed"
ENDED_ABORTED = "aborted"
ENDED_STOPPED = "stopped"
ENDED_ERROR = "error"
ENDED_SETUP = "setup"

DEFAULT_STORAGE_DIR = PROJECT_ROOT / "configs"
REPORT_FILENAME = "run_reports.json"
IMAGE_ROOT = ("screenshots", "run_report")
KEEP_IMAGE_DAYS = 7
MAX_IMAGES_PER_KIND = 8

_lock = threading.RLock()
_storage_dir: Path | None = None
_report_file: Path | None = None
_active: dict[str, Any] | None = None
_latest_stamp: tuple[Path, int, int] | None = None
_latest_cache: dict[str, Any] | None = None
_loose: list[tuple[float, str, str]] = []
_loose_trade: list[tuple[float, dict[str, Any]]] = []
_loose_notes: list[tuple[float, str]] = []


_SCALAR_TYPES = (str, int, float, bool, type(None))
_ROW_CONTAINER_KEYS = ("images", "trade")


def _clone_value(value: Any) -> Any:
    """快速复制 JSON 风格数据（dict/list/标量）；其它类型退回 copy.deepcopy。"""
    kind = type(value)
    if kind is dict:
        return {key: _clone_value(item) for key, item in value.items()}
    if kind is list:
        return [_clone_value(item) for item in value]
    if isinstance(value, _SCALAR_TYPES):
        return value
    return copy.deepcopy(value)


def _clone_string_lists(value: Any) -> Any:
    """图片表 ``{kind: [path, ...]}``：逐项拷贝列表；遇到非标量元素退回通用复制。"""
    if type(value) is dict:
        out: dict[Any, Any] = {}
        for key, item in value.items():
            if type(item) is list and all(isinstance(entry, _SCALAR_TYPES) for entry in item):
                out[key] = item[:]
            else:
                out[key] = _clone_value(item)
        return out
    return _clone_value(value)


def _clone_row(row: Any) -> Any:
    """复制报表行 dict（C 层 dict.copy + 仅重拷 images/trade 等容器），与内部状态完全隔离。"""
    if type(row) is not dict:
        return _clone_value(row)
    out = row.copy()
    images = out.get("images")
    if type(images) is dict:
        out["images"] = _clone_string_lists(images) if images else {}
    elif images is not None:
        out["images"] = _clone_value(images)
    trade = out.get("trade")
    if trade is not None:
        out["trade"] = _clone_value(trade)
    for key, item in out.items():
        if key in _ROW_CONTAINER_KEYS or isinstance(item, _SCALAR_TYPES):
            continue
        out[key] = _clone_value(item)
    return out


def _snapshot_report(report: dict[str, Any]) -> dict[str, Any]:
    """按已知 schema 快速复制报表，语义等同 ``copy.deepcopy`` 的完整隔离但快一个数量级以上。

    active() 等接口在主桌面与分身里被多个定时器高频调用；定时器只读返回值，但外部调用方
    仍可能就地修改返回 dict，因此这里逐层复制 rows / images / fps_tools / mark() 扩展字段，
    不共享任何可变容器（实测 22 行报表 ~10–40 µs，copy.deepcopy ~140 µs）。
    """
    out = report.copy()
    handled: set[str] = set()
    rows = out.get("rows")
    if type(rows) is list:
        out["rows"] = [_clone_row(row) for row in rows]
        handled.add("rows")
    images = out.get("images")
    if type(images) is dict:
        out["images"] = _clone_string_lists(images) if images else {}
        handled.add("images")
    fps_tools = out.get("fps_tools")
    if type(fps_tools) is list and all(isinstance(entry, _SCALAR_TYPES) for entry in fps_tools):
        out["fps_tools"] = fps_tools[:]
        handled.add("fps_tools")
    for key, item in out.items():
        if key in handled or isinstance(item, _SCALAR_TYPES):
            continue
        out[key] = _clone_value(item)
    return out


def set_storage_dir(path: Path | None = None) -> None:
    """设置报表与流水存储目录（传入 None 恢复默认 configs/，主要用于测试隔离）。"""
    global _storage_dir, _report_file, _latest_stamp, _latest_cache, _active
    with _lock:
        _storage_dir = Path(path) if path is not None else None
        _report_file = None
        _latest_stamp = None
        _latest_cache = None
        _active = None
        _loose.clear()
        _loose_trade.clear()
        _loose_notes.clear()


def set_report_file(path: str | Path | None) -> None:
    """将报表持久化路径指向指定文件（测试用）；传入 None 恢复账号隔离路径。"""
    global _report_file, _latest_stamp, _latest_cache
    with _lock:
        _report_file = Path(path) if path is not None else None
        _latest_stamp = None
        _latest_cache = None


def _report_path() -> Path:
    if _report_file is not None:
        return _report_file
    if _storage_dir is not None:
        return _storage_dir / REPORT_FILENAME
    base = (
        test_run.scratch() / "configs" / REPORT_FILENAME
        if test_run.active()
        else DEFAULT_STORAGE_DIR / REPORT_FILENAME
    )
    return Path(accounts.scoped(base))


def _run_log_folder() -> Path | None:
    if _report_file is not None or _storage_dir is not None or test_run.active():
        return _report_path().parent
    return None


def _file_stamp(path: Path) -> tuple[Path, int, int] | None:
    try:
        st = path.stat()
        return (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _read_json(path: Path) -> Any:
    try:
        return read_json_file(path)
    except Exception:
        return None


def _write_atomic_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    write_text_atomic(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _fps_tools() -> list[str]:
    try:
        from yes_nk.utils import fps_tools

        return list(fps_tools.running())
    except Exception:
        return []


def _mark_alive() -> None:
    with _lock:
        if _active is None:
            return
        report = _snapshot_report(_active)
        report_path = str(_report_path())
    try:
        from yes_nk.tasks import run_alive

        run_alive.write(report, report_path)
    except Exception as exc:
        logger.error(f"run mark failed: {exc}")


def _find_row(key: str) -> dict[str, Any] | None:
    if _active is None:
        return None
    for row in _active["rows"]:
        if row["key"] == key:
            return row
    return None


def _log_row(row: dict[str, Any], label: str | None) -> None:
    if not row.get("started"):
        return
    try:
        from yes_nk.tasks import run_log

        run_log.add(
            str(row.get("name") or row.get("key") or ""),
            str(row.get("state") or SKIP),
            started=row.get("started"),
            finished=row.get("finished"),
            note=str(row.get("note") or ""),
            via=str(label or ""),
            images=row.get("images") or None,
            trade=row.get("trade"),
            folder=_run_log_folder(),
        )
    except Exception as exc:
        logger.error(f"run log failed: {exc}")


def begin(label: str, mode: str, rows: list[tuple[str, str]]) -> dict[str, Any]:
    """初始化一份进行中的运行报表并返回深拷贝。"""
    global _active
    tools = _fps_tools()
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
                    "images": {},
                    "trade": None,
                }
                for key, name in rows
            ],
            "images": {},
            "notice": "",
            "scheduled": False,
            "fps_tools": tools,
        }
        snapshot = _snapshot_report(_active)
    _mark_alive()
    return snapshot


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
        row["images"] = {}
        row["trade"] = None
        _active["current"] = key
    _mark_alive()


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
        _log_row(row, _active.get("label"))
    _mark_alive()


def add_trade(trade: dict[str, Any]) -> None:
    """记录交易/兑换摘要到当前行（批量外写入 loose 队列）。"""
    with _lock:
        if _active is not None:
            row = _find_row(_active.get("current") or "")
            if row is not None:
                row["trade"] = copy.deepcopy(trade)
            return
        _loose_trade.append((time.time(), copy.deepcopy(trade)))
        del _loose_trade[:-4]


def loose_trade(started: float | None, finished: float) -> dict[str, Any] | None:
    with _lock:
        found = [
            trade
            for ts, trade in _loose_trade
            if (started is None or ts >= started - 1) and ts <= finished + 1
        ]
    return copy.deepcopy(found[-1]) if found else None


def add_note(key: str, note: str) -> None:
    with _lock:
        row = _find_row(key)
        if row is not None and note and note not in str(row.get("note") or ""):
            row["note"] = f"{row['note']}，{note}" if row.get("note") else str(note)


def replace_note(key: str, prefix: str, note: str) -> bool:
    """替换行 ``key`` 中以 ``prefix`` 开头的进度备注段；无对应行时返回 False。"""
    with _lock:
        row = _find_row(key)
        if row is None:
            return False
        parts = [
            part
            for part in str(row.get("note") or "").split("，")
            if part and not part.startswith(prefix)
        ]
        if note:
            parts.append(str(note))
        row["note"] = "，".join(parts)
        return True


def add_current_note(note: str) -> None:
    """向当前运行行追加备注；若不在批量内则记入 loose 备注队列。"""
    with _lock:
        if _active is not None:
            current = _active.get("current")
            if current:
                add_note(str(current), note)
            return
        if note:
            _loose_notes.append((time.time(), str(note)))
            del _loose_notes[:-8]


def loose_note(started: float | None, finished: float) -> str:
    with _lock:
        found = [
            note
            for ts, note in _loose_notes
            if (started is None or ts >= started - 1) and ts <= finished + 1
        ]
    return "，".join(dict.fromkeys(found))


def set_notice(text: str) -> None:
    """设置报表顶部提醒说明（例如开跑前检查提醒）。"""
    with _lock:
        if _active is not None:
            _active["notice"] = str(text or "")


def mark(key: str, value: Any) -> None:
    """设置当前进行中报表的扩展标记字段（如 ``scheduled``）。"""
    with _lock:
        if _active is not None:
            _active[str(key)] = value


def _notify(report: dict[str, Any]) -> None:
    if report.get("label") != DAILY_LABEL or report.get("ended") == ENDED_STOPPED:
        return
    try:
        from yes_nk.utils import run_notify

        run_notify.after_run(report)
    except Exception as exc:
        logger.error(f"run notify failed: {exc}")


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
                _log_row(row, report.get("label"))

        saved_report = _snapshot_report(report)
        path = _report_path()
        data = _read_json(path)
        if not isinstance(data, dict):
            data = {}
        data[str(saved_report.get("label") or "")] = saved_report
        _write_atomic_json(path, data)
        _latest_stamp = _file_stamp(path)
        _latest_cache = saved_report

    try:
        from yes_nk.tasks import run_alive

        run_alive.clear()
    except Exception as exc:
        logger.error(f"run mark not cleared: {exc}")

    _notify(saved_report)
    return _snapshot_report(saved_report)


def active() -> dict[str, Any] | None:
    """返回当前进行中报表的独立快照拷贝（空闲时返回 None）；修改返回值不影响内部状态。"""
    with _lock:
        return _snapshot_report(_active) if _active is not None else None


def load(label: str) -> dict[str, Any] | None:
    """按批处理标签读取已保存报表。"""
    data = _read_json(_report_path())
    if not isinstance(data, dict):
        return None
    report = data.get(label)
    return copy.deepcopy(report) if isinstance(report, dict) else None


def load_run(label: str, started: float | None) -> dict[str, Any] | None:
    """精确匹配 ``started`` 时间戳对应的保存报表，防止读取旧次运行残余。"""
    report = load(label)
    if report is None or started is None:
        return report
    try:
        same = abs(float(report.get("started") or 0.0) - float(started)) < 0.001
    except (TypeError, ValueError):
        return None
    return report if same else None


def saved() -> list[dict[str, Any]]:
    """返回全部已完成的报表（按完成时间倒序）。"""
    data = _read_json(_report_path())
    if not isinstance(data, dict):
        return []
    reports = [
        copy.deepcopy(r)
        for r in data.values()
        if isinstance(r, dict) and r.get("finished")
    ]
    return sorted(reports, key=lambda r: float(r.get("finished") or 0.0), reverse=True)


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
        return _snapshot_report(_latest_cache) if _latest_cache is not None else None


def stopped_row(report: dict[str, Any] | None, now: float | None = None) -> dict[str, Any] | None:
    """定位今日手动停止后「继续」应恢复到的第一条行。"""
    if not report or report.get("ended") != ENDED_STOPPED:
        return None
    if game_day_key(float(report.get("finished") or 0.0)) != game_day_key(now):
        return None
    rows = report.get("rows") or []
    for row in rows:
        if (
            row.get("started")
            and row.get("state") == SKIP
            and str(row.get("note") or "").startswith("手动停止")
        ):
            return _clone_row(row)
    waiting = next((row for row in rows if row.get("state") == WAIT), None)
    return _clone_row(waiting) if waiting is not None else None


def today_entries(day: str | float | None = None) -> list[dict[str, Any]]:
    """读取指定游戏日（默认今日，04:00 UTC+8 切日）的全部流水条目。"""
    day_key = day if isinstance(day, str) else game_day_key(day)
    folder = _run_log_folder()
    try:
        from yes_nk.tasks import run_log

        items = run_log.entries(day_key, folder=folder)
    except Exception:
        items = []

    if items:
        out: list[dict[str, Any]] = []
        for entry in items:
            copied = copy.deepcopy(entry)
            copied.setdefault("key", copied.get("name") or "")
            out.append(copied)
        return out

    # 兼容过渡：若 run_log 为空，回退读取旧格式 configs/run_log_<day>.json
    legacy_dir = _report_path().parent
    legacy = _read_json(legacy_dir / f"run_log_{day_key}.json")
    if not isinstance(legacy, list):
        return []
    return [copy.deepcopy(item) for item in legacy if isinstance(item, dict)]


# --------------------------------------------------------------- pictures


def _image_root() -> Path:
    if _storage_dir is not None:
        return _storage_dir.joinpath(*IMAGE_ROOT)
    if _report_file is not None:
        return _report_file.parent.joinpath(*IMAGE_ROOT)
    if test_run.active():
        return test_run.scratch().joinpath(*IMAGE_ROOT)
    return PROJECT_ROOT.joinpath(*IMAGE_ROOT)


def _prune_old_days(root: Path) -> None:
    try:
        days = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        return
    for old in days[:-KEEP_IMAGE_DAYS]:
        shutil.rmtree(old, ignore_errors=True)


def save_picture(frame: Any, kind: str) -> str | None:
    """保存报表截图到 ``screenshots/run_report/<game_day>/`` 并关联至当前报表行。"""
    if frame is None:
        return None
    try:
        root = _image_root()
        now = time.time()
        folder = root / game_day_key(now)
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.fromtimestamp(now, tz=GAME_TZ).strftime("%H%M%S")
        path = folder / f"{kind}-{stamp}-{int(now * 1000) % 1000:03d}.png"
        if not image_io.write(path, frame):
            return None
        _prune_old_days(root)
    except Exception as exc:
        logger.error(f"save report picture failed: {exc}")
        return None
    with _lock:
        if _active is not None:
            pictures = _active["images"].setdefault(kind, [])
            pictures.append(str(path))
            del pictures[:-MAX_IMAGES_PER_KIND]
            row = _find_row(_active.get("current") or "")
            if row is not None:
                row_imgs = row.setdefault("images", {}).setdefault(kind, [])
                row_imgs.append(str(path))
                del row_imgs[:-MAX_IMAGES_PER_KIND]
        else:
            _loose.append((time.time(), kind, str(path)))
            del _loose[:-MAX_IMAGES_PER_KIND * 4]
    return str(path)


def loose_pictures(started: float | None, finished: float) -> dict[str, list[str]]:
    """收集批量外单任务在 ``[started, finished]`` 之间保存的图片。"""
    found: dict[str, list[str]] = {}
    with _lock:
        for ts, kind, path in _loose:
            if (started is None or ts >= started - 1) and ts <= finished + 1:
                found.setdefault(kind, []).append(path)
    return found
