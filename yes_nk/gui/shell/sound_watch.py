"""Keep the NIKKE mixer session in sync with the active task."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from yes_nk.gui.shell import data
from yes_nk.gui.shell.safe import guarded
from yes_nk.utils import game_sound

CHECK_MS = 1000


def start(shell) -> QTimer:
    game_sound.restore_left_over()
    timer = QTimer(shell)
    timer.timeout.connect(guarded("game sound", tick))
    timer.start(CHECK_MS)
    app = QApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(guarded("game sound restore", game_sound.restore))
    return timer


def tick() -> None:
    task = data.current_task()
    onetime = data.onetime_tasks()
    # A run waiting for the login (the tool opened the game, or reopened it
    # after 闪退) is running too: the login screen's music stays off.
    running = (task is not None and task in onetime) or any(
        getattr(each, "_start_after_login", False) for each in onetime
    )
    manager = getattr(data.og(), "device_manager", None)
    window = getattr(manager, "hwnd_window", None)
    hwnd = int(getattr(window, "hwnd", 0) or getattr(window, "top_hwnd", 0) or 0) if window is not None else 0
    game_sound.follow(running, game_sound.pid_of(hwnd))
    if window is not None and hasattr(window, "to_handle_mute"):
        # ok-script's own 「后台静音」 would unmute a game in front every 2 s.
        window.to_handle_mute = not game_sound.holding()
