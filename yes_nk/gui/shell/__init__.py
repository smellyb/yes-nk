"""YES-NK 单进程 Shell 注入与桌面分身闭环包（对齐 YES-BD2 src/ui/shell）。"""

from __future__ import annotations

from typing import Any, Callable


def install_shell(window: Any) -> Any:
    from yes_nk.gui.shell import install

    return install.install_shell(window)


def create_shell_host(
    parent_window: Any = None,
    switch_page: Callable[[Any], None] | None = None,
    standalone: bool = False,
) -> Any:
    from yes_nk.gui.shell import install

    return install.create_shell_host(parent_window, switch_page, standalone)


__all__ = ["install_shell", "create_shell_host"]
