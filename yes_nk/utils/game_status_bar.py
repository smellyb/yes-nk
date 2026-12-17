"""Shared status HUD hit testing and click-through state."""

from __future__ import annotations

import copy
import json
import os
import threading
from contextlib import contextmanager

from yes_nk.compat.safe_json import read_json_file
from yes_nk.config import PROJECT_ROOT
from yes_nk.utils import test_run

import logging

logger = logging.getLogger(__name__)

ROOT = (test_run.scratch() if test_run.active() else PROJECT_ROOT)
SETTINGS_FILE = ROOT / "configs" / "game_status_bar.json"
SHOW_KEY = "show_on_game"

_handles: set[int] = set()
_live: dict[int, list[tuple[int, int, int, int]]] = {}
_buttons: dict[int, list[tuple[int, int, int, int]]] = {}
_actions: dict[int, list[tuple[str, tuple[int, int, int, int]]]] = {}
_press_handler = None  # the bar's press, safe to call from any thread
_held = 0
_lock = threading.Lock()
WS_EX_TRANSPARENT = 0x20
GWL_EXSTYLE = -20

_read_cache_lock = threading.Lock()
_read_cache: dict = {"key": None, "data": {}}


def _invalidate_read_cache() -> None:
    with _read_cache_lock:
        _read_cache["key"] = None
        _read_cache["data"] = {}


def _read() -> dict:
    """Read the settings; reused while ``(path, mtime_ns, size)`` is unchanged.

    The HUD asks for show/pinned/offset many times a second, so the JSON is
    only parsed again when the file really changed (the tool in 桌面分身
    shares this configs folder).  Writes below drop the cache at once, and
    each caller gets its own copy to edit.
    """
    path = SETTINGS_FILE
    try:
        stat = os.stat(path)
    except OSError:
        _invalidate_read_cache()
        return {}
    key = (os.fspath(path), int(stat.st_mtime_ns), int(stat.st_size))
    with _read_cache_lock:
        if _read_cache["key"] == key:
            return copy.deepcopy(_read_cache["data"])
    try:
        saved = read_json_file(path)
    except (OSError, ValueError):
        return {}
    data = saved if isinstance(saved, dict) else {}
    with _read_cache_lock:
        _read_cache["key"] = key
        _read_cache["data"] = data
    return copy.deepcopy(data)


def _write(saved: dict) -> None:
    from yes_nk.compat.safe_json import write_text_atomic

    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(SETTINGS_FILE, json.dumps(saved))
    except OSError as exc:
        logger.warning(f"game status bar: setting not saved ({exc})")
    finally:
        # The next read must see this write even if mtime/size came out the
        # same within the filesystem's timestamp grain.
        _invalidate_read_cache()


def enabled() -> bool:
    """Whether the HUD is shown over the game (cached by file mtime/size:
    the tool in 桌面分身 shares the configs folder, so a change made there
    still reaches the run inside at once)."""
    return bool(_read().get(SHOW_KEY, False))


def set_enabled(on: bool) -> None:
    saved = _read()
    saved[SHOW_KEY] = bool(on)
    _write(saved)


PIN_KEY = "pinned"
OFFSET_KEY = "offset"


def pinned() -> bool:
    """The capsule's 置顶."""
    return bool(_read().get(PIN_KEY, True))


def offset() -> tuple[int, int]:
    """Where the player dragged the capsule, from its own spot over the game."""
    value = _read().get(OFFSET_KEY)
    try:
        return int(value[0]), int(value[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return 0, 0


def _save(**values) -> None:
    saved = _read()
    saved.update(values)
    _write(saved)


def set_pinned(on: bool) -> None:
    _save(**{PIN_KEY: bool(on)})


def set_offset(dx: int, dy: int) -> None:
    _save(**{OFFSET_KEY: [int(dx), int(dy)]})


show_enabled = enabled
set_show_enabled = set_enabled


def register(hwnd: int) -> None:
    if hwnd:
        _handles.add(int(hwnd))


def unregister(hwnd: int) -> None:
    _handles.discard(int(hwnd or 0))
    _live.pop(int(hwnd or 0), None)
    _buttons.pop(int(hwnd or 0), None)
    _actions.pop(int(hwnd or 0), None)


def set_buttons(hwnd: int, rects: list[tuple[int, int, int, int]], actions=None) -> None:
    """Where the bar's buttons are on screen now (empty: none shown), and
    what each does (``actions``, same order)."""
    if rects:
        if _buttons.get(int(hwnd)) != list(rects):
            logger.info(f"game status bar: buttons at {list(rects)}")
        _buttons[int(hwnd)] = list(rects)
        if actions is not None:
            _actions[int(hwnd)] = list(zip(actions, rects))
        else:
            _actions.pop(int(hwnd), None)
    else:
        _buttons.pop(int(hwnd), None)
        _actions.pop(int(hwnd), None)


def button_at(point) -> str | None:
    """What the bar's button at ``point`` does (None: no button there)."""
    if not point:
        return None
    for pairs in list(_actions.values()):
        for action, rect in pairs:
            if _in(point, rect):
                return action
    return None


def live_at(point) -> bool:
    """A button at ``point`` takes the click itself right now."""
    return any(_in(point, rect) for rects in list(_live.values()) for rect in rects)


def set_press_handler(handler) -> None:
    global _press_handler
    _press_handler = handler


def press(action: str) -> bool:
    """Press the bar's ``action`` for the player (from the mouse hook)."""
    handler = _press_handler
    if handler is None:
        return False
    handler(action)
    return True


def on_button(point: tuple[int, int]) -> bool:
    """``point`` is on one of the bar's buttons (taking clicks or not)."""
    return any(_in(point, rect) for rects in list(_buttons.values()) for rect in rects)


def set_live(hwnd: int, rects: list[tuple[int, int, int, int]]) -> bool:
    """Let the buttons at ``rects`` take clicks (empty: none).  Refused (False)
    while the tool is pressing the real mouse (:func:`hold_clicks`)."""
    with _lock:
        if rects and _held:
            return False
        if rects:
            _live[int(hwnd)] = list(rects)
        else:
            _live.pop(int(hwnd), None)
        _set_click_through(int(hwnd), not rects)
        return True


def live_rects(hwnd: int) -> list[tuple[int, int, int, int]]:
    return list(_live.get(int(hwnd), ()))


def _set_click_through(hwnd: int, through: bool) -> None:
    import sys

    if sys.platform != "win32":
        return
    import ctypes

    user32 = ctypes.windll.user32
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    wanted = style | WS_EX_TRANSPARENT if through else style & ~WS_EX_TRANSPARENT
    if wanted != style:
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, wanted)


@contextmanager
def hold_clicks():
    """Around a real mouse press by the tool (the drag): every button goes
    back to letting the mouse through first, and none wakes up until it ends."""
    global _held
    with _lock:
        _held += 1
        for hwnd in list(_live):
            _live.pop(hwnd, None)
            try:
                _set_click_through(hwnd, True)
            except Exception:
                pass
    try:
        yield
    finally:
        with _lock:
            _held -= 1


def _in(point, rect) -> bool:
    return rect[0] <= point[0] < rect[2] and rect[1] <= point[1] < rect[3]


def is_bar(hwnd) -> bool:
    """``hwnd`` is the status bar (mouse goes through it to the game)."""
    try:
        return int(hwnd or 0) in _handles
    except (TypeError, ValueError):
        return False


def window_at(point: tuple[int, int]) -> int:
    """The top-level window under a screen point, looking through the bar."""
    import win32con
    import win32gui

    hwnd = win32gui.WindowFromPoint(point)
    root = win32gui.GetAncestor(hwnd, 2) or hwnd  # GA_ROOT
    if not is_bar(root):
        return hwnd
    if any(_in(point, rect) for rect in _live.get(int(root), ())):
        return root  # a button the player is pressing: not the game
    below = win32gui.GetWindow(root, win32con.GW_HWNDNEXT)
    while below:
        if not is_bar(below) and win32gui.IsWindowVisible(below):
            left, top, right, bottom = win32gui.GetWindowRect(below)
            if left <= point[0] < right and top <= point[1] < bottom:
                return below
        below = win32gui.GetWindow(below, win32con.GW_HWNDNEXT)
    return 0
