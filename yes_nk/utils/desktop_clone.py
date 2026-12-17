"""YES-NK 桌面分身核心模块（与 nobell001/YES-BD2 完全一致的 Windows Child Session 架构）。

设计原理：
- 基于 Windows 10/11 专业版内置的终端服务子会话 (WTSEnableChildSessions) + 本地 RDP 窗口
  (tools/clone_desktop/CloneDesktop.exe)，在主桌面上打开一个独立的 1920x1080 虚拟桌面窗口。
- 最小化分身窗口后仍保持画面渲染（RemoteDesktop_SuppressWhenMinimized = 2），脚本在分身内
  操作游戏完全不抢占主桌面鼠标键盘。
- 登录分身后，CloneDesktop.exe 通过一次性 Windows 任务计划程序 (TASK_RUN_USE_SESSION_ID)
  在子会话中免密拉起 YES-NK，并自动清理子会话内弹出的第三方开机自启程序。
- 支持一键「第一次设定」(setup.ps1) 与一键「还原桌面分身」(setup.ps1 -Undo)。
"""

from __future__ import annotations

import atexit
import ctypes
from dataclasses import dataclass
import functools
import json
import math
import threading
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, Literal, Optional

RunMode = Literal["desktop_clone", "background_post_message", "foreground_compat"]

VALID_RUN_MODES: tuple[RunMode, ...] = (
    "desktop_clone",
    "background_post_message",
    "foreground_compat",
)


def _resolve_roots() -> tuple[Path, Path]:
    if getattr(sys, "frozen", False):
        app_root = Path(sys.executable).resolve().parent
        res_root = Path(getattr(sys, "_MEIPASS", app_root)).resolve()
    else:
        app_root = Path(__file__).resolve().parents[2]
        res_root = app_root
    return app_root, res_root


APP_ROOT, RESOURCE_ROOT = _resolve_roots()
SETUP_SCRIPT = RESOURCE_ROOT / "tools" / "clone_desktop" / "setup.ps1"
VIEWER_SOURCE = RESOURCE_ROOT / "tools" / "clone_desktop" / "CloneDesktop.cs"
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "yes-nk" / "clone-desktop"
VIEWER = DATA_DIR / "CloneDesktop.exe"
SETUP_STATE = DATA_DIR / "setup-state.json"
SETUP_LOG = DATA_DIR / "setup.log"
VIEWER_LOG = DATA_DIR / "viewer.log"
LAUNCH_RESULT = DATA_DIR / "launch-result.txt"
END_REQUEST = DATA_DIR / "end-request.txt"
END_JUST_CLOSE = "end"
END_MOVE_TO_DESKTOP = "move"
JOB_FILE = DATA_DIR / "pending-run.json"
LIVE_FILE = DATA_DIR / "clone-live.jpg"
VIEWER_LANGUAGE = DATA_DIR / "language.txt"
STATUS_FILE = DATA_DIR / "clone-status.json"
CONTROL_FILE = DATA_DIR / "clone-control.txt"
STARTUP_LIST = DATA_DIR / "startup-programs.txt"
STARTUP_TASK_LIST = DATA_DIR / "startup-tasks.txt"

SAVED_SIGN_IN_TARGET = "yes-nk/clone-desktop"
REMOTE_DESKTOP_SERVICE_KEY = r"SYSTEM\CurrentControlSet\Services\TermService"
HELLO_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\PasswordLess\Device"
CONNECT_FAILURES = frozenset({260, 264, 516, 520, 772, 1028, 1288, 2308})

GAME_NAMES = {"nikke.exe", "wegame.exe", "tgp_daemon.exe", "launcher.exe"}
MAIN_CONFLICT_EXES: tuple[str, ...] = (
    "nikke.exe",
    "wegame.exe",
    "tgp_daemon.exe",
    "launcher.exe",
)
KEEP_NAMES = {
    "python.exe",
    "pythonw.exe",
    "yes-nk.exe",
    "nikke.exe",
    "wegame.exe",
    "tgp_daemon.exe",
    "launcher.exe",
    "wegameservice.exe",
    "taslogin.exe",
    "teniodl.exe",
    "explorer.exe",
    "conhost.exe",
    "cmd.exe",
}
SIGN_IN_PARENTS = {"explorer.exe", "userinit.exe"}
TASK_PARENTS = {"svchost.exe", "taskhostw.exe"}
_RUN_KEYS = (
    r"Software\Microsoft\Windows\CurrentVersion\Run",
    r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run",
)

LOGOFF_WAIT_SECONDS = 60.0
END_REQUEST_WAIT_SECONDS = 10.0

# 最近一次 open_viewer() 失败原因："" | "declined" | "blocked" | "unsupported"
open_failure: dict[str, str] = {"why": ""}
# 最近一次 run_setup() 失败原因："" | "unsupported" | "missing_script" | "launch_error"
setup_failure: dict[str, str] = {"why": "", "detail": ""}
_forced_in_clone: Optional[bool] = None

OK, WARN, BAD = "ok", "warn", "bad"


@dataclass(frozen=True)
class DesktopCloneConfig:
    run_mode: RunMode = "desktop_clone"
    desktop_name: str = "YES_NK_Desktop"
    switch_hotkey: str = "Minimize / Tray"
    auto_close_desktop_on_exit: bool = False
    launch_explorer_in_clone: bool = True
    prefer_borderless_1080p: bool = True
    game_exe_path: str = ""

    def sanitized_desktop_name(self) -> str:
        cleaned = re.sub(r"[^A-Za-z0-9_-]", "_", self.desktop_name).strip("_")
        return cleaned[:48] or "YES_NK_Desktop"


@dataclass(frozen=True)
class CloneCheck:
    """与 YES-BD2 clone_guide_page.py 完全一致的本机桌面分身自检条目。"""

    label: str
    tone: str  # "ok" | "warn" | "bad"
    text: str
    action: str = ""  # "" | "第一次设定" | "帮我打开" | "帮我关掉"


CLONE_TROUBLESHOOT_QA: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    (
        "提示「登录失败」",
        (
            "密码请填写上方「要打的密码」对应那组，不要填 PIN 码。",
            "平时只用 PIN 或人脸开机时：先按 Win+L，点钥匙图标用密码登录电脑一次。",
            "再回到 YES-NK 点击「在桌面分身跑」。",
        ),
        False,
    ),
    (
        "提示「连不上桌面分身」（代码 516 等）",
        (
            "关闭分身窗口与 YES-NK，重新打开后再点一次「在桌面分身跑」。",
            "重启电脑后再试（首次开启子会话常需要重启才能生效）。",
            "如果装过 RDP Wrapper 或用过系统精简优化工具，远程桌面服务可能受损。",
        ),
        False,
    ),
    (
        "提示「分身程序不见了」",
        (
            "在杀毒软件（如 360、火绒、Windows Defender）中把分身文件夹加入信任区。",
            "点击上方「第一次设定」重新编译生成 CloneDesktop.exe。",
        ),
        True,
    ),
    (
        "为什么提示 Windows 家庭版不能用",
        (
            "Windows 子会话桌面分身需要 Windows 10/11 专业版、企业版或教育版。",
            "家庭版请直接选择「后台窗口消息模式 (PostMessage)」在主桌面挂机。",
        ),
        False,
    ),
    (
        "账户没有设置密码",
        (
            "Windows 规定无密码账户不能登录本地子会话桌面分身。",
            "请到系统「设置 > 账户 > 登录选项 > 密码」添加一个密码后再试。",
        ),
        False,
    ),
    (
        "还是进不去 / 查看日志",
        (
            "点击下方按钮打开分身文件夹，检查 viewer.log 与 setup.log 里的具体错误码。",
            "若确认是网络/远程桌面策略限制，可尝试命令行运行 setup.ps1 -AllowRdp。",
        ),
        True,
    ),
)


def resolve_ok_interaction_class(run_mode: RunMode) -> str:
    """根据运行模式返回 ok-script 推荐的 Interaction 交互后端名称。"""
    if run_mode == "desktop_clone":
        return "ForegroundPostMessage"
    if run_mode == "background_post_message":
        return "PostMessage"
    return "Pynput"


def validate_run_mode(mode: str) -> RunMode:
    if mode in VALID_RUN_MODES:
        return mode  # type: ignore[return-value]
    return "desktop_clone"


def _read_hklm(path: str, name: str) -> Any:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except (ImportError, OSError):
        return None


def supported() -> bool:
    """Windows 家庭版 (EditionID Core*) 不支持子会话桌面分身。"""
    if sys.platform != "win32":
        return False
    edition = _read_hklm(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "EditionID")
    return bool(edition) and not str(edition).startswith("Core")


def child_sessions_enabled() -> bool:
    """检查 Windows 子会话是否已通过 WTSEnableChildSessions 开启。"""
    if sys.platform != "win32":
        return False
    try:
        enabled = ctypes.c_int(0)
        ok = ctypes.windll.wtsapi32.WTSIsChildSessionsEnabled(ctypes.byref(enabled))
        return bool(ok) and bool(enabled.value)
    except (AttributeError, OSError):
        return False


def ready() -> bool:
    """一次性设定是否已完成：CloneDesktop.exe 存在且子会话已开启。"""
    return VIEWER.exists() and child_sessions_enabled()


def viewer_removed() -> bool:
    """曾完成设定但 CloneDesktop.exe 不见了（常见于 360 / 火绒误删）。"""
    return SETUP_STATE.exists() and not VIEWER.exists()


def remote_desktop_service() -> str:
    """检查远程桌面服务 (TermService) 状态：ok / disabled / missing / replaced / unknown。"""
    if sys.platform != "win32":
        return "unknown"
    try:
        import winreg  # noqa: F401
    except ImportError:
        return "unknown"
    start = _read_hklm(REMOTE_DESKTOP_SERVICE_KEY, "Start")
    if start is None and _read_hklm(REMOTE_DESKTOP_SERVICE_KEY, "ImagePath") is None:
        return "missing"
    if start == 4:
        return "disabled"
    dll = _read_hklm(REMOTE_DESKTOP_SERVICE_KEY + r"\Parameters", "ServiceDll")
    if isinstance(dll, str) and dll and not dll.lower().rstrip('"').endswith("termsrv.dll"):
        return "replaced"
    return "ok"


def _wait_until(predicate, timeout: float, poll: float = 0.5) -> bool:
    deadline = time.monotonic() + max(0.5, timeout)
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(poll)
    return bool(predicate())


def is_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def enable_remote_desktop_service(wait: float = 20.0) -> bool:
    """将远程桌面服务 (TermService) 恢复为系统默认的手动启动（不开放外部 RDP）。"""
    if sys.platform != "win32":
        return False
    arguments = ["config", "TermService", "start=", "demand"]
    if is_admin():
        try:
            subprocess.run(
                ["sc.exe", *arguments],
                capture_output=True,
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.SubprocessError):
            return False
        return remote_desktop_service() != "disabled"
    try:
        shell_execute = ctypes.windll.shell32.ShellExecuteW
        shell_execute.restype = ctypes.c_void_p
        result = shell_execute(
            None, "runas", "sc.exe", subprocess.list2cmdline(arguments), None, 0
        )
    except (AttributeError, OSError):
        return False
    if (result or 0) <= 32:
        return False
    return _wait_until(lambda: remote_desktop_service() != "disabled", wait)


def launch_failure(result: str) -> tuple[str, Optional[int]]:
    """解析 CloneDesktop.exe 写入的 launch-result.txt 失败行。"""
    words = (result or "").split()
    if len(words) >= 3 and words[1] == "noconnect" and words[2].isdigit():
        return "noconnect", int(words[2])
    return "other", None


class _UserInfo24(ctypes.Structure):
    _fields_ = [
        ("internet_identity", ctypes.c_int),
        ("flags", ctypes.c_ulong),
        ("provider", ctypes.c_wchar_p),
        ("principal", ctypes.c_wchar_p),
        ("sid", ctypes.c_void_p),
    ]


def _windows_identity() -> Optional[tuple[bool, str, str]]:
    """通过 NetUserGetInfo(level=24) 判断当前用户是微软账户还是本地账户。"""
    if sys.platform != "win32":
        return None
    try:
        netapi = ctypes.windll.netapi32
        size = ctypes.c_ulong(257)
        name = ctypes.create_unicode_buffer(size.value)
        if not ctypes.windll.advapi32.GetUserNameW(name, ctypes.byref(size)):
            return None
        buffer = ctypes.c_void_p()
        if netapi.NetUserGetInfo(None, name.value, 24, ctypes.byref(buffer)) != 0:
            return None
    except (AttributeError, OSError):
        return None
    try:
        info = ctypes.cast(buffer, ctypes.POINTER(_UserInfo24)).contents
        return bool(info.internet_identity), str(info.principal or ""), name.value
    finally:
        netapi.NetApiBufferFree(buffer)


@functools.lru_cache(maxsize=1)
def _current_user_sid() -> Optional[str]:
    if sys.platform != "win32":
        return None
    try:
        result = subprocess.run(
            ["whoami", "/user", "/fo", "csv", "/nh"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    for part in result.stdout.replace('"', "").replace("\n", ",").split(","):
        if part.strip().startswith("S-1-"):
            return part.strip()
    return None


def microsoft_account() -> Optional[bool]:
    """当前 Windows 登录账号是否为 Microsoft 微软账户（None=无法判断）。"""
    if sys.platform != "win32":
        return None
    identity = _windows_identity()
    if identity is not None:
        return identity[0]
    try:
        import winreg
    except ImportError:
        return None
    sid = _current_user_sid()
    if sid:
        provider = _read_hklm(
            rf"SOFTWARE\Microsoft\IdentityStore\Cache\{sid}\IdentityCache\{sid}",
            "ProviderName",
        )
        if isinstance(provider, str) and provider:
            return "microsoftaccount" in provider.replace(" ", "").lower()
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\IdentityCRL\UserExtendedProperties",
        ) as key:
            return winreg.QueryInfoKey(key)[0] > 0
    except FileNotFoundError:
        return False
    except OSError:
        return None


def sign_in_account() -> Optional[str]:
    """返回分身登录框应预填的准确账号名（MicrosoftAccount\\邮箱 或 计算机名\\用户名）。"""
    identity = _windows_identity()
    if identity is None:
        return None
    linked, principal, user = identity
    if linked:
        return f"MicrosoftAccount\\{principal}" if "@" in principal else None
    machine = os.environ.get("COMPUTERNAME", "")
    return f"{machine}\\{user}" if machine and user else None


def hello_only() -> bool:
    """微软账户是否开启了「仅允许 Windows Hello 登录」（会阻挡分身密码登录）。"""
    if sys.platform != "win32":
        return False
    value = _read_hklm(HELLO_KEY, "DevicePasswordLessBuildVersion")
    return value == 2 and microsoft_account() is not False


def turn_off_hello_only(wait: float = 20.0) -> bool:
    """一键关闭「仅允许 Windows Hello 登录」（不关闭人脸与 PIN 本身）。"""
    if sys.platform != "win32":
        return False
    if is_admin():
        try:
            import winreg

            with winreg.CreateKeyEx(
                winreg.HKEY_LOCAL_MACHINE, HELLO_KEY, 0, winreg.KEY_SET_VALUE
            ) as key:
                winreg.SetValueEx(
                    key, "DevicePasswordLessBuildVersion", 0, winreg.REG_DWORD, 0
                )
        except (ImportError, OSError):
            return False
        return not hello_only()
    arguments = subprocess.list2cmdline(
        [
            "add",
            "HKLM\\" + HELLO_KEY,
            "/v",
            "DevicePasswordLessBuildVersion",
            "/t",
            "REG_DWORD",
            "/d",
            "0",
            "/f",
        ]
    )
    try:
        shell_execute = ctypes.windll.shell32.ShellExecuteW
        shell_execute.restype = ctypes.c_void_p
        result = shell_execute(None, "runas", "reg.exe", arguments, None, 0)
    except (AttributeError, OSError):
        return False
    if (result or 0) <= 32:
        return False
    return _wait_until(lambda: not hello_only(), wait)


def saved_sign_in() -> bool:
    """Windows 凭据管理器中是否已记住分身登录密码。"""
    if sys.platform != "win32":
        return False
    try:
        advapi = ctypes.windll.advapi32
        pointer = ctypes.c_void_p()
        if not advapi.CredReadW(SAVED_SIGN_IN_TARGET, 1, 0, ctypes.byref(pointer)):
            return False
        advapi.CredFree(pointer)
        return True
    except (AttributeError, OSError):
        return False


def password_text(microsoft: Optional[bool]) -> str:
    if microsoft:
        return "微软账号的密码（登录微软官网用的那组），不是 PIN"
    if microsoft is False:
        return "这台电脑的本地开机密码，不是 PIN"
    return "Windows 账户密码，不是 PIN"


def evaluate_pc_checks(
    *,
    is_supported: bool,
    is_removed: bool,
    is_ready: bool,
    service: str,
    microsoft: Optional[bool],
    account: Optional[str],
    is_hello_only: bool,
) -> list[CloneCheck]:
    """纯函数：根据检测值生成与 YES-BD2 完全一致的 6 行电脑状态诊断卡。"""
    if not is_supported:
        return [CloneCheck("Windows", BAD, "家庭版不支持子会话桌面分身，请改用主桌面后台模式")]

    rows = [CloneCheck("Windows", OK, "专业版/企业版，支持桌面分身")]
    if is_removed:
        rows.append(CloneCheck("分身程序", BAD, "CloneDesktop.exe 不见了（可能被杀毒软件误删）", "第一次设定"))
    elif not is_ready:
        rows.append(CloneCheck("第一次设定", WARN, "尚未完成设定", "第一次设定"))
    else:
        rows.append(CloneCheck("第一次设定", OK, "已设定"))

    if service == "missing":
        rows.append(CloneCheck("远程桌面服务", BAD, "本机缺少该服务（精简版 Windows），无法使用"))
    elif service == "disabled":
        rows.append(CloneCheck("远程桌面服务", WARN, "已被禁用", "帮我打开"))
    elif service == "replaced":
        rows.append(CloneCheck("远程桌面服务", WARN, "ServiceDll 被替换（如 RDP Wrapper），可能导致无法连接"))
    else:
        rows.append(CloneCheck("远程桌面服务", OK, "正常"))

    shown = (account or "").removeprefix("MicrosoftAccount\\")
    if microsoft:
        rows.append(CloneCheck("登录账户", OK, f"微软账户 {shown}".strip()))
    elif microsoft is False:
        rows.append(CloneCheck("登录账户", OK, f"本地账户 {shown}".strip()))
    else:
        rows.append(CloneCheck("登录账户", WARN, "未能识别账户类型"))

    rows.append(CloneCheck("要打的密码", OK, password_text(microsoft)))

    if is_hello_only:
        rows.append(CloneCheck("Windows Hello", WARN, "仅允许 Windows Hello 登录（会挡住分身）", "帮我关掉"))
    else:
        rows.append(CloneCheck("Windows Hello", OK, "允许使用密码登录"))

    return rows


def check_this_pc() -> list[CloneCheck]:
    """实时检查当前电脑的桌面分身就绪状态。"""
    is_sup = supported()
    if not is_sup:
        return evaluate_pc_checks(
            is_supported=False,
            is_removed=False,
            is_ready=False,
            service="ok",
            microsoft=None,
            account=None,
            is_hello_only=False,
        )
    return evaluate_pc_checks(
        is_supported=True,
        is_removed=viewer_removed(),
        is_ready=ready(),
        service=remote_desktop_service(),
        microsoft=microsoft_account(),
        account=sign_in_account(),
        is_hello_only=hello_only(),
    )


def _session_of(pid: int) -> Optional[int]:
    if sys.platform != "win32":
        return None
    try:
        session = ctypes.c_ulong(0)
        if not ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(session)):
            return None
        return int(session.value)
    except (AttributeError, OSError):
        return None


def _console_session() -> Optional[int]:
    if sys.platform != "win32":
        return None
    try:
        return int(ctypes.windll.kernel32.WTSGetActiveConsoleSessionId())
    except (AttributeError, OSError):
        return None


def _viewer_processes() -> list[Any]:
    try:
        import psutil

        return [
            p
            for p in psutil.process_iter(["pid", "name"])
            if (p.info.get("name") or "").lower() == "clonedesktop.exe"
        ]
    except Exception:
        return []


def viewer_running() -> bool:
    return bool(_viewer_processes())


def _viewer_in_other_session(own: int) -> bool:
    for proc in _viewer_processes():
        session = _session_of(proc.info["pid"])
        if session is None or session != own:
            return True
    return False


CLONE_FLAG = "--in-clone"
CLONE_ENV = "YES_NK_IN_CLONE"


def launched_in_clone(environ=None) -> bool:
    environ = os.environ if environ is None else environ
    return environ.get(CLONE_ENV) == "1"


def take_clone_flag(argv: list[str] | None = None, environ=None) -> bool:
    """main.py, first thing: True when the viewer started this tool in the clone."""
    environ = os.environ if environ is None else environ
    argv = sys.argv if argv is None else argv
    if CLONE_FLAG in argv:
        argv[:] = [arg for arg in argv if arg != CLONE_FLAG]
        environ[CLONE_ENV] = "1"
    return launched_in_clone(environ)


@functools.lru_cache(maxsize=2)
def _detect_in_clone(launched: bool = False) -> bool:
    own = _session_of(os.getpid())
    console = _console_session()
    if own is not None and own == console:
        return False
    if launched:
        return True
    if own is None or console is None:
        return False
    return _viewer_in_other_session(own)


def mark_in_clone(value: Optional[bool] = True) -> None:
    """显式标记当前进程处于桌面分身内部（传入 None 恢复自动探测）。"""
    global _forced_in_clone
    _forced_in_clone = value
    _detect_in_clone.cache_clear()


def in_clone() -> bool:
    """判断当前 YES-NK 进程是否正运行在桌面分身子会话内部。"""
    if _forced_in_clone is not None:
        return _forced_in_clone
    return _detect_in_clone(launched_in_clone())


def child_session_id() -> Optional[int]:
    if sys.platform != "win32":
        return None
    try:
        session = ctypes.c_ulong(0)
        if not ctypes.windll.wtsapi32.WTSGetChildSessionId(ctypes.byref(session)):
            return None
        val = int(session.value)
        return val if val not in (0, 0xFFFFFFFF) else None
    except (AttributeError, OSError):
        return None


def _tool_names() -> set[str]:
    return {os.path.basename(sys.executable).lower(), "python.exe", "pythonw.exe", "yes-nk.exe"}


def _in_clone_session(names: set[str]) -> bool:
    child = child_session_id()
    if child is None or in_clone():
        return False
    try:
        import psutil
    except ImportError:
        return False
    for proc in psutil.process_iter(["pid", "name"]):
        if (proc.info.get("name") or "").lower() not in names:
            continue
        if _session_of(proc.info["pid"]) == child:
            return True
    return False


def tool_running_in_clone() -> bool:
    return _in_clone_session(_tool_names())


def clone_open() -> bool:
    return _in_clone_session(_tool_names() | GAME_NAMES)


def current_session_id() -> Optional[int]:
    """返回当前进程所属的 Windows 会话 ID；非 Windows 环境返回 None。"""
    return _session_of(os.getpid())


def processes_in_session(
    exe_names: Any,
    session_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    """枚举指定 Windows 会话内仍在运行的匹配进程列表（默认当前会话）。"""
    if sys.platform != "win32":
        return []
    target_session = current_session_id() if session_id is None else session_id
    if target_session is None:
        return []
    try:
        import psutil
    except ImportError:
        return []

    allowed = {str(name).strip().lower() for name in exe_names if str(name).strip()}
    if not allowed:
        return []

    hits: list[dict[str, Any]] = []
    # 先只请求 (pid, name) 做廉价过滤，命中目标进程名且属于目标会话后才调用
    # proc.exe()；避免对全机数百个无关进程逐个 OpenProcess 查询可执行路径。
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            pid = int(proc.info.get("pid") or 0)
            name = str(proc.info.get("name") or "").strip()
        except Exception:
            continue
        if pid <= 0 or not name or name.lower() not in allowed:
            continue
        if _session_of(pid) != target_session:
            continue
        exe_path = ""
        try:
            exe_path = str(proc.exe() or "").strip()
        except Exception:
            try:
                exe_path = str(proc.info.get("exe") or "").strip()
            except Exception:
                exe_path = ""
        hits.append({"pid": pid, "name": name, "exe": exe_path})
    return hits


def main_session_conflicts() -> list[dict[str, Any]]:
    """在主桌面侧检测是否已有 WeGame / NIKKE 正在主会话运行，防止分身双开冲突。"""
    if sys.platform != "win32" or in_clone():
        return []
    return processes_in_session(MAIN_CONFLICT_EXES)


def close_main_session_conflicts(timeout: float = 8.0) -> list[str]:
    """温和关闭主桌面会话内的 WeGame 与 NIKKE 进程（绝不影响子会话内进程）。"""
    hits = main_session_conflicts()
    if not hits:
        return []
    try:
        import psutil
    except ImportError:
        return []

    procs = []
    names: list[str] = []
    for item in hits:
        try:
            proc = psutil.Process(int(item["pid"]))
            proc.terminate()
            procs.append(proc)
            names.append(str(item["name"]))
        except Exception:
            continue

    if procs:
        psutil.wait_procs(procs, timeout=max(1.0, float(timeout)))
    return names


def resolve_setup_script() -> Path:
    """定位 tools/clone_desktop/setup.ps1（兼容源码运行与 PyInstaller 打包目录）。"""
    for candidate in (
        SETUP_SCRIPT,
        APP_ROOT / "tools" / "clone_desktop" / "setup.ps1",
        Path(__file__).resolve().parents[2] / "tools" / "clone_desktop" / "setup.ps1",
    ):
        if candidate.exists():
            return candidate
    return SETUP_SCRIPT


def resolve_powershell_exe() -> str:
    """优先使用系统自带 Windows PowerShell 5.1 绝对路径，避免 PATH 缺失导致启动失败。"""
    if sys.platform == "win32":
        system_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        candidate = system_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        if candidate.exists():
            return str(candidate)
    return "powershell.exe"


def build_setup_command(
    script_path: Optional[Path] = None,
    undo: bool = False,
    allow_rdp: bool = False,
) -> list[str]:
    """构造拉起 setup.ps1 的命令行参数。"""
    target = script_path or resolve_setup_script()
    command = [
        resolve_powershell_exe(),
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(target),
    ]
    if undo:
        command.append("-Undo")
    if allow_rdp:
        command.append("-AllowRdp")
    return command


def run_setup(undo: bool = False, allow_rdp: bool = False) -> bool:
    """在独立 PowerShell 窗口中运行 setup.ps1（第一次设定或一键还原桌面分身）。"""
    setup_failure["why"] = ""
    setup_failure["detail"] = ""
    if sys.platform != "win32":
        setup_failure["why"] = "unsupported"
        setup_failure["detail"] = "仅支持在 Windows 系统下运行桌面分身设定。"
        return False

    script = resolve_setup_script()
    if not script.exists():
        setup_failure["why"] = "missing_script"
        setup_failure["detail"] = f"未找到设定脚本：{script}"
        return False

    command = build_setup_command(script_path=script, undo=undo, allow_rdp=allow_rdp)
    try:
        subprocess.Popen(
            command,
            cwd=str(script.parent),
            close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
        )
        return True
    except OSError as exc:
        setup_failure["why"] = "launch_error"
        setup_failure["detail"] = f"无法启动 PowerShell 运行设定脚本：{exc}"
        return False


def update_viewer() -> None:
    """当 CloneDesktop.cs 更新时自动用系统自带 csc.exe 重编 CloneDesktop.exe（无需管理员）。"""
    if sys.platform != "win32":
        return
    try:
        if (
            not VIEWER.exists()
            or not VIEWER_SOURCE.exists()
            or VIEWER.stat().st_mtime >= VIEWER_SOURCE.stat().st_mtime
        ):
            return
    except OSError:
        return
    if viewer_running():
        return

    windir = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    csc = windir / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    if not csc.exists():
        csc = windir / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe"
    if not csc.exists():
        return

    built = VIEWER.with_suffix(".new.exe")
    command = [
        str(csc),
        "/nologo",
        "/codepage:65001",
        "/target:winexe",
        f"/out:{built}",
        "/r:System.Windows.Forms.dll",
        "/r:System.Drawing.dll",
        "/r:Microsoft.CSharp.dll",
        "/r:System.Core.dll",
        "/r:System.Management.dll",
        str(VIEWER_SOURCE),
    ]
    try:
        subprocess.run(
            command,
            capture_output=True,
            timeout=120,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        os.replace(built, VIEWER)
    except (OSError, subprocess.SubprocessError):
        try:
            built.unlink()
        except OSError:
            pass


def _exe_of_command(command: str) -> Optional[str]:
    command = os.path.expandvars(command.strip())
    if command.startswith('"'):
        return command[1:].split('"', 1)[0]
    lowered = command.lower()
    end = lowered.find(".exe")
    return command[: end + 4] if end >= 0 else command.split(" ", 1)[0]


def startup_programs() -> set[str]:
    """Run keys and Startup folder shortcuts for this user and all users."""
    return {os.path.normcase(exe) for _, _, _, exe in _startup_entries()}


def sign_in_task_programs() -> set[str]:
    paths: set[str] = set()
    if sys.platform != "win32":
        return paths
    try:
        import win32com.client

        service = win32com.client.Dispatch("Schedule.Service")
        service.Connect()
    except Exception:
        return paths
    folders = [service.GetFolder("\\")]
    while folders:
        folder = folders.pop()
        try:
            folders.extend(folder.GetFolders(0))
            tasks = list(folder.GetTasks(0))
        except Exception:
            continue
        for task in tasks:
            try:
                if not task.Enabled:
                    continue
                definition = task.Definition
                if not any(trigger.Type in (9, 11) for trigger in definition.Triggers):
                    continue
                for action in definition.Actions:
                    if action.Type == 0 and action.Path:
                        path = os.path.expandvars(str(action.Path).strip('"'))
                        paths.add(os.path.normcase(path))
            except Exception:
                continue
    return paths


def _closable(path: str) -> bool:
    windows_dir = os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows"))
    return not path.startswith(windows_dir) and os.path.basename(path).lower() not in KEEP_NAMES


def write_startup_list() -> None:
    """将用户开机自启清单写入分身数据目录，供 CloneDesktop.exe 在分身登录后自动清理杂项程序。"""
    try:
        paths = sorted(p for p in startup_programs() if _closable(p))
        tasks = sorted(p for p in sign_in_task_programs() if _closable(p))
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        STARTUP_LIST.write_text("\n".join(paths), encoding="utf-8")
        STARTUP_TASK_LIST.write_text("\n".join(tasks), encoding="utf-8")
    except OSError:
        pass


@functools.lru_cache(maxsize=1)
def _sign_in_tasks_once() -> frozenset[str]:
    """Read once per run: walking Task Scheduler takes a moment."""
    return frozenset(sign_in_task_programs())


@functools.lru_cache(maxsize=1)
def _startup_programs_once() -> frozenset[str]:
    """Read once per run: the clone's 5 s sweep needs one startup snapshot.

    ``startup_programs()`` itself stays uncached so callers that need the live
    registry/shortcut view (write_startup_list, tests) keep their behaviour;
    ``close_startup_programs()`` uses this cached view instead of re-reading
    Run keys and Startup shortcuts every 5 seconds.
    """
    return frozenset(startup_programs())


def clear_startup_cache() -> None:
    """Drop the cached startup-program / sign-in-task snapshots (used by tests)."""
    _startup_programs_once.cache_clear()
    _sign_in_tasks_once.cache_clear()


def close_startup_programs() -> list[str]:
    """In the clone, close the programs Windows started at sign-in (Leo, 2026-10-03).

    Only processes of this clone session whose program is one of this user's
    startup programs; the tool, the game and Windows' own programs stay.
    """
    if not in_clone():
        return []
    try:
        import psutil
    except ImportError:
        return []
    startup = _startup_programs_once()
    tasks = _sign_in_tasks_once()
    windows_dir = os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows"))
    own = _session_of(os.getpid())
    if own is None:
        return []
    closed = []
    for process in psutil.process_iter(["pid", "name", "exe"]):
        try:
            exe = process.info.get("exe")
            name = (process.info.get("name") or "").lower()
            if not exe or name in KEEP_NAMES:
                continue
            exe = os.path.normcase(exe)
            from_task = exe in tasks
            if exe.startswith(windows_dir) or not (exe in startup or from_task):
                continue
            if _session_of(process.info["pid"]) != own:
                continue
            # Only what the sign-in started: a browser the game's launcher
            # opens (e.g. a Google login) is on the list too and must stay.
            parent = process.parent()
            parents = SIGN_IN_PARENTS | TASK_PARENTS if from_task else SIGN_IN_PARENTS
            if parent is None or (parent.name() or "").lower() not in parents:
                continue
            # Steam, Discord and others start helpers; close those too.
            for child in process.children(recursive=True):
                try:
                    if _session_of(child.pid) == own and (child.name() or "").lower() not in KEEP_NAMES:
                        child.terminate()
                except Exception:
                    pass
            process.terminate()
            closed.append(name)
        except Exception:
            continue
    return closed


# Save the previous StartupApproved values before changing them for sign-in.
STARTUP_PAUSE_FILE = DATA_DIR / "startup-paused.json"
_APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved"
# Put back this long after the clone signed in: the sweep in the clone looks
# for late starters for 5 minutes too (SoundSwitch started 125 s after
# sign-in, live 2026-10-04).
RESTORE_AFTER_SIGN_IN_SECONDS = 300
# The viewer never opened (or closed): nothing to wait for.
RESTORE_NO_VIEWER_SECONDS = 30
# Sign-in can wait 10 minutes for a password; never longer than this in all.
PAUSE_MAX_SECONDS = 600 + RESTORE_AFTER_SIGN_IN_SECONDS + 60


def _shortcut_target(link: Path) -> str | None:
    try:
        import win32com.client

        target = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(link))
        return str(target.TargetPath) or None
    except Exception:
        return None


def _startup_entries() -> list[tuple[str, str, str, str]]:
    """(hive, StartupApproved subkey, value name, program) of each startup
    program Windows runs at sign-in, the way Task Manager's Startup apps
    lists them.  hive is "HKCU" or "HKLM"."""
    entries: list[tuple[str, str, str, str]] = []
    try:
        import winreg
    except ImportError:
        return entries
    runs = (
        ("HKCU", _RUN_KEYS[0], "Run"),
        ("HKLM", _RUN_KEYS[0], "Run"),
        ("HKCU", _RUN_KEYS[1], "Run32"),
        ("HKLM", _RUN_KEYS[1], "Run32"),
    )
    for hive, key_path, approved in runs:
        root = winreg.HKEY_CURRENT_USER if hive == "HKCU" else winreg.HKEY_LOCAL_MACHINE
        try:
            with winreg.OpenKey(root, key_path) as key:
                index = 0
                while True:
                    try:
                        name, value, _kind = winreg.EnumValue(key, index)
                    except Exception:
                        break
                    index += 1
                    exe = _exe_of_command(str(value))
                    if name and exe:
                        entries.append((hive, approved, name, exe))
        except Exception:
            continue
    folders = (
        ("HKCU", Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup"),
        ("HKLM", Path(os.environ.get("PROGRAMDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup"),
    )
    for hive, folder in folders:
        for link in sorted(folder.glob("*.lnk")) if folder.is_dir() else ():
            target = _shortcut_target(link)
            if target:
                entries.append((hive, "StartupFolder", link.name, target))
    return entries


def _approved_root(winreg, hive: str):
    return winreg.HKEY_CURRENT_USER if hive == "HKCU" else winreg.HKEY_LOCAL_MACHINE


def _read_approved(winreg, hive: str, approved: str, name: str) -> bytes | None:
    """The StartupApproved value, None when there is none (= on)."""
    try:
        with winreg.OpenKey(_approved_root(winreg, hive), _APPROVED + "\\" + approved) as key:
            value, _kind = winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None
    if not isinstance(value, (bytes, bytearray)):
        raise ValueError("Unknown StartupApproved value")
    return bytes(value)


def _write_approved(winreg, hive: str, approved: str, name: str, value: bytes | None) -> bool:
    """Write (or with None remove) the value; False when Windows refused
    (all-users entries need Administrator)."""
    try:
        with winreg.CreateKeyEx(
            _approved_root(winreg, hive),
            _APPROVED + "\\" + approved,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE,
        ) as key:
            if value is None:
                try:
                    winreg.DeleteValue(key, name)
                except FileNotFoundError:
                    pass
            else:
                winreg.SetValueEx(key, name, 0, winreg.REG_BINARY, value)
    except OSError:
        return False
    return True


def startup_on(value: bytes | None) -> bool:
    """Windows starts it: no value, or an even first byte (02/06 = on,
    03/07 = turned off in Task Manager)."""
    return not value or value[0] % 2 == 0


def _paused_off_value() -> bytes:
    # 03 = off, then when it was turned off (FILETIME), as Task Manager writes it.
    filetime = int((time.time() + 11644473600) * 10_000_000)
    return bytes([3, 0, 0, 0]) + filetime.to_bytes(8, "little")


def _read_pause() -> dict | None:
    try:
        data = json.loads(STARTUP_PAUSE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("entries"), list) else None


def _save_pause(data: dict) -> None:
    if not data.get("entries"):
        try:
            STARTUP_PAUSE_FILE.unlink()
        except OSError:
            pass
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    from yes_nk.compat.safe_json import write_text_atomic

    write_text_atomic(STARTUP_PAUSE_FILE, json.dumps(data, ensure_ascii=False))


def pause_startup_programs() -> list[str]:
    """Before the clone signs in: turn off, for this sign-in only, each startup
    program the sweep would close in the clone.  Names of the ones paused.

    What is to be put back is written down before each change, so a tool
    that closes halfway puts it back on its next start.  Ones the player
    already turned off are left alone.
    """
    restore_paused_startup()
    if STARTUP_PAUSE_FILE.exists():  # Never overwrite an unresolved recovery record.
        return []
    try:
        import winreg
    except ImportError:
        return []
    data = {"at": time.time(), "entries": []}
    paused = []
    for hive, approved, name, exe in _startup_entries():
        if not _closable(os.path.normcase(exe)):
            continue
        try:
            old = _read_approved(winreg, hive, approved, name)
        except (ValueError, OSError):
            continue
        if not startup_on(old):
            continue
        new = _paused_off_value()
        entry = {
            "hive": hive,
            "key": approved,
            "name": name,
            "old": None if old is None else old.hex(),
            "new": new.hex(),
        }
        data["entries"].append(entry)
        _save_pause(data)
        if _write_approved(winreg, hive, approved, name, new):
            paused.append(name)
        else:
            data["entries"].remove(entry)
            _save_pause(data)
    return paused


def restore_paused_startup() -> list[str]:
    """Put each paused startup program back as it was.  One the player changed
    in the meantime (e.g. in Task Manager) is theirs and stays as they set it.
    Names of the ones put back."""
    data = _read_pause()
    if data is None:
        return []
    try:
        import winreg
    except ImportError:
        return []
    restored, left = [], []
    for entry in data["entries"]:
        try:
            hive, approved, name = entry["hive"], entry["key"], entry["name"]
            new = bytes.fromhex(entry["new"])
            old = None if entry.get("old") is None else bytes.fromhex(entry["old"])
        except (KeyError, TypeError, ValueError):
            continue
        if hive not in ("HKCU", "HKLM") or approved not in ("Run", "Run32", "StartupFolder"):
            continue
        try:
            current = _read_approved(winreg, hive, approved, name)
        except (ValueError, OSError):
            left.append(entry)
            continue
        if current != new:
            continue
        if _write_approved(winreg, hive, approved, name, old):
            restored.append(name)
        else:
            left.append(entry)
    data["entries"] = left
    _save_pause(data)
    return restored


def startup_pause_done(now: float | None = None) -> bool:
    """The paused startup programs can go back: 5 minutes after the clone
    signed in (the viewer writes launch-result.txt then), when the viewer is
    not open, or after the longest sign-in wait."""
    data = _read_pause()
    if data is None:
        return STARTUP_PAUSE_FILE.exists()
    now = time.time() if now is None else now
    try:
        paused_at = float(data.get("at") or 0)
    except (TypeError, ValueError):
        paused_at = 0.0
    waited = now - paused_at
    if waited >= PAUSE_MAX_SECONDS or waited < 0:
        return True
    try:
        signed_in = LAUNCH_RESULT.stat().st_mtime
    except OSError:
        signed_in = None
    if signed_in is not None and signed_in >= paused_at - 1:
        if now - signed_in >= RESTORE_AFTER_SIGN_IN_SECONDS:
            return True
    return waited >= RESTORE_NO_VIEWER_SECONDS and not viewer_running()


def restore_paused_startup_when_done() -> list[str]:
    """Each few seconds, outside and in the clone: put the startup programs
    back once the clone's sign-in is over (and after a tool that closed)."""
    if not STARTUP_PAUSE_FILE.exists() or not startup_pause_done():
        return []
    return restore_paused_startup()


# Remote helpers must only be closed in this clone session.
REMOTE_TOOL_NAMES = {
    "todesk.exe",
    "todesk_session.exe",
    "sunloginclient.exe",
    "sunloginremote.exe",
    "awesun.exe",
    "uuremote.exe",
    "gameviewer.exe",
    "rustdesk.exe",
    "anydesk.exe",
    "teamviewer.exe",
    "teamviewer_desktop.exe",
    "tv_w32.exe",
    "tv_x64.exe",
    "parsecd.exe",
    "parsec.exe",
    "sunshine.exe",
    "raylink.exe",
    "remoting_desktop.exe",
    "remoting_host.exe",
    "srserver.exe",
}
# UU远程 (NetEase; the player's, Leo 2026-12-04) is GameViewer inside:
# Netease\GameViewer\bin\GameViewer.exe, GameViewerServer.exe,
# GameViewerHealthd.exe, GameViewerLauncher.exe (service UUHostService).
# The player can install it anywhere, so the name alone counts too.
REMOTE_TOOL_PREFIXES = ("gameviewer", "todesk", "sunlogin", "awesun", "teamviewer")
REMOTE_TOOL_FOLDERS = (
    "todesk",
    "sunlogin",
    "awesun",
    "向日葵",
    "uuremote",
    "uu远程",
    "gameviewer",
    "rustdesk",
    "anydesk",
    "teamviewer",
    "parsec",
    "sunshine",
    "raylink",
    "chrome remote desktop",
    "splashtop",
)


def remote_tool(exe: str) -> bool:
    """The program is a remote-control program's (its name or its folder)."""
    return bool(remote_tool_maker(exe))


def remote_tool_maker(exe: str) -> str:
    """Which remote-control program ``exe`` belongs to ("" when none): the
    vendor folder or name prefix it matched, else its own file name.  All
    programs of one remote tool (UU远程's GameViewer, GameViewerServer,
    GameViewerHealthd...) share it."""
    path = os.path.normcase(exe or "").lower().replace("/", "\\")
    parts = [part for part in path.split("\\") if part]
    if not parts:
        return ""
    name = parts[-1]
    for prefix in REMOTE_TOOL_PREFIXES:
        if name.startswith(prefix):
            return prefix
    for word in REMOTE_TOOL_FOLDERS:
        if any(word in part for part in parts[:-1]):
            return word
    return name if name in REMOTE_TOOL_NAMES else ""


# Leave a repeatedly relaunched remote client online after two attempts.
REMOTE_RESPAWN_TIMES = 2
REMOTE_RESPAWN_SECONDS = 180.0
_remote_closed_at: dict[str, list[float]] = {}
remote_tools_left_open: set[str] = set()


def _remote_respawned(maker: str, now: float) -> bool:
    """``maker`` was closed REMOTE_RESPAWN_TIMES times lately and is back."""
    recent = [at for at in _remote_closed_at.get(maker, []) if now - at <= REMOTE_RESPAWN_SECONDS]
    _remote_closed_at[maker] = recent
    return len(recent) >= REMOTE_RESPAWN_TIMES


def close_remote_tools(left_now: list[str] | None = None) -> list[str]:
    """In the clone, close the remote-control programs running in this clone
    session; names of the ones closed.  Programs in any other session (the
    real desktop) and the tool, the game and Windows' own are never closed.
    A remote tool its service keeps starting again in the clone is left
    open from then on (see REMOTE_RESPAWN_TIMES); its name goes into
    ``left_now`` the first time."""
    if not in_clone():
        return []
    try:
        import psutil
    except ImportError:
        return []
    windows_dir = os.path.normcase(os.environ.get("SystemRoot", r"C:\Windows"))
    own = _session_of(os.getpid())
    if own is None:
        return []
    closed = []
    closed_makers: set[str] = set()
    for process in psutil.process_iter(["pid", "name", "exe"]):
        try:
            exe = process.info.get("exe")
            name = (process.info.get("name") or "").lower()
            if not exe or name in KEEP_NAMES:
                continue
            normal = os.path.normcase(exe)
            maker = "" if normal.startswith(windows_dir) else remote_tool_maker(normal)
            if not maker or maker in remote_tools_left_open:
                continue
            if _session_of(process.info["pid"]) != own:
                continue
            now = time.time()
            if maker in closed_makers:
                pass  # one more program of a tool closed on this same look
            elif _remote_respawned(maker, now):
                remote_tools_left_open.add(maker)
                if left_now is not None:
                    left_now.append(name or os.path.basename(normal))
                continue
            else:
                closed_makers.add(maker)
                _remote_closed_at.setdefault(maker, []).append(now)
            process.terminate()
            closed.append(name or os.path.basename(normal))
        except Exception:
            continue
    return closed


def _record_frames_configured(record_frames: Optional[bool] = None) -> bool:
    if record_frames is not None:
        return bool(record_frames)
    try:
        from yes_nk.utils import frame_recorder

        return bool(
            frame_recorder.is_active()
            or os.environ.get(frame_recorder.ENV, "").strip()
            or os.environ.get(frame_recorder.LEGACY_ENV, "").strip()
            or frame_recorder.configured_enabled()
        )
    except Exception:
        return False


def build_clone_tool_command(
    debug: bool = False,
    record_frames: Optional[bool] = None,
) -> tuple[str, str]:
    """返回供 CloneDesktop.exe -launch/-args 在分身内启动 YES-NK ok-script 引擎的命令。"""
    rec = _record_frames_configured(record_frames)
    if getattr(sys, "frozen", False):
        args = ["--in-clone"]
        if debug:
            args.append("--debug")
        if rec:
            args.append("--record-frames")
        return sys.executable, subprocess.list2cmdline(args)
    args = [str(APP_ROOT / "main.py"), "--in-clone"]
    if debug:
        args.append("--debug")
    if rec:
        args.append("--record-frames")
    return sys.executable, subprocess.list2cmdline(args)


open_paused: list[str] = []


def _restore_on_exit(paused_at: float) -> None:
    journal = _read_pause()
    if journal and journal.get("at") == paused_at:
        restore_paused_startup()


def _restore_after_launch() -> None:
    # The shell may also call restore_paused_startup_when_done on its timer.
    while STARTUP_PAUSE_FILE.exists():
        time.sleep(5)
        try:
            if startup_pause_done():
                restore_paused_startup()
                return
        except OSError:
            return


def open_viewer(
    launch_tool: bool = True,
    debug: bool = False,
    move_uri: Optional[str] = None,
    record_frames: Optional[bool] = None,
) -> bool:
    """打开与 YES-BD2 一致的桌面分身窗口 (CloneDesktop.exe)，并在登录后自动在分身内拉起 YES-NK。"""
    open_failure["why"] = ""
    if sys.platform != "win32":
        open_failure["why"] = "unsupported"
        return False

    fresh = not viewer_running()
    leftovers = [LAUNCH_RESULT, END_REQUEST]
    if fresh:
        leftovers.append(CONTROL_FILE)
    for stale in leftovers:
        try:
            stale.unlink()
        except OSError:
            pass

    update_viewer()
    write_startup_list()
    try:
        from yes_nk.utils import tray_mode
        tray_mode.sync_viewer()
    except (ImportError, AttributeError, OSError):
        pass

    args: list[str] = []
    account = None if saved_sign_in() else sign_in_account()
    if account:
        args += ["-user", account]
    if launch_tool:
        exe, arguments = build_clone_tool_command(debug=debug, record_frames=record_frames)
        args += ["-launch", exe, "-args", arguments, "-cwd", str(APP_ROOT)]
    if move_uri:
        args += ["-move", move_uri]

    open_paused.clear()
    if fresh and not in_clone():
        try:
            open_paused.extend(pause_startup_programs())
        except OSError:
            restore_paused_startup()

    try:
        if is_admin():
            subprocess.Popen([str(VIEWER), *args], cwd=str(DATA_DIR))
        else:
            shell_execute = ctypes.windll.shell32.ShellExecuteW
            shell_execute.restype = ctypes.c_void_p
            result = shell_execute(
                None, "runas", str(VIEWER), subprocess.list2cmdline(args), str(DATA_DIR), 1
            )
            if (result or 0) <= 32:
                open_failure["why"] = "declined" if result == 5 else "blocked"
    except (AttributeError, OSError):
        open_failure["why"] = "blocked"
    if open_failure["why"]:
        if open_paused:
            restore_paused_startup()
        return False
    if open_paused:
        # If the launching process exits before its timer, undo its own changes.
        journal = _read_pause()
        if journal:
            atexit.register(_restore_on_exit, journal["at"])
        threading.Thread(target=_restore_after_launch, name="clone-startup-restore", daemon=True).start()
    return True


def launch_result() -> Optional[str]:
    try:
        return LAUNCH_RESULT.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _remove_tray_icons(pid) -> int:
    if not pid:
        return 0
    try:
        from yes_nk.compat.tray_ghost import remove_tray_icons

        return remove_tray_icons(pid)
    except Exception:
        return 0


def end_clone(timeout: float = LOGOFF_WAIT_SECONDS) -> bool:
    """从主桌面安全关闭分身窗口并注销子会话（与点分身窗口 X 一致）。"""
    child = child_session_id()
    for proc in _viewer_processes():
        _remove_tray_icons(getattr(proc, "pid", None))
        try:
            proc.terminate()
            proc.wait(5)
        except Exception:
            pass
    if child is None or in_clone():
        return True

    try:
        subprocess.run(
            ["logoff", str(child)],
            capture_output=True,
            timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False

    return _wait_until(lambda: not clone_open(), timeout)


def end_from_inside(how: str = END_JUST_CLOSE, wait: float = END_REQUEST_WAIT_SECONDS) -> bool:
    """从分身内部请求主桌面的 CloneDesktop.exe 结束分身（支持 'end' 直接关掉 / 'move' 搬回桌面）。"""
    if not in_clone():
        return False
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        END_REQUEST.write_text(how, encoding="utf-8")
        asked = True
    except OSError:
        asked = False

    if asked and _wait_until(lambda: not END_REQUEST.exists(), wait):
        time.sleep(min(10.0, LOGOFF_WAIT_SECONDS))
        return True

    for proc in _viewer_processes():
        try:
            proc.terminate()
            proc.wait(5)
        except Exception:
            pass
    if _viewer_processes():
        try:
            END_REQUEST.unlink()
        except OSError:
            pass
        return False
    try:
        subprocess.run(
            ["logoff"],
            capture_output=True,
            timeout=LOGOFF_WAIT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def write_atomic(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_bytes(payload)
    os.replace(temp, path)


def request_job(
    task: str,
    run_mode: Optional[str] = None,
    record_frames: Optional[bool] = None,
) -> None:
    job: dict[str, Any] = {"task": task, "run_mode": run_mode, "at": time.time()}
    if record_frames is not None:
        job["record_frames"] = bool(record_frames)
    from yes_nk.compat.safe_json import write_text_atomic

    write_text_atomic(JOB_FILE, json.dumps(job, ensure_ascii=False))


def take_job(max_age: float = 120.0) -> Optional[dict[str, Any]]:
    try:
        job = json.loads(JOB_FILE.read_text(encoding="utf-8"))
        JOB_FILE.unlink()
    except (OSError, ValueError):
        return None
    if not isinstance(job, dict) or time.time() - float(job.get("at", 0)) > max_age:
        return None
    return job


def clear_job() -> None:
    try:
        JOB_FILE.unlink()
    except OSError:
        pass


_status_cache_lock = threading.Lock()
_status_cache: dict[str, Any] = {"key": None, "status": None}


def clear_status_cache() -> None:
    """清空 clone-status.json 的进程内解析缓存（测试或显式失效时调用）。"""
    with _status_cache_lock:
        _status_cache["key"] = None
        _status_cache["status"] = None


def write_status(status: dict[str, Any]) -> None:
    payload = dict(status)
    payload.setdefault("at", time.time())
    write_atomic(
        STATUS_FILE,
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
    )
    clear_status_cache()


def write_live(payload: bytes) -> None:
    write_atomic(LIVE_FILE, payload)


def read_status(max_age: float = 5.0, since: float | None = None) -> dict | None:
    """Only accept fresh status from this launch (wall-clock seconds).

    以 (path, st_mtime_ns, st_size) 作为进程内读缓存键：文件未变化时复用上次
    json.loads 的结果（返回浅拷贝，调用方修改返回值不会污染缓存），同时仍按
    当前 time.time() 实时判断 max_age / since 新鲜度；文件被写入/删除后立即失效。
    """
    path = STATUS_FILE
    try:
        st = path.stat()
        key = (str(path), int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        clear_status_cache()
        return None

    with _status_cache_lock:
        cached = _status_cache.get("status") if _status_cache.get("key") == key else None
    if cached is None:
        try:
            status = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            clear_status_cache()
            return None
        if not isinstance(status, dict):
            clear_status_cache()
            return None
        try:
            at_value = float(status.get("at", 0))
        except (TypeError, ValueError):
            clear_status_cache()
            return None
        if not math.isfinite(at_value):
            clear_status_cache()
            return None
        with _status_cache_lock:
            _status_cache["key"] = key
            _status_cache["status"] = status
        cached = status

    try:
        at = float(cached.get("at", 0))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(at) or time.time() - at > max_age or (since is not None and at < since):
        return None
    return dict(cached)


def reload_config(config) -> bool:
    """Refresh the shared ok-script config in place without saving it."""
    path = getattr(config, "config_file", None)
    if not path:
        return False
    try:
        current = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(current, dict):
        return False
    config.verify_config(current, config.default)
    return True


def clear_status() -> None:
    try:
        STATUS_FILE.unlink()
    except OSError:
        pass
    clear_status_cache()


def send_control(command: str) -> None:
    write_atomic(CONTROL_FILE, command.encode("utf-8"))


def take_control() -> Optional[str]:
    try:
        cmd = CONTROL_FILE.read_text(encoding="utf-8").strip()
        CONTROL_FILE.unlink()
        return cmd or None
    except OSError:
        return None


def clear_control() -> None:
    try:
        CONTROL_FILE.unlink()
    except OSError:
        pass


def open_clone_folder() -> bool:
    """打开 %LOCALAPPDATA%\\yes-nk\\clone-desktop 文件夹（查看 viewer.log / 加杀毒白名单）。"""
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(DATA_DIR))  # type: ignore[attr-defined]
            return True
    except OSError:
        pass
    return False


def read_log_tail(log_path: Path = VIEWER_LOG, max_chars: int = 2000) -> str:
    if not log_path.exists():
        return ""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace").strip()
        return text if len(text) <= max_chars else "...\n" + text[-max_chars:]
    except OSError:
        return ""


class WindowsDesktopCloneManager:
    """面向旧调用方的轻量兼容包装，内部已全面切换为 YES-BD2 同款 Child Session 桌面分身。"""

    def __init__(self, config: Optional[DesktopCloneConfig] = None) -> None:
        self.config = config or DesktopCloneConfig()

    @property
    def desktop_name(self) -> str:
        return self.config.sanitized_desktop_name()

    @property
    def is_supported_os(self) -> bool:
        return sys.platform == "win32"

    def is_ready(self) -> bool:
        return ready()

    def open_clone(self, launch_tool: bool = True, debug: bool = False) -> bool:
        move_uri = self.config.game_exe_path or None
        return open_viewer(launch_tool=launch_tool, debug=debug, move_uri=move_uri)

    def end_clone(self) -> bool:
        return end_clone()
