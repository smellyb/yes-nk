"""Whether the game runs on this Windows session.

Used to tell a game that closed by itself (闪退) from a page the tool could
not read, to open the game before a run when it is closed, and to close it
after a clean 一键日常 when the player asked for that.
"""

from __future__ import annotations

import ctypes
import os

from yes_nk.game_path import DEFAULT_GAME_EXES
from yes_nk.utils import test_run

CLOSE_WAIT_SECONDS = 15.0


def _game_processes(exes=DEFAULT_GAME_EXES) -> list | None:
    """The game's processes on this Windows session; None when it cannot tell."""
    try:
        import psutil
    except ImportError:
        return None
    try:
        session_of = ctypes.windll.kernel32.ProcessIdToSessionId
    except AttributeError:
        session_of = None
    names = {name.lower() for name in exes}
    own = ctypes.c_ulong(0)
    known = session_of and session_of(os.getpid(), ctypes.byref(own))
    found = []
    unread = []
    for process in psutil.process_iter(["pid", "name"]):
        if (process.info.get("name") or "").lower() not in names:
            continue
        session = ctypes.c_ulong(0)
        if known and session_of(process.info["pid"], ctypes.byref(session)):
            if session.value == own.value:
                found.append(process)
        else:
            unread.append(process)
    if not unread:
        return found
    shown = _pids_with_windows()
    if shown is None:
        return found or None
    found.extend(process for process in unread if process.pid in shown)
    # No window here (yet): maybe this session's game still opening.
    return found or None


def _pids_with_windows() -> set[int] | None:
    """Processes owning a visible top-level window on this desktop; None when
    it cannot tell."""
    try:
        import win32gui
        import win32process
    except ImportError:
        return None
    pids: set[int] = set()

    def visit(hwnd, _):
        if win32gui.IsWindowVisible(hwnd):
            pids.add(win32process.GetWindowThreadProcessId(hwnd)[1])

    try:
        win32gui.EnumWindows(visit, None)
    except Exception:
        return None
    return pids


TOKEN_QUERY = 0x0008
TOKEN_ELEVATION = 20  # TOKEN_INFORMATION_CLASS.TokenElevation
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

GAME_ABOVE_TOOL_MESSAGE = (
    "游戏是用管理员身份打开的，YES-NK 这次没有管理员权限，点不到游戏、也调不了游戏窗口。"
    "请关掉 YES-NK 再打开（Windows 问要不要允许时按「是」），或者先关掉游戏，让 YES-NK 来打开"
)


def _tool_is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return True  # not Windows: nothing to compare


def _process_elevated(pid: int) -> bool | None:
    """The process runs as Administrator; None when Windows will not say."""
    try:
        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
    except AttributeError:
        return None
    kernel32.OpenProcess.restype = ctypes.c_void_p
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    token = ctypes.c_void_p()
    try:
        if not advapi32.OpenProcessToken(ctypes.c_void_p(handle), TOKEN_QUERY, ctypes.byref(token)):
            return None
        try:
            elevated = ctypes.c_ulong(0)
            size = ctypes.c_ulong(0)
            if not advapi32.GetTokenInformation(
                token, TOKEN_ELEVATION, ctypes.byref(elevated), ctypes.sizeof(elevated), ctypes.byref(size)
            ):
                return None
            return bool(elevated.value)
        finally:
            kernel32.CloseHandle(token)
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def game_above_tool() -> bool:
    """Only compare visible game windows on this desktop."""
    if _tool_is_admin():
        return False
    try:
        import psutil
    except ImportError:
        return False
    names = {name.lower() for name in DEFAULT_GAME_EXES}
    pids = []
    try:
        for process in psutil.process_iter(["pid", "name"]):
            if (process.info.get("name") or "").lower() in names:
                pids.append(process.info["pid"])
    except Exception:
        return False
    if not pids:
        return False
    shown = _pids_with_windows()
    if not shown:
        return False  # only a game on this desktop counts
    for pid in pids:
        if pid not in shown:
            continue
        # Only Windows' own answer counts (a game it will not say anything
        # about runs as before: a wrong refusal would block every start).
        if _process_elevated(pid):
            return True
    return False


_REAL_GAME_PROCESSES = _game_processes


def game_running() -> bool | None:
    """NIKKE runs on this Windows session (not only on a 桌面分身).

    None when it cannot tell (no psutil, not Windows).
    """
    found = _game_processes()
    return None if found is None else bool(found)


def game_opened() -> tuple[frozenset[int], float | None] | None:
    """Which game processes run on this Windows session, and since when.

    (pids, earliest start time as ``time.time()``); the time is None when
    Windows would not say.  None when it cannot tell at all (no psutil, not
    Windows).  The auto-login uses it to tell a game the player opened long
    ago from one still opening, and a new opening from the same game.
    """
    found = _game_processes()
    if found is None:
        return None
    pids = frozenset(process.pid for process in found)
    started = []
    for process in found:
        try:
            started.append(float(process.create_time()))
        except Exception:
            # Gone, or access refused: say "not known" rather than guess.
            return pids, None
    return pids, (min(started) if started else None)


def _press_alt_f4(pids: set[int]) -> int:
    """What Alt+F4 does (WM_SYSCOMMAND SC_CLOSE) to each visible game window;
    sent to the window, so it works without the focus and in a 桌面分身."""
    import win32con
    import win32gui
    import win32process

    pressed = []

    def visit(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        _thread, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid in pids:
            win32gui.PostMessage(hwnd, win32con.WM_SYSCOMMAND, win32con.SC_CLOSE, 0)
            pressed.append(hwnd)

    win32gui.EnumWindows(visit, None)
    return len(pressed)


def wegame_running() -> bool | None:
    found = _game_processes(("wegame.exe",))
    return None if found is None else bool(found)


def close_game(wait: float = CLOSE_WAIT_SECONDS, close_launcher: bool = False) -> bool:
    """Close NIKKE on this Windows session with Alt+F4; True once it is gone."""
    if _game_processes is _REAL_GAME_PROCESSES and test_run.active():
        return False
    found = _game_processes()
    if close_launcher and found is not None:
        launcher = _game_processes(("wegame.exe",))
        if launcher is None:
            return False
        found = found + launcher
    if not found:
        return found is not None
    import psutil

    pids = {process.pid for process in found}
    try:
        # 跑的时候静音: Windows remembers a mute for the game's next start.
        from yes_nk.utils import game_sound

        game_sound.before_close(pids)
    except Exception:
        pass
    if not _press_alt_f4(pids):
        return False
    _gone, alive = psutil.wait_procs(found, timeout=wait)
    return not alive
