"""Temporarily correct unsupported NIKKE client sizes."""

from __future__ import annotations

import contextlib
import itertools
import json
import time

from yes_nk.compat.safe_json import read_json_file
from yes_nk.config import PROJECT_ROOT
from yes_nk.utils import test_run

from yes_nk.compat.safe_json import write_text_atomic

SUPPORTED_SIZES = ((1920, 1080), (1600, 900), (1280, 720), (2560, 1440), (3840, 2160))
# The smallest supported size: the one most screens fit, and it takes the
# least of the screen from a player who wanted a small window.
FIX_SIZE = (1920, 1080)
# The picture the tool captures follows the new window size within a frame
# or two; give it this long before the run starts.
FIX_SETTLE_SECONDS = 3.0
# A window sized by hand can be a pixel or two off.
TOLERANCE = 2
# One notice is enough while the batch's children and the scheduler's
# retries each start on the same window.
NOTIFY_GAP_SECONDS = 600.0

_last_notified = {"at": 0.0}
# A resize that failed is not tried again for each child of the same batch.
_last_failed_fix = {"at": 0.0}
# The last resize a run made: what to put back when that run ends.
_to_restore: dict = {}
_restore_ids = itertools.count(1)

# The size the player last set with 首页「游戏视窗大小」「调整」; a PC setting,
# shared by every game account.
SAVED_SIZE_FILE = (test_run.scratch() if test_run.active() else PROJECT_ROOT) / "configs" / "game_window_size.json"


def saved_size() -> tuple[int, int] | None:
    """The size last set with 「调整」, None when none was (or the file is broken)."""
    try:
        saved = read_json_file(SAVED_SIZE_FILE)
        width, height = (int(value) for value in saved["size"])
    except (OSError, ValueError, TypeError, KeyError):
        return None
    return (width, height) if supported(width, height) else None


def remember_size(size: tuple[int, int]) -> None:
    """Keep ``size`` for the next game window and the next tool start."""
    width, height = int(size[0]), int(size[1])
    if not supported(width, height) or saved_size() == (width, height):
        return
    try:
        SAVED_SIZE_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(SAVED_SIZE_FILE, json.dumps({"size": [width, height]}))
    except OSError:
        pass


class SavedSizeWatch:
    """When to set a game window to the saved size: once per window, after it
    has been open ``SETTLE_SECONDS`` (the game sets its own size while it
    starts) and kept one size ``STEADY_SECONDS``, and only while nothing runs.

    Once a window has had its turn it is left alone, so a size the player
    sets by hand afterwards stays.
    """

    SETTLE_SECONDS = 10.0
    STEADY_SECONDS = 3.0

    def __init__(self):
        self._hwnd = 0
        self._seen_at = 0.0
        self._size: tuple[int, int] | None = None
        self._size_at = 0.0
        self._done_hwnd = 0

    def done(self, hwnd: int) -> None:
        """This window has had its turn (set by hand or by the watch)."""
        self._done_hwnd = int(hwnd or 0)

    def due(
        self,
        hwnd: int,
        size: tuple[int, int] | None,
        saved: tuple[int, int] | None,
        idle: bool,
        now: float,
        fullscreen: bool = False,
    ) -> bool:
        hwnd = int(hwnd or 0)
        if not hwnd or size is None:
            self._hwnd = 0
            return False
        if hwnd != self._hwnd:
            self._hwnd, self._seen_at = hwnd, now
            self._size, self._size_at = size, now
        elif size != self._size:
            self._size, self._size_at = size, now
        if hwnd == self._done_hwnd or saved is None:
            return False
        if now - self._seen_at < self.SETTLE_SECONDS or now - self._size_at < self.STEADY_SECONDS:
            return False
        if (
            abs(size[0] - saved[0]) <= TOLERANCE and abs(size[1] - saved[1]) <= TOLERANCE
        ):
            # Already the saved size: nothing to do for this window.
            self._done_hwnd = hwnd
            return False
        if fullscreen:
            self._done_hwnd = hwnd
            return False
        return idle


def supported(width: int, height: int) -> bool:
    return any(
        abs(int(width) - w) <= TOLERANCE and abs(int(height) - h) <= TOLERANCE
        for w, h in SUPPORTED_SIZES
    )


def current_size(executor) -> tuple[int, int] | None:
    """The game's client size, None while no game window is known."""
    manager = getattr(executor, "device_manager", None)
    # The captured picture's size first: what every recognition works on
    # (ok's own 16:9 check reads the same).
    method = getattr(manager, "capture_method", None)
    try:
        connected = method is not None and (
            not hasattr(method, "connected") or method.connected()
        )
    except Exception:
        connected = False
    if connected:
        width = int(getattr(method, "width", 0) or 0)
        height = int(getattr(method, "height", 0) or 0)
        if width > 0 and height > 0:
            return width, height
    window = getattr(manager, "hwnd_window", None)
    if window is None:
        window = getattr(getattr(executor, "interaction", None), "hwnd_window", None)
    if window is None or not getattr(window, "exists", True):
        return None
    width = int(getattr(window, "width", 0) or 0)
    height = int(getattr(window, "height", 0) or 0)
    if width <= 0 or height <= 0:
        from yes_nk.utils.window_1080p import get_window_client_size
        return get_window_client_size(int(getattr(window, "hwnd", 0) or 0))
    return width, height


def unsupported_size(executor) -> tuple[int, int] | None:
    """The game's size when it is one the tool does not support, else None."""
    size = current_size(executor)
    if size is None or supported(*size):
        return None
    return size


def stream_hint(size: tuple[int, int]) -> str:
    """For a game that is not 16:9: a stream to a tablet or phone turns the
    PC screen into that device's shape, and the game with it (player v0.4.26
    2026-12-02: Sunshine 基地版 to an iPad, game 1296×972 = 4:3, then 跑商's
    shop back did nothing).  "" for a 16:9 size."""
    width, height = size
    if not width or not height or abs(width / height - 16 / 9) <= 0.02:
        return ""
    return (
        "画面不是 16:9：如果正在用 Sunshine、Moonlight 之类串流到 iPad 或手机，"
        "串流会把电脑屏幕改成那台设备的比例，请在串流软件里把分辨率设成 16:9"
        "（例如 1920×1080），或结束串流后再跑。"
    )


def message(size: tuple[int, int], reason: str = "") -> str:
    head = (
        f"游戏画面是 {size[0]}×{size[1]}，不是 1280×720、1600×900、1920×1080、2560×1440、3840×2160，"
        "很容易认不准、卡住，任务很可能失败。"
    ) + stream_hint(size)
    if "窗口模式" in reason:
        return f"{head}没能自动调成 1920×1080：{reason}这次照常执行。"
    why = f"没能自动调成 1920×1080（{reason}）。" if reason else ""
    return (
        f"{head}{why}建议把游戏改成全屏，或在首页「游戏视窗大小」"
        "按「调整」。这次照常执行。"
    )


def fixed_message(size: tuple[int, int], covers_screen: bool = False) -> str:
    text = (
        f"游戏画面原本是 {size[0]}×{size[1]}，这个大小容易认不准，"
        "已自动调成 1920×1080"
    )
    if covers_screen:
        text += "（屏幕放不下带标题栏的 1920×1080 窗口，跑的时候会铺满屏幕）"
    return text + "，跑完会改回原来的窗口。"


def restored_message() -> str:
    return "跑完了，游戏窗口已改回原来的大小。"


def _hwnd(executor) -> int:
    for owner in (getattr(executor, "device_manager", None), getattr(executor, "interaction", None)):
        window = getattr(owner, "hwnd_window", None)
        hwnd = getattr(window, "top_hwnd", None) or getattr(window, "hwnd", None)
        if hwnd:
            return int(hwnd)
    return 0


def resize_to_fix(executor, target: tuple[int, int] = FIX_SIZE, fit_screen: bool = False) -> str:
    from yes_nk.utils import window_1080p

    hwnd = _hwnd(executor)
    if not hwnd:
        return "没有连接游戏"
    try:
        import win32gui
        import win32process

        entry = dict(hwnd=hwnd, owner=win32process.GetWindowThreadProcessId(hwnd),
                     style=win32gui.GetWindowLong(hwnd, -16),
                     placement=win32gui.GetWindowPlacement(hwnd),
                     rect=win32gui.GetWindowRect(hwnd), id=next(_restore_ids),
                     borderless=bool(fit_screen or target[0] >= 1920))
        if not window_1080p.resize_client_to_16_9(hwnd, *target):
            put_back(entry)
            return "调整游戏窗口失败"
        if not _to_restore:
            _to_restore.update(entry)
        return ""
    except Exception as exc:
        return str(exc) or type(exc).__name__


def clone_window_off_screen(executor) -> bool:
    from yes_nk.utils.desktop_clone import in_clone

    try:
        if not in_clone():
            return False
        import win32api
        import win32gui

        hwnd = _hwnd(executor)
        monitor = win32api.GetMonitorInfo(win32api.MonitorFromWindow(hwnd, 2))["Monitor"]
        x, y, right, bottom = win32gui.GetWindowRect(hwnd)
        return x < monitor[0] or y < monitor[1] or right > monitor[2] or bottom > monitor[3]
    except Exception:
        return False


def cover_clone_screen(executor) -> str:
    """Lay the game window over the clone's screen for the run; "" when done.

    Never Alt+Enter: that changes the game's own 画面模式, which stays after
    the run (player 2026-12-05)."""
    size = current_size(executor)
    if size is None or not supported(*size):
        return "读不到游戏画面大小"
    target = next(
        ((w, h) for w, h in SUPPORTED_SIZES if abs(size[0] - w) <= TOLERANCE and abs(size[1] - h) <= TOLERANCE),
        FIX_SIZE,
    )
    return resize_to_fix(executor, target, fit_screen=True)


def clone_cover_message() -> str:
    return (
        "桌面分身的画面放不下带标题栏的游戏窗口，跑的时候先让游戏铺满分身画面，"
        "跑完会改回原来的窗口（不会改游戏的画面模式）。"
    )


def put_back(entry: dict) -> str:
    try:
        import win32gui
        import win32process

        hwnd = entry["hwnd"]
        if win32process.GetWindowThreadProcessId(hwnd) != entry["owner"]:
            return "游戏窗口已更换"
        win32gui.SetWindowLong(hwnd, -16, entry["style"])
        x, y, right, bottom = entry["rect"]
        win32gui.SetWindowPos(hwnd, 0, x, y, right - x, bottom - y, 0x34)
        win32gui.SetWindowPlacement(hwnd, entry["placement"])
        return ""
    except Exception as exc:
        return str(exc) or type(exc).__name__


def _refresh_capture(executor) -> None:
    """The capture's size only follows the window on a new frame; nothing
    else captures before the run starts (audit #65: a resize that took was
    reported as failed and not tried again for ten minutes)."""
    method = getattr(getattr(executor, "device_manager", None), "capture_method", None)
    get_frame = getattr(method, "get_frame", None)
    if callable(get_frame):
        try:
            get_frame()
        except Exception:
            pass


def _wait_for_supported(executor, sleep, monotonic) -> bool:
    deadline = monotonic() + FIX_SETTLE_SECONDS
    while True:
        _refresh_capture(executor)
        size = current_size(executor)
        if size is not None and supported(*size):
            return True
        if monotonic() >= deadline:
            return False
        sleep(0.2)


def should_notify(now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    if _last_notified["at"] and now - _last_notified["at"] < NOTIFY_GAP_SECONDS:
        return False
    _last_notified["at"] = now
    return True


NOTICE_KEY = "画面大小提醒"


def fix_or_warn(
    task,
    *,
    resize=None,
    off_screen=None,
    cover=None,
    sleep=time.sleep,
    monotonic=time.monotonic,
) -> bool:
    """Before a run: set an untested game size to 1920x1080, else tell the user.

    True when the game is still at an untested size; the run goes on either way.
    """
    executor = getattr(task, "executor", None)
    size = unsupported_size(executor)
    if size is None:
        if (off_screen or clone_window_off_screen)(executor):
            why = (cover or cover_clone_screen)(executor)
            if not why:
                task.info_set(NOTICE_KEY, clone_cover_message())
                task.log_info(clone_cover_message())
            else:
                task.log_info(f"桌面分身里的游戏窗口没能铺满分身画面：{why}")
        return False
    now = monotonic()
    if _last_failed_fix["at"] and now - _last_failed_fix["at"] < NOTIFY_GAP_SECONDS:
        reason = _last_failed_fix.get("reason", "")
    else:
        reason = (resize or resize_to_fix)(executor)
    if not reason:
        if _wait_for_supported(executor, sleep, monotonic):
            text = fixed_message(size, bool(_to_restore.get("borderless")))
            task.info_set(NOTICE_KEY, text)
            task.log_info(text, notify=True)
            return False
        after = current_size(executor)
        reason = f"调整后画面是 {after[0]}×{after[1]}" if after else "调整后读不到画面大小"
    if not _last_failed_fix["at"] or now - _last_failed_fix["at"] >= NOTIFY_GAP_SECONDS:
        _last_failed_fix.update(at=now, reason=reason)
    text = message(size, reason)
    task.info_set(NOTICE_KEY, text)
    task.log_warning(text, notify=should_notify())
    return True


# Runs going on inside ``fixed_for_run``: while one does, a size the window
# drifts to is set back (``keep_fixed``).
_in_run = {"depth": 0}
# A drift is set back at most this often: a game that keeps jumping back is
# not resized on every frame.
REFIX_GAP_SECONDS = 20.0
_last_refix = {"at": float("-inf")}


def drifted_message(size: tuple[int, int]) -> str:
    return (
        f"跑到一半游戏窗口变成了 {size[0]}×{size[1]}（游戏会自己套回它设定里的分辨率），"
        "已重新调成 1920×1080，跑完照样改回原来的窗口。"
    )


def keep_fixed(task, *, resize=None, sleep=time.sleep, monotonic=time.monotonic) -> bool:
    """During a run: the game window is at an untested size again → 1920x1080 again."""
    if _in_run["depth"] <= 0:
        return False
    executor = getattr(task, "executor", None)
    size = unsupported_size(executor)
    if size is None:
        return False
    now = monotonic()
    if now - _last_refix["at"] < REFIX_GAP_SECONDS:
        return False
    if _last_failed_fix["at"] and now - _last_failed_fix["at"] < NOTIFY_GAP_SECONDS:
        return False
    _last_refix["at"] = now
    before_run = dict(_to_restore)
    reason = (resize or resize_to_fix)(executor)
    # What the run's end gives back stays the window from before the run, not
    # the size the game jumped to; a run that started at a good size keeps it.
    _to_restore.clear()
    _to_restore.update(before_run)
    if not reason and _wait_for_supported(executor, sleep, monotonic):
        text = drifted_message(size)
        task.info_set(NOTICE_KEY, text)
        task.log_info(text)
        return True
    if not reason:
        after = current_size(executor)
        reason = f"调整后画面是 {after[0]}×{after[1]}" if after else "调整后读不到画面大小"
    _last_failed_fix.update(at=now, reason=reason)
    text = (
        f"跑到一半游戏窗口变成了 {size[0]}×{size[1]}，没能调回 1920×1080（{reason}），"
        "很容易认不准、卡住。这次照常执行。"
    )
    task.info_set(NOTICE_KEY, text)
    task.log_warning(text, notify=should_notify())
    return False


@contextlib.contextmanager
def fixed_for_run(task, *, restore=None, **fix_kwargs):
    """``fix_or_warn`` before the run; the window put back when the run ends.

    Only the run that resized puts it back: 一键日常's children find the
    size already fixed and leave it to the batch.  The run's end includes a
    Stop and an error.
    """
    before = _to_restore.get("id")
    fix_or_warn(task, **fix_kwargs)
    mine = _to_restore.get("id")
    owner = mine is not None and mine != before
    _in_run["depth"] += 1
    try:
        yield
    finally:
        _in_run["depth"] -= 1
        if owner and _to_restore.get("id") == mine:
            give_back_now(task, restore=restore)


def give_back_now(task, *, restore=None) -> None:
    """Put a run's resized window back now, e.g. before 做完关闭游戏 closes
    the game, so the game keeps the player's own size for its next start."""
    if not _to_restore:
        return
    entry = dict(_to_restore)
    _to_restore.clear()
    why = (restore or put_back)(entry)
    try:
        if not why:
            task.info_set(NOTICE_KEY, restored_message())
            task.log_info(restored_message())
        else:
            task.log_info(f"游戏窗口没有改回原来的大小：{why}")
    except Exception:
        pass
