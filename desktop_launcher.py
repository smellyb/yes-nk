"""YES-NK Windows 桌面客户端统一入口（对齐 YES-BD2 单进程启动架构）。

行为说明：
- 默认优先通过 main.main 启动 ok-script 单进程，并由 Globals.on_show_main_window 将
  YES-NK Shell 界面直接注入主窗口；
- 传入 `--standalone-ui` 或当前环境未安装 ok-script 时，回退打开独立 PySide6 客户端；
- 保留 `--ok-core` 参数以兼容旧批处理脚本与外部调用。
"""

from __future__ import annotations

import sys


def _prepare_startup_environment() -> None:
    """在加载 yes_nk / PySide6 之前统一执行路径映射、PySide 扫描优化、DPI 与任务栏 ID 初始化。"""
    try:
        from main import quiet_pyside_source_scan, use_ascii_paths

        use_ascii_paths()
        quiet_pyside_source_scan()
    except Exception:
        pass

    try:
        from yes_nk.compat.runtime_env import ensure_ok_runtime_on_path

        ensure_ok_runtime_on_path()
    except Exception:
        pass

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


def _apply_desktop_font() -> None:
    try:
        from yes_nk.gui.quest_theme import apply_app_font

        apply_app_font()
    except Exception:
        pass


def _has_ok_runtime() -> bool:
    try:
        import ok  # noqa: F401

        return True
    except ImportError:
        return False


def main(argv: list[str] | None = None) -> int:
    _prepare_startup_environment()
    args = list(sys.argv[1:] if argv is None else argv)

    if "--ok-core" in args:
        forwarded = [a for a in args if a != "--ok-core"]
        from main import main as run_ok_main

        return run_ok_main(forwarded)

    if "--standalone-ui" in args:
        _apply_desktop_font()
        from yes_nk.gui.desktop_client import launch_desktop_client

        return launch_desktop_client()

    cli_clone_flags = {
        "--desktop-clone",
        "--setup-clone",
        "--undo-clone",
        "--end-clone",
        "--in-clone",
        "--scheduled-start",
    }
    if _has_ok_runtime() or any(flag in args for flag in cli_clone_flags):
        from main import main as run_ok_main

        return run_ok_main(args)

    _apply_desktop_font()
    from yes_nk.gui.desktop_client import launch_desktop_client

    return launch_desktop_client()


if __name__ == "__main__":
    raise SystemExit(main())
