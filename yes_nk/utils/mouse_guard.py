"""Track real mouse activity, nested cursor guards and borrowed focus."""

from __future__ import annotations

import threading
import time

# A guard left on (a crash between start and stop) never holds the mouse
# longer than this; the longest real action (a drag) takes about 2 s.
MAX_SECONDS = 15.0

_lock = threading.Lock()
_hooked = False
_depth = 0
_since = 0.0
_player_point: tuple[int, int] | None = None

QUIET_SECONDS = 0.6
# The tool's own SetCursorPos may reach the hook as a real move: those during
# a press and this long after are not the player's.
TOOL_ECHO_SECONDS = 0.15
_last_player_mouse = 0.0
_tool_busy = 0
_tool_until = 0.0
_waited_total = 0.0
_borrowing = 0


def set_hooked(on: bool) -> None:
    """The takeover monitor's mouse hook runs on this desktop (it does the holding)."""
    global _hooked
    _hooked = bool(on)


def start(player_point) -> bool:
    """Hold the player's mouse; False when there is no hook to do it."""
    global _depth, _since, _player_point
    with _lock:
        if not _hooked:
            return False
        if _depth == 0 or _expired():
            _depth = 0
            _since = time.monotonic()
            _player_point = tuple(player_point) if player_point else None
        _depth += 1
        return True


def stop() -> None:
    global _depth, _player_point
    with _lock:
        _depth = max(0, _depth - 1)
        if _depth == 0:
            _player_point = None


def active() -> bool:
    with _lock:
        return _depth > 0 and not _expired()


def player_point() -> tuple[int, int] | None:
    """Where the player's cursor was when the hold began (it goes back there after)."""
    return _player_point


def _expired() -> bool:
    return time.monotonic() - _since > MAX_SECONDS




def hooked() -> bool:
    return _hooked


def note_player_mouse(now: float | None = None) -> None:
    """A real (not injected) mouse move, press or wheel reached the hook."""
    global _last_player_mouse
    now = time.monotonic() if now is None else now
    with _lock:
        if _tool_busy or now < _tool_until:
            return  # the tool's own cursor moves
        _last_player_mouse = now


def tool_pressing(on: bool) -> None:
    """The tool moves the cursor itself between on and off."""
    global _tool_busy, _tool_until
    with _lock:
        if on:
            _tool_busy += 1
        else:
            _tool_busy = max(0, _tool_busy - 1)
            _tool_until = time.monotonic() + TOOL_ECHO_SECONDS  # 自己等：不是等待，只记下光标回声到何时为止


def mouse_quiet(button_held: bool = False, now: float | None = None) -> bool:
    """The player's mouse stood still QUIET_SECONDS with no button held
    (always True without the hook: nothing to wait for)."""
    if not _hooked:
        return True
    now = time.monotonic() if now is None else now
    with _lock:
        last = _last_player_mouse
    return not button_held and now - last >= QUIET_SECONDS


def player_still_for(now: float | None = None) -> float:
    """Seconds since the player last moved, pressed or wheeled the mouse."""
    now = time.monotonic() if now is None else now
    with _lock:
        last = _last_player_mouse
    return max(0.0, now - last)


def add_waited(seconds: float) -> None:
    """Time spent waiting for the player's mouse: not part of any step."""
    global _waited_total
    with _lock:
        _waited_total += max(0.0, float(seconds))


def waited_total() -> float:
    with _lock:
        return _waited_total


def clock() -> float:
    """time.monotonic() without the time spent waiting for the player's mouse:
    the clock every 「卡住 10 秒」 and step wait counts on."""
    return time.monotonic() - waited_total()


def borrow_start() -> None:
    global _borrowing
    with _lock:
        _borrowing += 1


def borrow_stop() -> None:
    global _borrowing
    with _lock:
        _borrowing = max(0, _borrowing - 1)


def borrowing() -> bool:
    """A press has the game in front for a moment, taken from the player's window."""
    with _lock:
        return _borrowing > 0
