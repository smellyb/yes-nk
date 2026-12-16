"""Suppress blocking update notices during scheduled runs."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

PATCH_MARKER = "_ok_nk_quiet_scheduled_open"


def scheduled() -> bool:
    try:
        from yes_nk.utils import scheduled_start
        return bool(scheduled_start.launched_by_schedule)
    except (ImportError, AttributeError):
        return False


def install() -> None:
    from ok.ui.qt.MainWindow import MainWindow

    if getattr(MainWindow, PATCH_MARKER, False):
        return

    def quiet(name: str):
        original = getattr(MainWindow, name, None)
        if not callable(original):
            return

        def call(self, *args, **kwargs):
            if scheduled():
                logger.info(f"scheduled start: {name} left out (nobody at the PC)")
                return None
            return original(self, *args, **kwargs)

        setattr(MainWindow, name, call)

    quiet("show_update_copyright")
    quiet("show_startup_version_change_notice")
    setattr(MainWindow, PATCH_MARKER, True)
