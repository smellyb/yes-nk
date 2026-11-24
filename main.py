"""YES-NK Windows 桌面端主入口（完全对齐 YES-BD2 启动与单进程架构）。

用法：
- 常规启动：python main.py
- 在 YES-BD2 同款桌面分身窗口中运行：python main.py --desktop-clone
- 第一次设定桌面分身：python main.py --setup-clone
- 一键还原桌面分身：python main.py --undo-clone
- 结束正在运行的桌面分身：python main.py --end-clone
"""

from __future__ import annotations

import argparse
import datetime
import faulthandler
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import traceback

from yes_nk.compat.runtime_env import ensure_ok_runtime_on_path

ensure_ok_runtime_on_path()

from yes_nk.compat import single_instance
from yes_nk.compat.elevate import relaunch_as_admin
from yes_nk.compat.safe_json import install_safe_json
from yes_nk.compat.taskbar_icon import set_process_app_id
from yes_nk.config import (
    PROJECT_ROOT,
    USER_OVERRIDE_CONFIG,
    build_desktop_clone_config,
    config,
    load_user_overrides,
)
from yes_nk.utils import desktop_clone as clone
from yes_nk.utils.window_1080p import enable_per_monitor_dpi_awareness

STARTUP_ERROR_LOG = "startup-error.log"


def _ascii_root(script_dir: str, prefix: str) -> str:
    """确定需要通过纯英文 NTFS junction 映射的根目录。"""
    parts = script_dir.split(os.sep)
    lowered = [part.lower() for part in parts]
    if (
        len(parts) >= 4
        and lowered[-1] == "working"
        and lowered[-3] == "apps"
        and lowered[-4] == "data"
    ):
        return os.sep.join(parts[:-4])
    try:
        common = os.path.commonpath([script_dir, prefix])
    except ValueError:
        common = ""
    if common and not common.isascii() and os.path.dirname(common) != common:
        return common
    return script_dir


def _link_for(target: str) -> str | None:
    """在 %ProgramData%\\YES-NK\\links 下创建无需管理员权限的英文 NTFS junction。"""
    import _winapi

    base = os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData", "YES-NK", "links")
    if not base.isascii():
        return None
    link = os.path.join(base, hashlib.sha1(target.lower().encode("utf-8")).hexdigest()[:10])
    try:
        if os.path.isdir(link) and os.path.samefile(link, target):
            return link
        if os.path.lexists(link):
            os.rmdir(link)
        os.makedirs(base, exist_ok=True)
        _winapi.CreateJunction(target, link)
    except OSError:
        return None
    return link if os.path.samefile(link, target) else None


def use_ascii_paths() -> None:
    """当工具放在含非 ASCII（如中文）路径下时，通过纯英文目录连结重映射路径。"""
    if sys.platform != "win32":
        return
    script = os.path.abspath(sys.argv[0])
    if script.isascii():
        return
    target = _ascii_root(os.path.dirname(script), os.path.abspath(sys.prefix))
    link = _link_for(target)
    if link is None:
        return

    def mapped(path: str) -> str:
        if not path:
            return path
        full = os.path.abspath(path)
        if full.lower() == target.lower():
            return link
        if full.lower().startswith(target.lower() + os.sep):
            return link + full[len(target) :]
        return path

    sys.argv[0] = mapped(script)
    sys.executable = mapped(sys.executable)
    sys.path[:] = [mapped(entry) for entry in sys.path]
    try:
        os.chdir(mapped(os.getcwd()))
    except OSError:
        pass


def check_ascii_path() -> None:
    """保留兼容路径自检提示。"""
    cwd = str(PROJECT_ROOT)
    try:
        cwd.encode("ascii")
    except UnicodeEncodeError:
        print(
            "[YES-NK 警告] 检测到项目路径包含非 ASCII（如中文）字符："
            f"{cwd}\n建议移动到纯英文路径（例如 D:\\YES-NK），以避免 OpenCV / OCR 读取素材异常。"
        )


def _show_startup_error(path: str | None) -> None:
    if sys.platform != "win32":
        return
    try:
        if clone.in_clone():
            return
    except Exception:
        pass
    if path:
        text = f"YES-NK 没能打开。原因已记录在以下文件，反馈问题时请附上：\n{path}"
    else:
        text = "YES-NK 没能打开，且无法写入错误日志（磁盘已满或目录受保护？）。"
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "YES-NK", 0x10 | 0x10000)
    except Exception:
        pass


def report_startup_error(
    logs_dir: str | Path | None = None,
    *,
    show_dialog: bool = True,
) -> str | None:
    """将启动期未捕获异常写入 logs/startup-error.log，并在非分身环境下弹窗提示。"""
    try:
        where = f"{sys.executable} {sys.argv} cwd={os.getcwd()}"
    except OSError:
        where = f"{sys.executable} {sys.argv}"
    text = f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}\n{where}\n\n{traceback.format_exc()}"
    target_dir = Path(logs_dir) if logs_dir is not None else Path("logs")
    candidates = (
        target_dir / STARTUP_ERROR_LOG,
        Path(tempfile.gettempdir()) / f"YES-NK-{STARTUP_ERROR_LOG}",
    )
    path: str | None = None
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            resolved.parent.mkdir(parents=True, exist_ok=True)
            resolved.write_text(text, encoding="utf-8")
            path = str(resolved)
            break
        except OSError:
            continue
    if show_dialog:
        _show_startup_error(path)
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="YES-NK 胜利女神：新的希望 自动化入口")
    parser.add_argument(
        "--desktop-clone",
        action="store_true",
        help="打开与 YES-BD2 一致的 Windows Child Session 桌面分身窗口并在分身内启动 YES-NK",
    )
    parser.add_argument(
        "--setup-clone",
        action="store_true",
        help="运行 tools/clone_desktop/setup.ps1 完成第一次桌面分身设定",
    )
    parser.add_argument(
        "--undo-clone",
        action="store_true",
        help="运行 tools/clone_desktop/setup.ps1 -Undo 完整还原桌面分身设定",
    )
    parser.add_argument(
        "--end-clone",
        action="store_true",
        help="关闭桌面分身窗口并注销子会话",
    )
    parser.add_argument(
        "--in-clone",
        action="store_true",
        help="内部标志：由 CloneDesktop.exe 在分身子会话中自动拉起 ok-script 核心",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="开启 ok-script 调试模式（记录详细识别日志与截图标注）",
    )
    parser.add_argument(
        "--no-elevate",
        action="store_true",
        help="跳过启动阶段管理员权限检查",
    )
    args = parser.parse_args(argv)

    enable_per_monitor_dpi_awareness()
    use_ascii_paths()
    check_ascii_path()

    if args.in_clone:
        clone.mark_in_clone(True)

    if args.setup_clone:
        ok = clone.run_setup(undo=False)
        print("已打开桌面分身设定窗口，请按提示完成。" if ok else "桌面分身设定仅支持 Windows 系统。")
        return 0 if ok else 1

    if args.undo_clone:
        ok = clone.run_setup(undo=True)
        print("已打开桌面分身还原窗口，请按提示完成。" if ok else "桌面分身还原仅支持 Windows 系统。")
        return 0 if ok else 1

    if args.end_clone:
        ok = clone.end_clone()
        print("已结束桌面分身并注销子会话。" if ok else "结束桌面分身失败或当前无运行中的分身。")
        return 0 if ok else 1

    if args.desktop_clone and not args.in_clone:
        if sys.platform != "win32":
            print("[YES-NK] 桌面分身仅支持 Windows 10/11 专业版/企业版/教育版。")
            return 1
        if not clone.supported():
            print("[YES-NK] 检测到当前为 Windows 家庭版，不支持子会话桌面分身，请改用主桌面后台模式。")
            return 1
        if not clone.ready():
            print("[YES-NK] 尚未完成「第一次设定」，正在打开 tools\\clone_desktop\\setup.ps1 ...")
            clone.run_setup(undo=False)
            print("[YES-NK] 设定完成后请重新运行本命令，或在桌面客户端点击「在桌面分身跑」。")
            return 0
        svc = clone.remote_desktop_service()
        if svc == "disabled":
            print(
                "[YES-NK] 检测到「远程桌面服务」被禁用，请先在桌面客户端点击「帮我打开」"
                "或运行 sc config TermService start= demand。"
            )
            return 1
        if svc == "missing":
            print("[YES-NK] 本机缺少「远程桌面服务 (TermService)」，精简版系统无法使用桌面分身。")
            return 1
        if clone.hello_only():
            print("[YES-NK] 检测到当前微软账户开启了「仅允许 Windows Hello 登录」，请先在桌面客户端点击「帮我关掉」。")
            return 1

        dc_cfg = build_desktop_clone_config(load_user_overrides(USER_OVERRIDE_CONFIG))
        clone.request_job("全量日常一条龙", "incomplete")
        opened = clone.open_viewer(
            launch_tool=True,
            debug=args.debug,
            move_uri=dc_cfg.game_exe_path or None,
        )
        if not opened:
            clone.clear_job()
            why = clone.open_failure.get("why", "")
            if why == "declined":
                print("[YES-NK] 已取消管理员权限确认，未打开桌面分身。")
            else:
                print(
                    f"[YES-NK] 无法启动 CloneDesktop.exe（可能被杀毒软件拦截），"
                    f"请将 {clone.DATA_DIR} 加入信任区后重新执行「第一次设定」。"
                )
            return 1

        print(
            "[YES-NK] 已打开 YES-NK 桌面分身窗口（1920x1080 独立子会话，最小化也会继续跑）。\n"
            "  - 首次登录请填写 Windows 账户密码（非 PIN），勾选「记住」后下次免输。\n"
            f"  - 日志路径：{clone.VIEWER_LOG}"
        )
        return 0

    if args.debug:
        config["debug"] = True

    _opening = True
    try:
        try:
            from ok import OK
        except ImportError:
            _opening = False
            print(
                "[YES-NK] 未检测到 ok-script 依赖。请在 Windows Python 3.11+ 环境执行：\n"
                "  pip install -r requirements.txt\n"
                "  python main.py"
            )
            return 1

        set_process_app_id()
        if not args.no_elevate and relaunch_as_admin():
            _opening = False
            return 0

        if not single_instance.acquire():
            single_instance.show_existing()
            _opening = False
            return 0

        Path("logs").mkdir(exist_ok=True)
        crash_path = Path("logs") / f"crash-{datetime.datetime.now():%Y%m%d-%H%M%S}.log"
        with open(crash_path, "a", encoding="utf-8") as crash_log:
            faulthandler.enable(file=crash_log, all_threads=True)
            install_safe_json()
            ok_runtime = OK(config)
            _opening = False
            ok_runtime.start()
        return 0
    except Exception:
        if _opening:
            report_startup_error()
        raise


if __name__ == "__main__":
    raise SystemExit(main())
