"""YES-NK 开发者调试档案配置（对齐 YES-BD2 src/debug_profile.py）。"""

from __future__ import annotations

from typing import Any

from yes_nk.globals import Globals
from yes_nk.tasks.debug_registry import install_debug_tasks


def configure_debug_profile(
    cfg: dict[str, Any], *, version: str | None = None
) -> str:
    """为 --debug / main_debug.py 启用调试标记、开发版窗口标题与 DebugGlobals。"""
    ver = str(version or cfg.get("version") or "dev").strip()
    base_title = str(cfg.get("gui_title", "YES-NK")).split(" 开发")[0]
    title = f"{base_title} {ver} 开发调试版"
    cfg.update(
        {
            "debug": True,
            "debug_window_title": title,
            "my_app": ["yes_nk.debug_profile", "DebugGlobals"],
        }
    )
    install_debug_tasks(cfg)
    return ver


class DebugGlobals(Globals):
    """在主窗口显示后追加开发调试标题与全量日志环。"""

    def on_show_main_window(self, main_window: Any) -> Any:
        result = super().on_show_main_window(main_window)
        try:
            from ok import og

            title = og.config.get("debug_window_title")
            if title and hasattr(main_window, "setWindowTitle"):
                main_window.setWindowTitle(title)
        except Exception:
            pass
        return result
