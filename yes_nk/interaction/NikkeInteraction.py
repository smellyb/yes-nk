"""YES-NK 自定义窗口交互实现（对齐 YES-BD2 BD2Interaction）。

关键设计：
- `_input_lock` (RLock) 串行化点击、滑动、滚轮与键鼠块操作，防止多线程 preview/task 交错干扰；
- 按运行环境区分桌面分身与主桌面按键维持时间（`CLONE_DOWN_SECONDS`/`DESKTOP_DOWN_SECONDS`），
  解决 RDP 低帧率采样下左键按下未抬起或过早还原光标导致的点击失效问题；
- `try ... finally` 保证 `click()` 与 `post_swipe()` 在异常或中途停止时必发 `WM_LBUTTONUP`。
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import sys
import threading
import time
from typing import Any, Callable, Iterator

CLONE_DOWN_SECONDS = 0.08
CLONE_AFTER_UP_SECONDS = 0.06
DESKTOP_DOWN_SECONDS = 0.05
DESKTOP_AFTER_UP_SECONDS = 0.025

WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
MK_LBUTTON = 0x0001
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
MK_RBUTTON = 0x0002
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
MK_MBUTTON = 0x0010
WM_MOUSEWHEEL = 0x020A
WHEEL_DELTA = 120
VK_ESCAPE = 0x1B
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
ESC_HOLD_SECONDS = 0.05

if sys.platform == "win32":
    class _WinKEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", ctypes.c_ushort),
            ("wScan", ctypes.c_ushort),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _WinMOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", ctypes.c_long),
            ("dy", ctypes.c_long),
            ("mouseData", ctypes.c_ulong),
            ("dwFlags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _WinHARDWAREINPUT(ctypes.Structure):
        _fields_ = [
            ("uMsg", ctypes.c_ulong),
            ("wParamL", ctypes.c_ushort),
            ("wParamH", ctypes.c_ushort),
        ]

    class _WinINPUTUnion(ctypes.Union):
        _fields_ = [
            ("mi", _WinMOUSEINPUT),
            ("ki", _WinKEYBDINPUT),
            ("hi", _WinHARDWAREINPUT),
        ]

    class _WinINPUT(ctypes.Structure):
        _fields_ = [
            ("type", ctypes.c_ulong),
            ("union", _WinINPUTUnion),
        ]
else:  # pragma: no cover
    _WinKEYBDINPUT = None  # type: ignore[assignment,misc]
    _WinINPUTUnion = None  # type: ignore[assignment,misc]
    _WinINPUT = None  # type: ignore[assignment,misc]

try:
    import win32api
    import win32con
    import win32gui
    from win32api import GetCursorPos, SetCursorPos
except Exception:  # pragma: no cover - 无 pywin32 环境兜底
    win32api = None  # type: ignore[assignment]
    win32con = None  # type: ignore[assignment]
    win32gui = None  # type: ignore[assignment]

    def GetCursorPos() -> tuple[int, int]:
        if sys.platform == "win32":
            try:
                pt = (ctypes.c_long * 2)()
                ctypes.windll.user32.GetCursorPos(pt)
                return int(pt[0]), int(pt[1])
            except Exception:
                pass
        return 0, 0

    def SetCursorPos(pos: tuple[int, int]) -> None:
        if sys.platform == "win32":
            try:
                ctypes.windll.user32.SetCursorPos(int(pos[0]), int(pos[1]))
            except Exception:
                pass


try:
    from ok.device.intercation import INPUT, MOUSEINPUT, PostMessageInteraction, SendInput
    from ok.util.logger import Logger

    logger = Logger.get_logger(__name__)
except Exception:  # pragma: no cover - 无 ok-script 环境兜底
    logger = logging.getLogger(__name__)
    INPUT = None
    MOUSEINPUT = None
    SendInput = None

    class PostMessageInteraction:  # type: ignore[no-redef]
        def __init__(self, capture: Any = None, hwnd_window: Any = None, *args: Any, **kwargs: Any) -> None:
            _ = (args, kwargs)
            self.capture = capture
            self.hwnd_window = hwnd_window
            self.bg_mouse_pos = (0, 0)
            self._dynamic_target_hwnd = 0

        def try_activate(self) -> None:
            return None

        def post(self, msg: int, wparam: int, lparam: int) -> None:
            _ = (msg, wparam, lparam)

        def move(self, x: int, y: int, down_btn: int = 0) -> None:
            _ = (x, y, down_btn)

        def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: float = 3, settle_time: float = 0) -> None:
            _ = (x1, y1, x2, y2, duration, settle_time)

        def right_click(self, x: int = -1, y: int = -1, move_back: bool = False, name: str | None = None) -> None:
            _ = (x, y, move_back, name)

        def mouse_down(self, x: int = -1, y: int = -1, name: str | None = None, key: str = "left") -> None:
            _ = (x, y, name, key)

        def update_mouse_pos(self, x: int, y: int, activate: bool = True) -> None:
            _ = (x, y, activate)

        def mouse_up(self, key: str = "left") -> None:
            _ = key

        def send_key(self, key: str, down_time: float = 0.02, *args: Any, **kwargs: Any) -> None:
            _ = (key, down_time, args, kwargs)


def _in_clone() -> bool:
    """实时查询是否运行在桌面分身中（避免缓存阻碍测试或状态切换）。"""
    try:
        from yes_nk.utils.desktop_clone import in_clone

        return bool(in_clone())
    except Exception:
        return False


@contextlib.contextmanager
def _tool_pressing(*, borrow: bool = False) -> Iterator[None]:
    """标记工具正在操作鼠标/短暂抢前台，避免 takeover / mouse_guard 误判为玩家介入。"""
    try:
        from yes_nk.utils import mouse_guard
    except Exception:
        mouse_guard = None  # type: ignore[assignment]
    if mouse_guard is not None:
        mouse_guard.tool_pressing(True)
        if borrow:
            mouse_guard.borrow_start()
    try:
        yield
    finally:
        if mouse_guard is not None:
            if borrow:
                mouse_guard.borrow_stop()
            mouse_guard.tool_pressing(False)


def _makelong(low: int, high: int) -> int:
    if win32api is not None:
        return int(win32api.MAKELONG(int(low), int(high)))
    return ((int(high) & 0xFFFF) << 16) | (int(low) & 0xFFFF)


def _msg_const(win32_attr: str, fallback: int) -> int:
    if win32con is not None:
        return int(getattr(win32con, win32_attr, fallback))
    return fallback


class NikkeInteraction(PostMessageInteraction):
    """兼容桌面分身低帧率与主桌面后台点击的 Nikke 交互控制器。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.cursor_position: tuple[int, int] | None = None
        self._operating = False
        self._input_lock = threading.RLock()
        self.user32 = getattr(ctypes, "windll", None).user32 if sys.platform == "win32" else None
        self.kernel32 = getattr(ctypes, "windll", None).kernel32 if sys.platform == "win32" else None
        self._activate_required = True
        hwnd_window = getattr(self, "hwnd_window", None)
        monitors = getattr(hwnd_window, "visible_monitors", None)
        if isinstance(monitors, list) and self not in monitors:
            monitors.append(self)

    def on_visible(self, visible: bool) -> None:
        self._activate_required = not bool(visible)

    def scroll(self, x: int, y: int, scroll_amount: int) -> None:
        with self._input_lock:
            self.try_activate()
            logger.debug(f"scroll {x}, {y}, {scroll_amount}")

            hwnd_window = getattr(self, "hwnd_window", None)
            base_hwnd = getattr(hwnd_window, "top_hwnd", None) or getattr(hwnd_window, "hwnd", 0)
            if x > 0 and y > 0 and hwnd_window is not None:
                top_x, top_y = hwnd_window.get_top_window_cords(x, y)
                if win32gui is not None:
                    abs_x, abs_y = win32gui.ClientToScreen(base_hwnd, (int(top_x), int(top_y)))
                else:
                    abs_x, abs_y = int(top_x), int(top_y)
                self.bg_mouse_pos = (top_x, top_y)
                self._dynamic_target_hwnd = self._target_hwnd_at(abs_x, abs_y, base_hwnd)
                long_position = _makelong(abs_x, abs_y)
            else:
                self._dynamic_target_hwnd = base_hwnd
                long_position = 0

            wheel_delta = _msg_const("WHEEL_DELTA", WHEEL_DELTA)
            w_param = _makelong(0, wheel_delta * int(scroll_amount))
            self.post(_msg_const("WM_MOUSEWHEEL", WM_MOUSEWHEEL), w_param, long_position)

    def post_swipe(
        self,
        x1: int,
        y1: int,
        x2: int,
        y2: int,
        duration: float = 0.4,
        steps: int = 12,
    ) -> None:
        """按住左键滑动并确保异常时也能释放左键、还原鼠标指针。"""
        with self._input_lock, _tool_pressing():
            old = GetCursorPos()
            held: tuple[int, int] | None = None
            wm_move = _msg_const("WM_MOUSEMOVE", WM_MOUSEMOVE)
            wm_down = _msg_const("WM_LBUTTONDOWN", WM_LBUTTONDOWN)
            wm_up = _msg_const("WM_LBUTTONUP", WM_LBUTTONUP)
            mk_lbtn = _msg_const("MK_LBUTTON", MK_LBUTTON)
            step_count = max(1, int(steps))
            try:
                self.post(wm_move, 0, _makelong(x1, y1))
                SetCursorPos(self.capture.get_abs_cords(x1, y1))
                time.sleep(0.03)
                self.post(wm_down, mk_lbtn, _makelong(x1, y1))
                held = (x1, y1)
                time.sleep(0.05)
                for index in range(1, step_count + 1):
                    x = round(x1 + (x2 - x1) * index / step_count)
                    y = round(y1 + (y2 - y1) * index / step_count)
                    SetCursorPos(self.capture.get_abs_cords(x, y))
                    self.post(wm_move, mk_lbtn, _makelong(x, y))
                    held = (x, y)
                    time.sleep(max(0.0, duration) / step_count)
                time.sleep(0.05)
                self.post(wm_up, 0, _makelong(x2, y2))
                held = None
            finally:
                if held is not None:
                    try:
                        self.post(wm_up, 0, _makelong(*held))
                    except Exception as exc:
                        logger.warning(f"失败后放开左键也出错，游戏里左键可能还按着：{exc!r}")
                try:
                    time.sleep(0.03)
                except Exception:
                    pass
                try:
                    SetCursorPos(old)
                except Exception:
                    pass

    def _target_hwnd_at(self, abs_x: int, abs_y: int, fallback_hwnd: Any) -> Any:
        hwnds = getattr(getattr(self, "hwnd_window", None), "hwnds", []) or []
        for hwnd_info in hwnds:
            candidate = hwnd_info[0]
            if win32gui is not None and not win32gui.IsWindow(candidate):
                continue
            try:
                left = hwnd_info[4]
                top = hwnd_info[5]
                right = left + hwnd_info[2]
                bottom = top + hwnd_info[3]
                if left <= abs_x < right and top <= abs_y < bottom:
                    return candidate
            except Exception:
                continue
        return fallback_hwnd

    def click(
        self,
        x: int = -1,
        y: int = -1,
        move_back: bool = False,
        name: str | None = None,
        down_time: float = 0.01,
        move: bool = True,
        key: str = "left",
    ) -> None:
        _ = name
        with self._input_lock, _tool_pressing():
            self.try_activate()
            if x < 0:
                x, y = round(self.capture.width * 0.5), round(self.capture.height * 0.5)

            should_restore = move and move_back and not self._operating
            if move:
                if should_restore:
                    self.cursor_position = GetCursorPos()
                abs_x, abs_y = self.capture.get_abs_cords(x, y)
                SetCursorPos((abs_x, abs_y))
                time.sleep(0.025)

            if hasattr(self, "update_mouse_pos") and getattr(self, "hwnd_window", None) is not None:
                click_pos = self.update_mouse_pos(x, y, True)
                self.post(_msg_const("WM_MOUSEMOVE", WM_MOUSEMOVE), 0, click_pos)
                time.sleep(0.01)
            else:
                click_pos = _makelong(x, y)
            if key == "left":
                btn_down = _msg_const("WM_LBUTTONDOWN", WM_LBUTTONDOWN)
                btn_mk = _msg_const("MK_LBUTTON", MK_LBUTTON)
                btn_up = _msg_const("WM_LBUTTONUP", WM_LBUTTONUP)
            elif key == "middle":
                btn_down = _msg_const("WM_MBUTTONDOWN", WM_MBUTTONDOWN)
                btn_mk = _msg_const("MK_MBUTTON", MK_MBUTTON)
                btn_up = _msg_const("WM_MBUTTONUP", WM_MBUTTONUP)
            else:
                btn_down = _msg_const("WM_RBUTTONDOWN", WM_RBUTTONDOWN)
                btn_mk = _msg_const("MK_RBUTTON", MK_RBUTTON)
                btn_up = _msg_const("WM_RBUTTONUP", WM_RBUTTONUP)

            clone = _in_clone()
            self.post(btn_down, btn_mk, click_pos)
            try:
                hold = max(float(down_time), CLONE_DOWN_SECONDS if clone else DESKTOP_DOWN_SECONDS)
                time.sleep(hold)
            finally:
                self.post(btn_up, 0, click_pos)
            time.sleep(CLONE_AFTER_UP_SECONDS if clone else DESKTOP_AFTER_UP_SECONDS)

            if should_restore and not clone:
                self._restore_cursor()

    def operate(
        self,
        fun: Callable[[], Any],
        block: bool = False,
        restore_cursor: bool = True,
    ) -> Any:
        with self._input_lock:
            result = None
            is_outer_operate = False
            if not self._operating:
                self.cursor_position = GetCursorPos()
                self._operating = True
                is_outer_operate = True

            if block:
                self.block_input()
            try:
                result = fun()
            except Exception as exc:
                logger.error("operate exception", exc)
                raise
            finally:
                if is_outer_operate:
                    self._operating = False
                    if restore_cursor:
                        self._restore_cursor()
                if block:
                    self.unblock_input()
            return result

    def wait_until_idle(self, timeout: float = 2.0) -> bool:
        """等待当前键鼠操作释放交互锁。"""
        acquired = self._input_lock.acquire(timeout=max(0.0, float(timeout)))
        if acquired:
            self._input_lock.release()
        return acquired

    def move(self, x: int, y: int, down_btn: int = 0) -> Any:
        with self._input_lock:
            return super().move(x, y, down_btn=down_btn)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: float = 3, settle_time: float = 0) -> Any:
        with self._input_lock:
            return super().swipe(
                x1,
                y1,
                x2,
                y2,
                duration=duration,
                settle_time=settle_time,
            )

    def right_click(self, x: int = -1, y: int = -1, move_back: bool = False, name: str | None = None) -> Any:
        with self._input_lock:
            return super().right_click(x, y, move_back=move_back, name=name)

    def mouse_down(self, x: int = -1, y: int = -1, name: str | None = None, key: str = "left") -> Any:
        with self._input_lock:
            return super().mouse_down(x, y, name=name, key=key)

    def update_mouse_pos(self, x: int, y: int, activate: bool = True) -> Any:
        with self._input_lock:
            return super().update_mouse_pos(x, y, activate=activate)

    def mouse_up(self, key: str = "left") -> Any:
        with self._input_lock:
            return super().mouse_up(key=key)

    def _restore_cursor(self) -> None:
        if _in_clone() or self.cursor_position is None:
            return
        with _tool_pressing():
            time.sleep(0.025)
            try:
                SetCursorPos(self.cursor_position)
            except Exception as exc:
                logger.error("restore cursor exception", exc)

    def block_input(self) -> None:
        if self.user32 is not None:
            try:
                self.user32.BlockInput(True)
            except Exception:
                pass

    def unblock_input(self) -> None:
        if self.user32 is not None:
            try:
                self.user32.BlockInput(False)
            except Exception:
                pass

    def move_mouse_relative(self, dx: int, dy: int) -> None:
        if INPUT is None or MOUSEINPUT is None or SendInput is None:
            return
        with self._input_lock:
            mi = MOUSEINPUT(dx, dy, 0, 1, 0, None)
            inp = INPUT(0, mi)
            SendInput(1, ctypes.pointer(inp), ctypes.sizeof(INPUT))

    def _live_game_hwnds(self) -> tuple[int, int, int]:
        """返回 (target_hwnd, top_hwnd, base_hwnd)；非 Win32 实窗或无头/mock 返回 (0, 0, 0)。"""
        if sys.platform != "win32" or self.user32 is None:
            return (0, 0, 0)
        hwnd_window = getattr(self, "hwnd_window", None)
        if hwnd_window is None:
            return (0, 0, 0)
        top_hwnd = int(getattr(hwnd_window, "top_hwnd", 0) or 0)
        base_hwnd = int(getattr(hwnd_window, "hwnd", 0) or 0)
        target_hwnd = top_hwnd or base_hwnd
        if target_hwnd <= 0:
            return (0, 0, 0)
        try:
            if not self.user32.IsWindow(target_hwnd):
                return (0, 0, 0)
        except Exception:
            return (0, 0, 0)
        return (target_hwnd, top_hwnd, base_hwnd)

    def _live_foreground_hwnd(self) -> int:
        """若存在真实 Win32 游戏窗口且当前已在前台，返回前景 hwnd，否则返回 0。"""
        target_hwnd, top_hwnd, base_hwnd = self._live_game_hwnds()
        if target_hwnd <= 0:
            return 0
        try:
            fg = int(self.user32.GetForegroundWindow() or 0)
            if fg <= 0 or (fg != top_hwnd and fg != base_hwnd and fg != target_hwnd):
                return 0
        except Exception:
            return 0
        return fg

    def _force_foreground(self, hwnd: int) -> bool:
        """对齐 MaaNikke esc 的 AttachThreadInput 挂载法强拉前台（仅最小化时 SW_RESTORE）。"""
        if sys.platform != "win32" or self.user32 is None or hwnd <= 0:
            return False
        try:
            if not self.user32.IsWindow(hwnd):
                return False
            fg = int(self.user32.GetForegroundWindow() or 0)
            if fg == hwnd:
                return True

            kernel32 = getattr(self, "kernel32", None)
            cur_tid = int(kernel32.GetCurrentThreadId() or 0) if kernel32 is not None else 0
            fg_tid = int(self.user32.GetWindowThreadProcessId(fg, None) or 0) if fg > 0 else 0
            tgt_tid = int(self.user32.GetWindowThreadProcessId(hwnd, None) or 0)

            attached_tids: list[int] = []
            try:
                if cur_tid > 0:
                    for tid in (fg_tid, tgt_tid):
                        if tid > 0 and tid != cur_tid and tid not in attached_tids:
                            if self.user32.AttachThreadInput(cur_tid, tid, True):
                                attached_tids.append(tid)

                if self.user32.IsIconic(hwnd):
                    # 仅最小化时才还原；最大化窗口调 SW_RESTORE 会取消最大化
                    self.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                self.user32.BringWindowToTop(hwnd)
                self.user32.SetForegroundWindow(hwnd)
                self.user32.SetFocus(hwnd)
            finally:
                for tid in reversed(attached_tids):
                    try:
                        self.user32.AttachThreadInput(cur_tid, tid, False)
                    except Exception:
                        pass

            now_fg = int(self.user32.GetForegroundWindow() or 0)
            return now_fg == hwnd
        except Exception:
            return False

    def _send_keyboard_input(self, vk: int, down_time: float = ESC_HOLD_SECONDS) -> bool:
        """通过 Win32 SendInput 发送带硬件扫描码的真实键盘按下与抬起。"""
        if sys.platform != "win32" or self.user32 is None or _WinINPUT is None or _WinKEYBDINPUT is None:
            return False
        scan = int(self.user32.MapVirtualKeyW(int(vk), 0) or 0)
        down_inp = _WinINPUT()
        down_inp.type = INPUT_KEYBOARD
        down_inp.union.ki = _WinKEYBDINPUT(int(vk), scan, 0, 0, 0)
        up_inp = _WinINPUT()
        up_inp.type = INPUT_KEYBOARD
        up_inp.union.ki = _WinKEYBDINPUT(int(vk), scan, KEYEVENTF_KEYUP, 0, 0)
        sent_down = self.user32.SendInput(1, ctypes.byref(down_inp), ctypes.sizeof(_WinINPUT))
        if not sent_down:
            return False
        try:
            time.sleep(max(0.01, float(down_time)))
        finally:
            self.user32.SendInput(1, ctypes.byref(up_inp), ctypes.sizeof(_WinINPUT))
        return True

    def send_seize_key(self, vk: int, down_time: float = ESC_HOLD_SECONDS) -> bool:
        """对齐 MaaNikke Seize 通道：瞬时拉游戏到前台 -> SendInput 真按键 -> 切回原前台窗口。"""
        with self._input_lock, _tool_pressing(borrow=True):
            target_hwnd, top_hwnd, base_hwnd = self._live_game_hwnds()
            if target_hwnd <= 0:
                return False

            prev_fg = int(self.user32.GetForegroundWindow() or 0)
            game_hwnds = {h for h in (target_hwnd, top_hwnd, base_hwnd) if h > 0}
            switched = prev_fg not in game_hwnds

            if switched:
                if not self._force_foreground(target_hwnd):
                    now_fg = int(self.user32.GetForegroundWindow() or 0)
                    if now_fg not in game_hwnds:
                        return False
                time.sleep(0.03)

            try:
                sent = self._send_keyboard_input(int(vk), down_time=down_time)
                if switched and sent:
                    time.sleep(0.02)
                return bool(sent)
            finally:
                if switched and prev_fg > 0 and prev_fg not in game_hwnds:
                    self._force_foreground(prev_fg)

    def send_foreground_key(self, vk: int, down_time: float = ESC_HOLD_SECONDS) -> bool:
        """向真实游戏窗口发送 SendInput 按键（支持后台瞬时抢前台发键后还原）。"""
        return self.send_seize_key(int(vk), down_time=down_time)

    def send_foreground_esc(self, down_time: float = ESC_HOLD_SECONDS) -> bool:
        """向真实游戏窗口发送带扫描码的真实 ESC（后台时瞬时切换前台，发完即切回原窗口）。"""
        with _tool_pressing(borrow=True):
            return self.send_seize_key(VK_ESCAPE, down_time=down_time)

    def send_key(self, key: str, down_time: float = 0.02, *args: Any, **kwargs: Any) -> Any:
        """国服 NIKKE 会忽略 PostMessage ESC；实机环境统一走瞬时前台 Seize(SendInput) ESC，无头/mock 保留父类行为。"""
        if str(key).strip().upper() in ("ESC", "ESCAPE"):
            if self.send_foreground_esc(down_time=max(ESC_HOLD_SECONDS, float(down_time))):
                return None
        parent_send = getattr(super(), "send_key", None)
        if callable(parent_send):
            return parent_send(key, down_time, *args, **kwargs)
        return None

    def try_activate(self) -> None:
        if self._activate_required:
            hwnd_window = getattr(self, "hwnd_window", None)
            if hwnd_window is not None and not hwnd_window.is_foreground():
                super().try_activate()
            self._activate_required = False
