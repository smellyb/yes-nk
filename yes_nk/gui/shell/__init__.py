"""YES-NK 单进程 Shell 注入与桌面分身闭环包（对齐 YES-BD2 src/ui/shell）。"""

from __future__ import annotations

from typing import Any


def install_shell(window: Any) -> Any:
    from yes_nk.gui.shell import install

    return install.install_shell(window)


__all__ = ["install_shell"]
