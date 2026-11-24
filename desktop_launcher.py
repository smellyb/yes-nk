"""YES-NK Windows 桌面客户端统一入口（对齐 YES-BD2 单进程启动架构）。

行为说明：
- 默认优先通过 main.main 启动 ok-script 单进程，并由 Globals.on_show_main_window 将
  YES-NK Shell 界面直接注入主窗口；
- 传入 `--standalone-ui` 或当前环境未安装 ok-script 时，回退打开独立 PySide6 客户端；
- 保留 `--ok-core` 参数以兼容旧批处理脚本与外部调用。
"""

from __future__ import annotations

import sys

from yes_nk.compat.runtime_env import ensure_ok_runtime_on_path

ensure_ok_runtime_on_path()


def _has_ok_runtime() -> bool:
    try:
        import ok  # noqa: F401

        return True
    except ImportError:
        return False


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)

    if "--ok-core" in args:
        forwarded = [a for a in args if a != "--ok-core"]
        from main import main as run_ok_main

        return run_ok_main(forwarded)

    if "--standalone-ui" in args:
        from yes_nk.gui.desktop_client import launch_desktop_client

        return launch_desktop_client()

    cli_clone_flags = {"--desktop-clone", "--setup-clone", "--undo-clone", "--end-clone", "--in-clone"}
    if _has_ok_runtime() or any(flag in args for flag in cli_clone_flags):
        from main import main as run_ok_main

        return run_ok_main(args)

    from yes_nk.gui.desktop_client import launch_desktop_client

    return launch_desktop_client()


if __name__ == "__main__":
    raise SystemExit(main())
