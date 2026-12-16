"""周常的勾：这周做过就自动取消，下周自动勾回来。

一键日常照勾选跑周常那几项。哪一项这周做完了，工具就把它的勾取消，所以这周
不会再跑；到了下周（周一 04:00，UTC+8）工具取消过的勾会自己勾回来。玩家这周
想再跑一次，手动勾回去就会跑，跑完又会被取消。玩家自己取消的勾不会被勾回来。

记录放在 configs/weekly_ticks.json（账号隔离）：每一项「哪一次完成被处理过、
在哪一周」，桌面上的工具和桌面分身里的工具共用，每次都重新读。记录坏了就分
不出哪些勾是工具取消的，下周把没有记录的勾都勾回来（宁可多跑）。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import json
from pathlib import Path
import shutil
import time

from yes_nk.compat.safe_json import read_text_retrying, write_text_atomic
from yes_nk.utils import accounts
from yes_nk.utils.game_day import week_start_ts

ROOT = Path(__file__).resolve().parents[2]
STATE_FILE = ROOT / "configs" / "weekly_ticks.json"
# The batch's own finish stamp and the one run_history writes can differ a
# little; a completion this close to the handled one is the same completion.
SAME_RUN_SECONDS = 5.0
# The week the records were found broken.
LOST_KEY = "_lost"


def _read(path: Path, week: float) -> dict | None:
    """The records; None while the file is held open elsewhere."""
    try:
        value = json.loads(read_text_retrying(path))
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    except ValueError:
        value = None
    if isinstance(value, dict):
        return value
    try:
        shutil.copy2(path, f"{path}.corrupt")
    except OSError:
        pass
    state = {LOST_KEY: week}
    _write(path, state)
    return state


def _write(path: Path, state: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, json.dumps(state, ensure_ascii=False))
        return True
    except OSError:
        return False  # never let the ticks stop a run; the next sync tries again


def _entry(state: dict, key: str) -> dict | None:
    entry = state.get(key)
    if isinstance(entry, dict) and isinstance(entry.get("done"), (int, float)):
        return entry
    return None


def sync(
    config,
    children: Iterable[tuple[str, str]],
    last_run: Callable[[str], dict | None],
    now: float | None = None,
    path: Path | None = None,
) -> list[str]:
    """Bring the 周常 ticks in ``config`` up to date; returns the keys changed.

    ``children`` are (config key, task name) pairs; ``last_run`` is
    run_history's lookup by task name.
    """
    path = Path(accounts.scoped(STATE_FILE)) if path is None else Path(path)
    week = week_start_ts(now)
    state = _read(path, week)
    if state is None:
        return []
    lost = state.get(LOST_KEY)
    lost = isinstance(lost, (int, float)) and lost < week
    changed: list[str] = []
    untick: list[str] = []
    dirty = False
    for key, name in children:
        entry = _entry(state, key)
        record = last_run(name) or {}
        finished = record.get("finished") if record.get("ok") else None
        new_done = (
            isinstance(finished, (int, float))
            and finished >= week
            and (entry is None or finished > entry["done"] + SAME_RUN_SECONDS)
        )
        if new_done:
            state[key] = {"done": finished, "week": week}
            dirty = True
            if bool(config.get(key, True)):
                untick.append(key)
        elif (entry is not None and entry.get("week", 0) < week) or (entry is None and lost):
            # A new week: give back the tick the tool took away.  With the
            # records lost, every untick comes back (the safe side).
            state.pop(key, None)
            dirty = True
            if not bool(config.get(key, True)):
                config[key] = True
                changed.append(key)
    if lost:
        state.pop(LOST_KEY, None)
        dirty = True
    if dirty and not _write(path, state):
        # A tick is taken only with its record kept, or next week could
        # not give it back.
        untick = []
    for key in untick:
        config[key] = False
        changed.append(key)
    return changed


def mark_done(
    config,
    key: str,
    finished: float | None = None,
    now: float | None = None,
    path: Path | None = None,
    started: float | None = None,
) -> None:
    """A 周常 just finished in a run: take its tick away for this week.

    One started before Monday 04:00 is last week's: the new week keeps its tick.
    """
    path = Path(accounts.scoped(STATE_FILE)) if path is None else Path(path)
    finished = time.time() if finished is None else finished
    week = week_start_ts(now)
    if started is not None and week_start_ts(started) < week:
        return
    state = _read(path, week)
    if state is None:
        return  # kept ticked; the next sync takes it away with its record
    state[key] = {"done": finished, "week": week}
    if _write(path, state) and bool(config.get(key, True)):
        config[key] = False


__all__ = [
    "LOST_KEY",
    "ROOT",
    "SAME_RUN_SECONDS",
    "STATE_FILE",
    "mark_done",
    "sync",
]
