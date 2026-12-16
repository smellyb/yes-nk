"""YES-NK 全局生命周期与主窗口 Shell 注入钩子（对齐 YES-BD2 src/globals.py）。"""

from __future__ import annotations

import logging
from typing import Any

try:
    from PySide6.QtCore import QObject
except ImportError:  # pragma: no cover - 无 PySide6 环境下仍可导入与单测

    class QObject:  # type: ignore[no-redef]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            _ = (args, kwargs)

logger = logging.getLogger(__name__)


class Globals(QObject):
    """由 ok-script `my_app` 配置挂载的全局生命周期宿主。"""

    def __init__(self, exit_event: Any = None) -> None:
        super().__init__()
        if exit_event is not None and hasattr(exit_event, "bind_stop"):
            exit_event.bind_stop(self)

    def stop(self) -> None:
        try:
            from yes_nk.gui.shell import autorun

            autorun.cancel_autorun()
        except Exception as exc:
            logger.debug("globals stop cancel_autorun skipped: %s", exc)
        try:
            from yes_nk.utils import game_sound

            game_sound.restore()
        except Exception as exc:
            logger.debug("globals stop game_sound.restore skipped: %s", exc)

    def on_show_main_window(self, main_window: Any) -> Any:
        try:
            from yes_nk.gui.quest_theme import apply_app_font

            apply_app_font()
        except Exception as exc:
            logger.debug("apply_app_font skipped: %s", exc)

        try:
            from yes_nk.tasks import problem_report

            problem_report.install_log_ring()
        except Exception as exc:
            logger.warning("install_log_ring failed: %s", exc)

        try:
            from yes_nk.tasks import run_history

            run_history.install_run_history_recorder()
        except Exception as exc:
            logger.warning("install_run_history_recorder failed: %s", exc)

        try:
            from yes_nk.tasks import takeover

            takeover.install_takeover_monitor()
        except Exception as exc:
            logger.warning("install_takeover_monitor failed: %s", exc)

        try:
            from yes_nk.utils import game_sound

            game_sound.restore_left_over()
        except Exception as exc:
            logger.warning("game_sound.restore_left_over failed: %s", exc)

        shell_result = None
        try:
            from yes_nk.gui import shell

            shell_result = shell.install_shell(main_window)
        except Exception as exc:
            logger.warning("install_shell failed: %s", exc)

        try:
            from yes_nk.compat import taskbar_icon

            taskbar_icon.apply_to_main_window(main_window)
        except Exception as exc:
            logger.warning("taskbar_icon.apply_to_main_window failed: %s", exc)

        return shell_result
