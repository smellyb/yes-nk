"""Capture-excluded NIKKE task HUD. Native pixels are used only for hit testing."""
from __future__ import annotations

import logging
import time

from PySide6.QtCore import QObject, QPoint, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell import data, hotkeys, icons
from yes_nk.gui.shell.safe import guarded
from yes_nk.gui.shell.widgets import fmt_clock
from yes_nk.tasks import run_report
from yes_nk.utils import game_status_bar

logger = logging.getLogger(__name__)
TOP_RATIO = 0.075
CHECK_MS = 500
PIN = "pin"


def make_invisible_to_run(hwnd: int) -> bool:
    """Keep the window out of screenshots, out of the mouse's way and never
    focused.  False (and the bar stays hidden) when Windows refuses."""
    import sys

    if sys.platform != "win32":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_TRANSPARENT, WS_EX_LAYERED = 0x20, 0x80000
        WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80, 0x08000000
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        # Qt makes a frameless see-through window layered; layered +
        # WS_EX_TRANSPARENT lets the mouse through.  Not layered: no bar.
        # (Not Qt.WindowTransparentForInput: Qt would then refuse the
        # buttons' clicks too.)
        if not style & WS_EX_LAYERED:
            logger.warning(f"game status bar: not click-through (style {style:#x}); it stays hidden")
            return False
        user32.SetWindowLongW(
            hwnd, GWL_EXSTYLE, style | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        )
        WDA_EXCLUDEFROMCAPTURE = 0x11
        if not user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
            logger.warning(
                f"game status bar: Windows refused to keep it out of screenshots "
                f"(error {ctypes.GetLastError()}); it stays hidden"
            )
            return False
        return True
    except Exception as exc:
        logger.warning(f"game status bar: not set up ({exc}); it stays hidden")
        return False


def game_handles() -> set[int]:
    from yes_nk.tasks.takeover import game_window_handles
    handles = game_window_handles(data.executor())
    window = getattr(data.device_manager(), "hwnd_window", None)
    handles.update(getattr(window, field, 0) for field in ("hwnd", "top_hwnd"))
    return {int(h) for h in handles if h}


def game_area(hwnd: int) -> QRect | None:
    """The game's inside on screen, in Qt's units, when it is the window in
    front and not minimized; None otherwise."""
    return game_area_why(hwnd)[0]


def bar_spot_visible(hwnd: int) -> bool:
    """Check the strip before drawing over an unfocused game."""
    import win32gui

    left, top, right, bottom = win32gui.GetClientRect(hwnd)
    x0, y0 = win32gui.ClientToScreen(hwnd, (left, top))
    width, height = right - left, bottom - top
    y = y0 + round(height * TOP_RATIO) + max(4, round(height * 0.02))
    handles = game_handles() | {int(hwnd)}
    for share in (0.38, 0.5, 0.62):
        under = game_status_bar.window_at((x0 + round(width * share), y))
        root = win32gui.GetAncestor(under, 2) or under if under else 0
        if under not in handles and root not in handles:
            return False
    return True


def game_area_why(hwnd: int, covered_ok: bool = False, pinned: bool = False) -> tuple[QRect | None, str]:
    """``game_area`` and, when None, why (for the log).  ``covered_ok``: the
    game need not be the window in front, only in sight where the bar sits;
    ``pinned`` (置顶): not even that."""
    import win32gui

    if not hwnd or not win32gui.IsWindow(hwnd):
        return None, "no game window"
    if win32gui.IsIconic(hwnd):
        return None, "the game is minimised"
    front = win32gui.GetForegroundWindow()
    if not front:
        front = hwnd if covered_ok else 0  # no window in front for a moment (switching)
    if front and (game_status_bar.is_bar(front) or game_status_bar.is_bar(win32gui.GetAncestor(front, 2))):
        front = hwnd  # the bar itself in front (it never should be): still over the game
    in_front = bool(front) and (win32gui.GetAncestor(front, 2) in game_handles() or front in game_handles())
    if not in_front and covered_ok and not pinned and not bar_spot_visible(hwnd):
        return None, "another window covers the bar's spot on the game"
    if not in_front and not covered_ok:
        # another window (the tool too) is in front
        if not front:
            return None, "no window in front"
        try:
            title = win32gui.GetWindowText(front) or win32gui.GetClassName(front)
        except Exception:
            title = ""
        return None, f"another window is in front ({title!r})"
    left, top, right, bottom = win32gui.GetClientRect(hwnd)
    x, y = win32gui.ClientToScreen(hwnd, (left, top))
    area = native_to_qt(QRect(x, y, right - left, bottom - top))
    return area, "" if area is not None else "the game is on no screen"


def native_to_qt(rect: QRect) -> QRect | None:
    """Screen pixels -> Qt's units.  Qt 6 keeps each screen's top-left corner
    in pixels and scales only the inside by that screen's ratio."""
    centre = rect.center()
    for screen in QGuiApplication.screens():
        geometry = screen.geometry()
        ratio = screen.devicePixelRatio() or 1.0
        native = QRect(geometry.topLeft(), geometry.size() * ratio)
        if native.contains(centre):
            origin = geometry.topLeft()
            top_left = origin + (rect.topLeft() - origin) / ratio
            return QRect(QPoint(round(top_left.x()), round(top_left.y())), rect.size() / ratio)
    return None


def stage_text(task) -> str:
    info = getattr(task, "info", None)
    info = info if isinstance(info, dict) else {}
    return str(getattr(task, "_last_step_label", "") or info.get("当前阶段") or info.get("状态") or "")


class StatusBar(QWidget):
    pressed = Signal(str)

    def __init__(self, on_action=None):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint |
                         Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)
        self.resize(480, 54)
        self.hwnd = 0
        self.title = self.step = self.elapsed = ""
        self.paused = False
        self.pinned = game_status_bar.pinned()
        self.hover = None
        self.on_action = on_action
        self.pressed.connect(guarded("HUD action", self._action), Qt.QueuedConnection)
        self.mouse_timer = QTimer(self)
        self.mouse_timer.timeout.connect(guarded("HUD mouse", self._watch_mouse))
        theme.on_theme_changed(self, self.update)

    def prepare(self) -> bool:
        hwnd = int(self.winId())
        if self.hwnd == hwnd:
            return True
        if not make_invisible_to_run(hwnd):
            return False
        self.hwnd = hwnd
        return True

    def _action(self, action):
        if action == PIN:
            self.pinned = not self.pinned
            game_status_bar.set_pinned(self.pinned)
            self.update()
        elif self.on_action is not None:
            self.on_action(action)

    def _buttons(self):
        return {key: QRect(self.width() - 128 + index * 40, 9, 36, 36)
                for index, key in enumerate((hotkeys.PAUSE, hotkeys.STOP, PIN))}

    def _watch_mouse(self):
        if not self.hwnd or not self.isVisible():
            return
        import win32api
        import win32gui
        x, y = win32gui.ClientToScreen(self.hwnd, (0, 0))
        ratio = self.devicePixelRatioF()
        buttons = self._buttons()
        rects = [(x + round(r.left() * ratio), y + round(r.top() * ratio),
                  x + round((r.right() + 1) * ratio), y + round((r.bottom() + 1) * ratio))
                 for r in buttons.values()]
        game_status_bar.set_buttons(self.hwnd, rects, list(buttons))
        hover = game_status_bar.button_at(win32api.GetCursorPos())
        live = rects if hover else []
        if live != game_status_bar.live_rects(self.hwnd):
            game_status_bar.set_live(self.hwnd, live)
        if hover != self.hover:
            self.hover = hover
            self.update()

    def showEvent(self, event):
        super().showEvent(event)
        if self.hwnd:
            game_status_bar.register(self.hwnd)
            game_status_bar.set_press_handler(self.pressed.emit)
            self.mouse_timer.start(25)
            guarded("HUD initial mouse", self._watch_mouse)()

    def hideEvent(self, event):
        self.mouse_timer.stop()
        if self.hwnd:
            try:
                game_status_bar.set_live(self.hwnd, [])
            except Exception:
                pass
            game_status_bar.set_press_handler(None)
            game_status_bar.unregister(self.hwnd)
            self.hwnd = 0
        super().hideEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            for key, rect in self._buttons().items():
                if rect.contains(event.position().toPoint()):
                    self.pressed.emit(key)
                    event.accept()
                    return
        event.ignore()

    def place(self, area):
        dx, dy = game_status_bar.offset()
        width = min(area.width(), max(360, min(620, round(area.width() * 0.38))))
        x = min(max(0, (area.width() - width) // 2 + dx), area.width() - width)
        y = min(max(0, round(area.height() * TOP_RATIO) + dy), max(0, area.height() - 54))
        self.setGeometry(area.x() + x, area.y() + y, width, 54)

    def paintEvent(self, event):
        p = QPainter(self)
        try:
            p.setRenderHint(QPainter.Antialiasing)
            p.setPen(theme.color("line2"))
            p.setBrush(theme.color("card", 0.95))
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 26, 26)
            font = theme.body_font(self.font())
            font.setPixelSize(14)
            p.setFont(font)
            width = max(0, self.width() - 232)
            for text, top, ink in ((self.title, 6, "ink"), (self.step, 27, "ink3")):
                p.setPen(theme.color(ink))
                p.drawText(QRect(20, top, width, 20), Qt.AlignVCenter | Qt.AlignLeft,
                           p.fontMetrics().elidedText(text, Qt.ElideRight, width))
            p.setPen(theme.color("ink2"))
            p.drawText(QRect(self.width() - 210, 0, 78, 54), Qt.AlignCenter, self.elapsed)
            symbols = ("play" if self.paused else "pause", "square", "pin")
            for (key, rect), symbol in zip(self._buttons().items(), symbols):
                active = key == self.hover or (key == PIN and self.pinned)
                p.setPen(Qt.NoPen)
                p.setBrush(theme.color("accent_soft" if active else "inset"))
                p.drawEllipse(rect)
                icons.paint(p, QRectF(rect.adjusted(9, 9, -9, -9)), symbol,
                            theme.color("primary" if active else "ink"))
        finally:
            p.end()


class Watch(QObject):
    def __init__(self, shell, on_action=None):
        super().__init__(shell)
        self.bar = StatusBar(on_action)
        self.task = None
        self.started = 0.0
        self.timer = QTimer(self)
        self.timer.timeout.connect(guarded("HUD refresh", self.tick))
        self.timer.start(CHECK_MS)
        shell.destroyed.connect(self.stop)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.stop)

    def tick(self):
        bar = self.bar
        task = data.current_task() if data.busy() else None
        if task is not self.task:
            self.task, self.started = task, time.time()
        if task is None or not game_status_bar.show_enabled():
            bar.hide()
            return
        window = getattr(data.device_manager(), "hwnd_window", None)
        hwnd = getattr(window, "top_hwnd", None) or getattr(window, "hwnd", None)
        if not hwnd:
            bar.hide()
            return
        bar.pinned = game_status_bar.pinned()
        area, _ = game_area_why(hwnd, covered_ok=True, pinned=bar.pinned)
        if area is None or not bar.prepare():
            bar.hide()
            return
        report = run_report.active() or {}
        bar.paused = bool(getattr(task, "paused", False))
        bar.title = str(report.get("current") or getattr(task, "name", "NIKKE"))
        bar.step = "已暂停" if bar.paused else stage_text(task)
        bar.elapsed = fmt_clock(time.time() - (report.get("started") or self.started))
        bar.place(area)
        bar.show()
        bar.update()

    def stop(self, *_):
        try:
            self.timer.stop()
        except RuntimeError:
            pass
        if self.bar is not None:
            try:
                self.bar.close()
                self.bar.deleteLater()
            except RuntimeError:
                pass
            self.bar = None


def start(shell, on_action=None) -> Watch:
    return Watch(shell, on_action)
