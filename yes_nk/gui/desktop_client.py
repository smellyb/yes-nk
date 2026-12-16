"""YES-NK 原生 Windows 桌面客户端兼容入口（薄包装，实现位于 ``yes_nk/gui/shell/``）。

保留两大稳定入口供外部调用与测试依赖：
1. ``create_shell_host(parent_window=None, switch_page=None, standalone=False)``：
   返回完整装配好的 :class:`yes_nk.gui.shell.install.ShellHost`（可嵌入 ok-script 主窗口或独立预览）；
2. ``launch_desktop_client()``：未安装 ok-script 或传入 ``--standalone-ui`` 时的独立 QMainWindow 预览窗口。
"""

from __future__ import annotations

import sys
from typing import Any, Callable

from yes_nk import __version__


def create_shell_host(
    parent_window: Any = None,
    switch_page: Callable[[Any], None] | None = None,
    standalone: bool = False,
) -> Any:
    """构建 YES-NK Shell 界面宿主（委托给模块化 ``yes_nk.gui.shell.install``）。"""
    from yes_nk.gui.shell.install import create_shell_host as _create

    return _create(parent_window, switch_page, standalone)


def launch_desktop_client() -> int:
    """独立预览窗口入口（当未安装 ok-script 或传入 --standalone-ui 时使用）。"""
    try:
        from yes_nk.utils.window_1080p import enable_per_monitor_dpi_awareness

        enable_per_monitor_dpi_awareness()
    except Exception:
        pass

    try:
        from yes_nk.compat.taskbar_icon import set_process_app_id

        set_process_app_id()
    except Exception:
        pass

    try:
        from yes_nk.gui.quest_theme import apply_app_font

        apply_app_font()
    except Exception:
        pass

    try:
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QApplication, QMainWindow
    except ImportError:
        print(
            "[YES-NK] 未检测到 PySide6，请先在 Windows 下安装依赖：\n"
            "  pip install -r requirements.txt\n"
            "  python desktop_launcher.py"
        )
        return 1

    from yes_nk.gui.shell.install import MIN_HEIGHT, MIN_WIDTH

    app = QApplication.instance() or QApplication(sys.argv)

    class _MainWindow(QMainWindow):
        def __init__(self) -> None:
            super().__init__()
            self._yes_nk_host: Any = None

        def closeEvent(self, event: Any) -> None:
            host = getattr(self, "_yes_nk_host", None)
            if host is not None:
                try:
                    host.shutdown()
                except Exception:
                    pass
            super().closeEvent(event)

    win = _MainWindow()
    win.setWindowTitle(f"YES-NK v{__version__} — 胜利女神：新的希望")
    win.resize(1120, 740)
    win.setMinimumSize(MIN_WIDTH, MIN_HEIGHT)

    try:
        from yes_nk.config import RESOURCE_ROOT

        icon_path = RESOURCE_ROOT / "assets" / "icon.png"
        if icon_path.exists():
            win.setWindowIcon(QIcon(str(icon_path)))
    except Exception:
        pass

    host = create_shell_host(parent_window=win, standalone=True)
    win._yes_nk_host = host
    win.setCentralWidget(host.root_widget)
    host.navigate("home")

    try:
        from yes_nk.compat.taskbar_icon import apply_to_main_window

        apply_to_main_window(win)
    except Exception:
        pass

    try:
        from yes_nk.gui.shell.safe import guarded

        app.aboutToQuit.connect(guarded("desktop client shutdown", host.shutdown))
    except Exception:
        pass

    win.show()
    return app.exec()
