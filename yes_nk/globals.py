"""YES-NK 全局生命周期与主窗口 Shell 注入钩子（对齐 YES-BD2 src/globals.py）。"""

from __future__ import annotations

from typing import Any

try:
    from PySide6.QtCore import QObject
except ImportError:  # pragma: no cover - 无 PySide6 环境下仍可导入与单测

    class QObject:  # type: ignore[no-redef]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            _ = (args, kwargs)


class Globals(QObject):
    """由 ok-script `my_app` 配置挂载的全局生命周期宿主。"""

    def __init__(self, exit_event: Any = None) -> None:
        super().__init__()
        if exit_event is not None and hasattr(exit_event, "bind_stop"):
            exit_event.bind_stop(self)

    def stop(self) -> None:
        from yes_nk.gui.shell import autorun

        autorun.cancel_autorun()

    def on_show_main_window(self, main_window: Any) -> Any:
        from yes_nk.gui import shell

        return shell.install_shell(main_window)
