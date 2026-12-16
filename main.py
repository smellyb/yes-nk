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
import types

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
    """当工具放在含非 ASCII（如中文）路径下时，通过纯英文目录连结重映射路径。

    必须在任何 ``yes_nk.*`` 或 ``ok`` 导入之前调用，避免非 ASCII 路径渗入 PROJECT_ROOT。
    """
    if sys.platform != "win32":
        return
    if not sys.argv:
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


def _uses_pyside(module: object) -> bool:
    """通过模块内存成员判断是否引用了 PySide6，避免逐个读取 .py 源文件拖慢启动。"""
    try:
        values = list(vars(module).values())
    except TypeError:
        return False
    for value in values:
        if isinstance(value, types.ModuleType):
            name = value.__name__
        elif isinstance(value, type):
            name = value.__dict__.get("__module__", "")
        else:
            name = type(value).__module__
        if isinstance(name, str) and name.startswith(("PySide6", "shiboken6")):
            return True
    return False


def quiet_pyside_source_scan() -> bool:
    """跳过 PySide6 6.9+ 启动时对所有导入模块的源码全文扫描（加速 0.2~1.5s）。"""
    try:
        import PySide6  # noqa: F401
        import shibokensupport.feature as feature
    except Exception:
        return False
    if getattr(feature._mod_uses_pyside, "_ok_nk_quiet", False):
        return True
    _uses_pyside._ok_nk_quiet = True  # type: ignore[attr-defined]
    feature._mod_uses_pyside = _uses_pyside
    return True


def check_ascii_path() -> None:
    """保留兼容路径自检提示。"""
    from yes_nk.config import PROJECT_ROOT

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
        from yes_nk.utils import desktop_clone as clone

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


def _build_parser() -> argparse.ArgumentParser:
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
        "--scheduled-start",
        action="store_true",
        help="内部标志：由 Windows 任务计划定时拉起执行当日未完成日常",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="开启 ok-script 调试模式（注册探针/输入测试/诊断任务并保存标框日志）",
    )
    parser.add_argument(
        "--record-frames",
        nargs="?",
        const="screenshots/recorded_frames",
        default=None,
        metavar="DIR",
        help="开启全流程帧录制与 reads.jsonl 识别轨迹日志（默认存至 screenshots/recorded_frames）",
    )
    parser.add_argument(
        "--no-elevate",
        action="store_true",
        help="跳过启动阶段管理员权限检查",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    _opening = True
    try:
        # 1. 必须在任何 yes_nk.* / ok 导入之前重映射非 ASCII 路径并关闭 PySide6 源码扫描
        use_ascii_paths()
        quiet_pyside_source_scan()

        from yes_nk.compat.runtime_env import ensure_ok_runtime_on_path

        ensure_ok_runtime_on_path()

        from yes_nk.utils import desktop_clone as clone
        from yes_nk.utils import scheduled_start
        from yes_nk.utils.window_1080p import enable_per_monitor_dpi_awareness

        enable_per_monitor_dpi_awareness()

        # 2. 在提权 (relaunch_as_admin) 之前先消费 --in-clone 与 --scheduled-start
        if argv is None:
            flag_argv = sys.argv
            in_clone_flag = clone.take_clone_flag(flag_argv)
            by_schedule = scheduled_start.take_flag(flag_argv)
            parse_list = list(flag_argv[1:])
        else:
            flag_argv = list(argv)
            in_clone_flag = clone.take_clone_flag(flag_argv)
            by_schedule = scheduled_start.take_flag(flag_argv)
            parse_list = flag_argv

        scheduled_start.launched_by_schedule = bool(by_schedule)
        if scheduled_start.launched_by_schedule:
            scheduled_start.opened_at = scheduled_start.local_now()

        parser = _build_parser()
        args = parser.parse_args(parse_list)
        if args.in_clone:
            in_clone_flag = True
            clone.mark_in_clone(True)
        if args.scheduled_start and not scheduled_start.launched_by_schedule:
            scheduled_start.launched_by_schedule = True
            scheduled_start.opened_at = scheduled_start.local_now()

        # 3. 处理无需拉起完整 ok-script 窗口的桌面分身子命令
        if args.setup_clone:
            _opening = False
            ok = clone.run_setup(undo=False)
            print("已打开桌面分身设定窗口，请按提示完成。" if ok else "桌面分身设定仅支持 Windows 系统。")
            return 0 if ok else 1

        if args.undo_clone:
            _opening = False
            ok = clone.run_setup(undo=True)
            print("已打开桌面分身还原窗口，请按提示完成。" if ok else "桌面分身还原仅支持 Windows 系统。")
            return 0 if ok else 1

        if args.end_clone:
            _opening = False
            ok = clone.end_clone()
            print("已结束桌面分身并注销子会话。" if ok else "结束桌面分身失败或当前无运行中的分身。")
            return 0 if ok else 1

        if args.desktop_clone and not in_clone_flag:
            _opening = False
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

            from yes_nk.config import (
                USER_OVERRIDE_CONFIG,
                build_desktop_clone_config,
                load_user_overrides,
            )
            from yes_nk.game_path import resolve_launcher_exe_path
            from yes_nk.utils import frame_recorder

            overrides = load_user_overrides(USER_OVERRIDE_CONFIG)
            dc_cfg = build_desktop_clone_config(overrides)
            conflicts = clone.main_session_conflicts()
            if conflicts:
                conflict_names = "、".join(dict.fromkeys(item["name"] for item in conflicts))
                print(
                    f"[YES-NK 提示] 检测到主桌面正在运行 {conflict_names}。"
                    "分身内需先登录 WeGame 才能正常打开游戏，如遇单开/缓存锁无法启动，请先关闭主桌面 WeGame。"
                )
            want_rec = bool(
                args.record_frames
                or (overrides.get("ui") or {}).get("record_frames", False)
                or frame_recorder.is_active()
            )
            move_uri = dc_cfg.game_exe_path or resolve_launcher_exe_path() or None
            clone.request_job("全量日常一条龙", "incomplete", record_frames=want_rec)
            opened = clone.open_viewer(
                launch_tool=True,
                debug=args.debug,
                move_uri=move_uri,
                record_frames=want_rec,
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

        # 4. 在导入 ok 之前完成 AppID、UAC 提权与单实例互斥锁获取
        from yes_nk.compat import single_instance
        from yes_nk.compat.elevate import relaunch_as_admin
        from yes_nk.compat.taskbar_icon import set_process_app_id

        set_process_app_id()
        if not args.no_elevate and relaunch_as_admin():
            _opening = False
            return 0

        if not single_instance.acquire():
            # 定时启动时已有实例运行：静默退出，不弹出窗口打扰用户
            if not scheduled_start.launched_by_schedule:
                single_instance.show_existing()
            _opening = False
            return 0

        from yes_nk.compat import qt_messages
        from yes_nk.compat.safe_json import install_safe_json
        from yes_nk.config import PROJECT_ROOT, config
        from yes_nk.debug_profile import configure_debug_profile
        from yes_nk.tasks import problem_report
        from yes_nk.utils import disk_cleanup, frame_recorder

        check_ascii_path()

        if args.record_frames:
            rec_dir = (
                str((PROJECT_ROOT / args.record_frames).resolve())
                if not Path(args.record_frames).is_absolute()
                else args.record_frames
            )
            os.environ[frame_recorder.ENV] = rec_dir

        if args.debug:
            configure_debug_profile(config)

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

        frame_recorder.install()
        Path("logs").mkdir(exist_ok=True)
        crash_path = Path("logs") / f"crash-{datetime.datetime.now():%Y%m%d-%H%M%S}.log"
        with open(crash_path, "a", encoding="utf-8") as crash_log:
            faulthandler.enable(file=crash_log, all_threads=True)
            qt_messages.install(crash_log)
            disk_cleanup.clean_up(PROJECT_ROOT, current_crash_log=crash_path)
            install_safe_json()
            problem_report.install_log_ring()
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
