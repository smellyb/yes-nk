"""Global pause and stop hotkeys with polling fallback."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable

from yes_nk.compat.safe_json import read_json_file
from yes_nk.config import PROJECT_ROOT
from yes_nk.utils import test_run

import logging

logger = logging.getLogger(__name__)

ROOT = (test_run.scratch() if test_run.active() else PROJECT_ROOT)
KEYS_FILE = ROOT / "configs" / "hotkeys.json"

KEY_CHOICES = tuple(f"F{number}" for number in range(6, 13))
NONE = "无"  # the key is off; shown translated, saved as is
OPTIONS = (NONE, *KEY_CHOICES)
PAUSE = "pause"
STOP = "stop"
ACTIONS = (PAUSE, STOP)
LABELS = {PAUSE: "暂停/继续", STOP: "停止"}
DEFAULTS = {PAUSE: "F8", STOP: "F9"}
OK_START_STOP = "Start/Stop"


def key_code(name: str) -> int:
    return 0x70 + int(name[1:]) - 1 if name in KEY_CHOICES else 0


def display(key: str) -> str:
    """The picker's text for a saved key (「无」 in the app's language)."""
    if key == NONE:
        from yes_nk.gui.shell.widgets import t

        return t(NONE)
    return key


def from_display(text: str) -> str:
    return text if text in KEY_CHOICES else NONE


def _read_file() -> dict:
    try:
        saved = read_json_file(KEYS_FILE)
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def keys() -> dict[str, str]:
    """The two keys now; anything missing or broken falls back to the defaults
    (and a duplicate falls back too, so the two never share a key).
    Either can be 「无」 (off), both at once."""
    saved = _read_file()
    chosen: dict[str, str] = {}
    for action in ACTIONS:
        key = saved.get(action)
        chosen[action] = key if key in OPTIONS else DEFAULTS[action]
    if chosen[PAUSE] != NONE and chosen[PAUSE] == chosen[STOP]:
        chosen[STOP] = next(k for k in (DEFAULTS[STOP], *KEY_CHOICES) if k != chosen[PAUSE])
    return chosen


def set_key(action: str, key: str) -> dict[str, str]:
    """Give ``action`` this key; whoever had it takes ``action``'s old key.
    「无」 turns the key off and swaps with nobody."""
    if action not in ACTIONS or key not in OPTIONS:
        return keys()
    current = keys()
    for other, other_key in current.items():
        if key != NONE and other != action and other_key == key:
            old = current[action]
            if old == NONE:  # don't switch the other key off: give it a free one
                taken = {key, *current.values()}
                old = next(k for k in (DEFAULTS[other], *KEY_CHOICES) if k not in taken)
            current[other] = old
    current[action] = key
    return _save_bindings(current)


def _save_bindings(current):
    try:
        from yes_nk.compat.safe_json import write_text_atomic

        KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(
            KEYS_FILE, json.dumps({PAUSE: current[PAUSE], STOP: current[STOP]})
        )
    except OSError as exc:
        logger.warning(f"hotkeys: not saved ({exc})")
    if _listener is not None:
        _listener.rebind()
    for callback in list(_changed):
        try:
            callback()
        except Exception as exc:
            logger.warning(f"hotkeys: change callback failed ({exc})")
    return current


def hint(current: dict[str, str] | None = None) -> str:
    """The line on 首页 while a run is on (only the keys that are on)."""
    from yes_nk.gui.shell.widgets import tf

    current = current or keys()
    pause, stop = current[PAUSE], current[STOP]
    if pause != NONE and stop != NONE:
        return tf("按 {pause} 暂停、{stop} 停止，可在设置里改", pause=pause, stop=stop)
    if pause != NONE:
        return tf("按 {pause} 暂停，可在设置里改", pause=pause)
    if stop != NONE:
        return tf("按 {stop} 停止，可在设置里改", stop=stop)
    return tf("快捷键已关闭，可在设置里改")


_changed: list[Callable[[], None]] = []


def on_changed(callback: Callable[[], None]) -> None:
    _changed.append(callback)


def turn_off_ok_hotkey() -> None:
    """ok-script's own F9 pauses the whole executor; ours replaces it."""
    try:
        from ok import og

        options = og.executor.basic_options
        if options.get(OK_START_STOP) != "None":
            options[OK_START_STOP] = "None"
    except Exception as exc:
        logger.warning(f"hotkeys: could not turn off ok's Start/Stop key ({exc})")


WM_HOTKEY = 0x0312
WM_TIMER = 0x0113
WM_APP_REBIND = 0x8000 + 1
MOD_NOREPEAT = 0x4000
_IDS = {PAUSE: 0xB201, STOP: 0xB202}
POLL_MS = 25
RETRY_MS = 5000


class KeyWatch:
    """Presses of keys the tool could not register, read by polling.

    ``tick(read, now_ms)`` gets the actions whose key went down since the
    last tick (one per press, holding the key does not repeat) and whether it
    is time to try registering them again.  ``read(code)`` is
    ``(down now, pressed since the last read)``.
    """

    def __init__(self):
        self.keys: dict[str, int] = {}
        self._down: dict[str, bool] = {}
        self._last_retry = 0.0

    def watch(self, action: str, code: int, is_down: bool = False) -> None:
        self.keys[action] = code
        # a key already held while the watch starts is not a press
        self._down[action] = is_down

    def drop(self, action: str) -> None:
        self.keys.pop(action, None)
        self._down.pop(action, None)

    def tick(
        self, read: Callable[[int], tuple[bool, bool]], now_ms: float
    ) -> tuple[list[str], bool]:
        pressed = []
        for action, code in self.keys.items():
            down, tapped = read(code)
            # Up before and now down, or a whole tap between two reads.  A key
            # that was already down is the same press (its auto-repeat also
            # sets the tapped bit).
            if not self._down.get(action) and (down or tapped):
                pressed.append(action)
            self._down[action] = bool(down)
        retry = bool(self.keys) and now_ms - self._last_retry >= RETRY_MS
        if retry:
            self._last_retry = now_ms
        return pressed, retry


class HotkeyListener:
    """A thread holding the two global hotkeys; calls ``on_press(action)`` from it."""

    def __init__(self, on_press: Callable[[str], None]):
        self._on_press = on_press
        self.watch = KeyWatch()
        self._timer = 0
        self._thread_id = 0
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, name="Hotkeys", daemon=True)

    def start(self) -> None:
        self._thread.start()
        self._ready.wait(2)

    def rebind(self) -> None:
        if self._thread_id:
            import ctypes

            ctypes.windll.user32.PostThreadMessageW(self._thread_id, WM_APP_REBIND, 0, 0)

    def stop(self) -> None:
        if self._thread_id:
            import ctypes

            ctypes.windll.user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)  # WM_QUIT

    def _bind(self, user32) -> None:
        current = keys()
        for action, hotkey_id in _IDS.items():
            user32.UnregisterHotKey(None, hotkey_id)
            if current[action] == NONE:  # off: neither registered nor read
                self.watch.drop(action)
                continue
            code = key_code(current[action])
            if user32.RegisterHotKey(None, hotkey_id, MOD_NOREPEAT, code):
                self.watch.drop(action)
            else:
                # Another program already holds the key: read it directly.
                logger.warning(
                    f"hotkeys: {current[action]} for {action} is taken by another program;"
                    " reading the key directly"
                )
                self.watch.watch(action, code, self._read(user32, code)[0])
        self._set_timer(user32)
        logger.info(f"hotkeys: {LABELS[PAUSE]} {current[PAUSE]}, {LABELS[STOP]} {current[STOP]}")

    @staticmethod
    def _read(user32, code: int) -> tuple[bool, bool]:
        """Only the watched pause/stop keys are read; nothing is logged."""
        state = user32.GetAsyncKeyState(code)
        return bool(state & 0x8000), bool(state & 0x0001)

    def _set_timer(self, user32) -> None:
        if self.watch.keys and not self._timer:
            self._timer = user32.SetTimer(None, 0, POLL_MS, None)
        elif not self.watch.keys and self._timer:
            user32.KillTimer(None, self._timer)
            self._timer = 0

    def _poll(self, user32) -> None:
        pressed, retry = self.watch.tick(
            lambda code: self._read(user32, code), time.monotonic() * 1000
        )
        for action in pressed:
            self._press(action)
        if retry:
            self._retry(user32)

    def _retry(self, user32) -> None:
        """Register a watched key again once the other program let go of it."""
        for action, code in list(self.watch.keys.items()):
            if user32.RegisterHotKey(None, _IDS[action], MOD_NOREPEAT, code):
                logger.info(f"hotkeys: {action} key registered after all")
                self.watch.drop(action)
        self._set_timer(user32)

    def _press(self, action: str) -> None:
        try:
            self._on_press(action)
        except Exception as exc:
            logger.warning(f"hotkeys: {action} failed ({exc})")

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        msg = wintypes.MSG()
        # A thread has a message queue only once it asks for a message.
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        self._thread_id = kernel32.GetCurrentThreadId()
        try:
            self._bind(user32)
        finally:
            self._ready.set()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    action = next((a for a, i in _IDS.items() if i == msg.wParam), None)
                    if action is not None:
                        self._press(action)
                elif msg.message == WM_TIMER:
                    self._poll(user32)
                elif msg.message == WM_APP_REBIND:
                    self._bind(user32)
        finally:
            if self._timer:
                user32.KillTimer(None, self._timer)
            for hotkey_id in _IDS.values():
                user32.UnregisterHotKey(None, hotkey_id)


_listener: HotkeyListener | None = None


def start(callback: Callable[[str], None]) -> HotkeyListener | None:
    """Turn the hotkeys on (Windows, not in the 桌面分身: nobody types there)."""
    global _listener
    import sys

    if sys.platform != "win32" or _listener is not None:
        return _listener
    try:
        from yes_nk.utils.desktop_clone import in_clone

        if in_clone():
            return None
    except Exception:
        pass
    turn_off_ok_hotkey()
    _listener = HotkeyListener(callback)
    _listener.start()
    return _listener


def get_bindings() -> dict[str, str]:
    return keys()


def set_bindings(pause, stop) -> dict[str, str]:
    def normalize(value):
        if value is None or str(value).lower() in ("none", "", NONE):
            return NONE
        key = str(value).upper()
        if key not in KEY_CHOICES:
            raise ValueError("请选择 F6 到 F12 或无")
        return key

    pause, stop = normalize(pause), normalize(stop)
    if pause == stop != NONE:
        raise ValueError("暂停和停止不能使用同一个快捷键")
    return _save_bindings({PAUSE: pause, STOP: stop})


def reload() -> None:
    if _listener is not None:
        _listener.rebind()


def stop() -> None:
    global _listener
    listener, _listener = _listener, None
    if listener is not None:
        listener.stop()
        if threading.current_thread() is not listener._thread:
            listener._thread.join(timeout=2)
