"""A chore done today, kept in its own small file per account.

The run history keeps only a task's latest run, so a later failed run would
hide what was already done that game day.  The chore's own file says it was
done today, however the run ended.

Paths are account-scoped through :mod:`yes_nk.utils.accounts`; during unit
tests the file is redirected into :func:`yes_nk.utils.test_run.scratch`.
"""

from __future__ import annotations

import json
from pathlib import Path
import time

from yes_nk.compat.safe_json import write_text_atomic
from yes_nk.utils.game_day import game_day_key

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _scratch(path: Path) -> Path:
    from yes_nk.utils import test_run

    if not path.is_absolute():
        return test_run.scratch() / path
    try:
        relative = path.resolve().relative_to(_PROJECT_ROOT.resolve())
    except (OSError, ValueError):
        return test_run.scratch() / path.name
    return test_run.scratch() / relative


def _path(relative: Path) -> Path:
    from yes_nk.utils import accounts, test_run

    path = Path(accounts.scoped(relative))
    return _scratch(path) if test_run.active() else path


def game_day(now: float | None = None) -> str:
    return game_day_key(time.time() if now is None else now)


def done_today(relative: Path, *, now: float | None = None) -> bool:
    try:
        data = json.loads(_path(Path(relative)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("day") == game_day(now)


def record_today(relative: Path, *, now: float | None = None) -> None:
    try:
        path = _path(Path(relative))
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(path, json.dumps({"day": game_day(now)}))
    except OSError:
        pass  # a record must never stop the run


__all__ = ["done_today", "game_day", "record_today"]
