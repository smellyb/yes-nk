"""Tray menu and minimize-to-tray controller."""

from __future__ import annotations

import logging
from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
from yes_nk.config import RESOURCE_ROOT
from yes_nk.gui.shell import actions

from yes_nk.gui.shell.safe import guarded
from yes_nk.gui.shell.widgets import t
from yes_nk.utils import tray_mode

logger = logging.getLogger(__name__)

# While the button is off the taskbar, look again this often: Windows puts
# every button back when Explorer restarts.
RECHECK_MS = 5000
TIP_TEXT = "YES-NK 缩到右下角的托盘了，点一下图标就能打开"


def _in_clone() -> bool:
    try:
        from yes_nk.utils.desktop_clone import in_clone

        return in_clone()
    except Exception:
        return False


class TrayMinimize(QObject):
    def __init__(
        self,
        window,
        hide_button=tray_mode.hide_taskbar_button,
        show_button=tray_mode.show_taskbar_button,
        enabled=tray_mode.enabled,
    ):
        super().__init__(window)
        self.window = window
        self._hide_button = hide_button
        self._show_button = show_button
        self._enabled = enabled
        self.button_hidden = False
        self.recheck = QTimer(self)
        self.recheck.setInterval(RECHECK_MS)
        self.recheck.timeout.connect(guarded("tray recheck", self.follow))
        window.installEventFilter(self)
        self._hook_tray()
        self._hide_icon_on_quit()

    # ---------------------------------------------------------------- icon

    def _hook_tray(self) -> None:
        tray = getattr(self.window, "tray", None)
        if tray is None:
            icon = QIcon(str(RESOURCE_ROOT / "assets" / "icon.ico"))
            if icon.isNull():
                icon = QIcon(str(RESOURCE_ROOT / "assets" / "icon.png"))
            tray = QSystemTrayIcon(icon, self.window)
            self.window.tray = tray
        tray.setToolTip("YES-NK")
        tray.activated.connect(guarded("tray click", self._clicked))
        tray.messageClicked.connect(guarded("tray message", self.open_window))
        self.menu = QMenu(self.window)
        for label, callback in (
            ("打开主窗口", self.open_window),
            ("暂停/继续", actions.toggle_pause),
            ("停止任务", actions.stop),
            ("退出 YES-NK", QApplication.quit),
        ):
            action = self.menu.addAction(t(label))
            action.triggered.connect(guarded(label, lambda checked=False, fn=callback: fn()))
        tray.setContextMenu(self.menu)
        if QSystemTrayIcon.isSystemTrayAvailable():
            tray.show()

    def _hide_icon_on_quit(self) -> None:
        """Take the icon off as the tool quits.

        ok-script's exit watchdog ends a slow shutdown with os._exit; the
        icon was then left behind as a ghost (2K 2026-12-09: os._exit without
        hiding leaves one, hiding on aboutToQuit first leaves none).
        """

        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(guarded("tray hide on quit", self.hide_icon))

    def hide_icon(self, *_signal_args) -> None:
        tray = getattr(self.window, "tray", None)
        if tray is not None:
            tray.hide()

    def _clicked(self, reason) -> None:
        # ok opens the window on a double-click itself.
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.open_window()

    def open_window(self, *_signal_args) -> None:
        window = self.window
        front = getattr(window, "bring_to_front", None)
        if callable(front):
            front()
        else:
            window.showNormal()
            window.raise_()
            window.activateWindow()

    # -------------------------------------------------------------- window

    def eventFilter(self, watched, event) -> bool:
        if watched is self.window and event.type() == QEvent.Type.WindowStateChange:
            # After Qt has finished minimising or restoring.
            QTimer.singleShot(0, guarded("tray follow", self.follow))
        return False

    def follow(self) -> None:
        """Taskbar button off while minimised with the setting on, back otherwise."""
        hwnd = self._hwnd()
        tray = getattr(self.window, "tray", None)
        want_hidden = bool(
            self.window.isMinimized()
            and tray is not None
            and tray.isVisible()
            and self._enabled()
            and not _in_clone()
        )
        if want_hidden:
            first = not self.button_hidden
            if self._hide_button(hwnd):
                self.button_hidden = True
                if first:
                    logger.info("window minimised to the tray")
                    self._tip_once()
            if not self.recheck.isActive():
                self.recheck.start()
            return
        self.recheck.stop()
        if self.button_hidden:
            self.button_hidden = False
            self._show_button(hwnd)
            logger.info("window back on the taskbar")

    def _hwnd(self) -> int:
        try:
            return int(self.window.winId())
        except Exception:
            return 0

    def _tip_once(self) -> None:
        """The first time only: say where the window went."""
        if tray_mode.tip_shown():
            return
        tray = getattr(self.window, "tray", None)
        if tray is None:
            return
        tray_mode.mark_tip_shown()
        tray.showMessage("YES-NK", t(TIP_TEXT))


_state: dict = {"tray": None}


def start(window) -> TrayMinimize | None:
    if _state["tray"] is not None:
        return _state["tray"]
    try:
        _state["tray"] = TrayMinimize(window)
        window.destroyed.connect(lambda *_: _state.update(tray=None))
        tray_mode.sync_viewer()
    except Exception as error:
        logger.error("tray: minimise to tray not set up: %s", error)
        return None
    return _state["tray"]


def apply_now() -> None:
    """The setting changed: follow it at once (a window already minimised too)."""
    tray = _state["tray"]
    if tray is not None:
        tray.follow()


def hide_icon() -> None:
    if _state["tray"] is not None:
        _state["tray"].hide_icon()
