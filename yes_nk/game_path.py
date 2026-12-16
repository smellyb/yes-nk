"""国服/国际服 NIKKE 可执行文件与 WeGame 启动器路径解析（对齐 YES-BD2 src/game_path.py）。

用于响应 ok-script `windows.calculate_pc_exe_path` 回调与桌面分身前检查：
- `resolve_game_exe_path` 定位 `nikke.exe` 本体；
- `resolve_launcher_exe_path` / `calculate_pc_exe_path` 在检测到国服 WeGame 安装结构
  （`WeGameLauncher\\launcher.exe` 或 `rail_files` + `wegame.exe`）时优先返回启动器，
  避免在 WeGame 未登录或未建立 Rail 会话前直接裸拉 `nikke.exe` 导致无法正常进入游戏；
- 若用户环境为无 WeGame 的独立客户端，或显式设置非 WeGame 测试路径，则回退到 `nikke.exe`；
- 未找到时安全返回 `None`（绝不配置成 bool 导致 `'bool' object is not callable` 报错）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import json
import os
from pathlib import Path
import sys
from typing import Any

DEFAULT_GAME_EXES: tuple[str, ...] = ("nikke.exe", "NIKKE.exe")
DEFAULT_LAUNCHER_EXES: tuple[str, ...] = ("launcher.exe", "wegame.exe")
WEGAME_EXE_NAMES: tuple[str, ...] = ("wegame.exe",)
LAUNCHER_EXE_NAMES: tuple[str, ...] = ("launcher.exe",)
WEGAME_SESSION_PROCESS_NAMES: tuple[str, ...] = (
    "wegame.exe",
    "tgp_daemon.exe",
    "launcher.exe",
    "wegameservice.exe",
    "taslogin.exe",
)
ENV_GAME_PATH = "YES_NK_GAME_PATH"
ENV_LAUNCHER_PATH = "YES_NK_LAUNCHER_PATH"

if getattr(sys, "frozen", False):
    _APP_ROOT = Path(sys.executable).resolve().parent
else:
    _APP_ROOT = Path(__file__).resolve().parent.parent


def _clean_path_text(raw: Any) -> str:
    text = str(raw or "").strip().strip("\"'")
    if text.lower().endswith(".exe,0"):
        text = text[:-2]
    return text.strip()


def _existing_exe_file(
    candidates: Iterable[Path | str],
    allowed_names: tuple[str, ...] = DEFAULT_GAME_EXES,
    allow_custom_exe_name: bool = False,
) -> str:
    allowed = {name.lower() for name in allowed_names}
    seen: set[str] = set()
    for candidate in candidates:
        cleaned = _clean_path_text(candidate)
        if not cleaned:
            continue
        path = Path(cleaned).expanduser()
        key = str(path).lower()
        if key in seen:
            continue
        seen.add(key)
        lower_name = path.name.lower()
        if any(tok in lower_name for tok in ("卸载", "uninstall", "unins")):
            continue
        if lower_name not in allowed:
            if not (allow_custom_exe_name and path.suffix.lower() == ".exe"):
                continue
        try:
            if path.is_file():
                return str(path)
        except OSError:
            continue
    return ""


def find_running_game_path(exe_names: Iterable[str] = DEFAULT_GAME_EXES) -> str:
    """从当前系统运行中的进程查找 nikke.exe 完整路径（支持跨桌面分身会话）。"""
    allowed = {name.lower() for name in exe_names}
    try:
        import psutil
    except ImportError:
        return ""

    for proc in psutil.process_iter(["name", "exe"]):
        try:
            name = (proc.info.get("name") or "").lower()
            exe_path = proc.info.get("exe") or ""
        except (psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess):
            continue
        if name not in allowed and Path(exe_path).name.lower() not in allowed:
            continue
        if exe_path:
            try:
                p = Path(exe_path)
                if p.is_file():
                    return str(p)
            except OSError:
                continue
    return ""


def _configured_override_path(config_path: Path | None = None) -> str:
    cfg = config_path or (_APP_ROOT / "yes_nk_config.json")
    try:
        if not cfg.is_file():
            return ""
        data = json.loads(cfg.read_text(encoding="utf-8"))
        dc = data.get("desktop_clone", {}) if isinstance(data, dict) else {}
        return _clean_path_text(dc.get("game_exe_path", ""))
    except Exception:
        return ""


def _common_candidates() -> list[Path]:
    candidates: list[Path] = []
    if sys.platform != "win32":
        return candidates
    for letter in "CDEFG":
        drive = Path(f"{letter}:\\")
        try:
            if not drive.exists():
                continue
        except OSError:
            continue
        for rel in (
            r"WeGameApps\胜利女神：新的希望\nikke.exe",
            r"WeGameApps\common_apps\nikke\nikke.exe",
            r"WeGameApps\NIKKE\nikke.exe",
            r"Program Files\NIKKE\Game\nikke.exe",
            r"Program Files (x86)\NIKKE\Game\nikke.exe",
            r"NIKKE\Game\nikke.exe",
        ):
            candidates.append(drive / rel)
    return candidates


def _registry_candidates() -> list[Path]:
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []

    found: list[Path] = []
    uninstall_roots = (
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for hive, subkey_root in uninstall_roots:
        try:
            with winreg.OpenKey(hive, subkey_root) as root:
                i = 0
                while True:
                    try:
                        subname = winreg.EnumKey(root, i)
                    except OSError:
                        break
                    i += 1
                    try:
                        with winreg.OpenKey(root, subname) as sub:
                            disp = ""
                            try:
                                disp = str(winreg.QueryValueEx(sub, "DisplayName")[0] or "")
                            except (OSError, ValueError):
                                pass
                            low = f"{subname} {disp}".lower()
                            if not any(tok in low for tok in ("nikke", "胜利女神")):
                                continue
                            for val_name in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                try:
                                    raw = _clean_path_text(winreg.QueryValueEx(sub, val_name)[0])
                                except (OSError, ValueError):
                                    continue
                                if not raw:
                                    continue
                                p = Path(raw)
                                if p.suffix.lower() == ".exe":
                                    found.append(p)
                                    found.append(p.parent / "nikke.exe")
                                else:
                                    found.append(p / "nikke.exe")
                                    found.append(p / "Game" / "nikke.exe")
                    except (OSError, ValueError):
                        continue
        except (OSError, ValueError):
            continue
    return found


def _extract_command_exe_path(raw: Any) -> str:
    text = str(raw or "").strip()
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 1:
            return _clean_path_text(text[1:end])
    lowered = text.lower()
    exe_idx = lowered.find(".exe")
    if exe_idx >= 0:
        return _clean_path_text(text[: exe_idx + 4])
    return _clean_path_text(text)


def _wegame_registry_candidates() -> list[Path]:
    if sys.platform != "win32":
        return []
    try:
        import winreg
    except ImportError:
        return []

    found: list[Path] = []
    for hive, subkey, val_name in (
        (winreg.HKEY_CLASSES_ROOT, r"wegame\shell\open\command", ""),
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeGame", "InstallPath"),
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeGame", "Path"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Tencent\WeGame", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Tencent\WeGame", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Tencent\WeGame", "Path"),
    ):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                raw = str(winreg.QueryValueEx(key, val_name)[0] or "")
        except (OSError, ValueError):
            continue
        cleaned = _extract_command_exe_path(raw)
        if not cleaned:
            continue
        p = Path(cleaned)
        if p.suffix.lower() == ".exe":
            found.append(p)
        else:
            found.append(p / "wegame.exe")
    return found


def _wegame_common_candidates() -> list[Path]:
    if sys.platform != "win32":
        return []
    candidates: list[Path] = []
    for letter in "CDEFG":
        drive = Path(f"{letter}:\\")
        try:
            if not drive.exists():
                continue
        except OSError:
            continue
        for rel in (
            r"Program Files\WeGame\wegame.exe",
            r"Program Files (x86)\WeGame\wegame.exe",
            r"WeGame\wegame.exe",
        ):
            candidates.append(drive / rel)
    return candidates


def resolve_wegame_exe_path() -> str:
    """定位本机 WeGame 主程序 (`wegame.exe`) 路径，未找到返回空字符串。"""
    running = find_running_game_path(WEGAME_EXE_NAMES)
    if running:
        return running
    candidates = [*_wegame_registry_candidates(), *_wegame_common_candidates()]
    return _existing_exe_file(candidates, allowed_names=WEGAME_EXE_NAMES)


def _game_root_for_path(path_or_dir: str | os.PathLike[str]) -> Path | None:
    cleaned = _clean_path_text(path_or_dir)
    if not cleaned:
        return None
    p = Path(cleaned).expanduser()
    if p.suffix.lower() == ".exe":
        if p.parent.name.casefold() == "wegamelauncher":
            return p.parent.parent
        return p.parent
    if p.name.casefold() == "wegamelauncher":
        return p.parent
    return p


def _wegame_launcher_for_game(path_or_dir: str | os.PathLike[str]) -> str:
    root = _game_root_for_path(path_or_dir)
    if root is None:
        return ""
    return _existing_exe_file(
        [root / "WeGameLauncher" / "launcher.exe"],
        allowed_names=LAUNCHER_EXE_NAMES,
    )


def is_wegame_install(path_or_dir: str | os.PathLike[str]) -> bool:
    """判断给定游戏路径/目录是否为国服 WeGame/Rail 版本。"""
    cleaned = _clean_path_text(path_or_dir)
    if not cleaned:
        return False
    p = Path(cleaned).expanduser()
    if p.name.casefold() in {name.casefold() for name in DEFAULT_LAUNCHER_EXES}:
        return True
    root = _game_root_for_path(p)
    if root is None:
        return False
    try:
        return bool(
            _wegame_launcher_for_game(root)
            or (root / "rail_files" / "rail_game_identify.json").is_file()
            or (root / "rail_files").is_dir()
        )
    except OSError:
        return False


def is_launcher_exe_path(path_or_dir: str | os.PathLike[str] | None) -> bool:
    cleaned = _clean_path_text(path_or_dir)
    if not cleaned:
        return False
    name = Path(cleaned).name.casefold()
    return name in {item.casefold() for item in DEFAULT_LAUNCHER_EXES}


def _prefer_launcher_for_candidate(candidate_exe: str) -> str:
    if is_launcher_exe_path(candidate_exe):
        return candidate_exe
    mini_launcher = _wegame_launcher_for_game(candidate_exe)
    if mini_launcher:
        return mini_launcher
    if is_wegame_install(candidate_exe):
        wegame_exe = resolve_wegame_exe_path()
        if wegame_exe:
            return wegame_exe
    return candidate_exe


def resolve_game_exe_path(
    running_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    config_path: Path | None = None,
) -> str:
    """按优先级解析有效的游戏本体 (`nikke.exe`) 路径，找不到时返回空字符串。"""
    source_env = env if env is not None else os.environ
    env_override = _clean_path_text(source_env.get(ENV_GAME_PATH, ""))
    if env_override:
        hit = _existing_exe_file([env_override], allow_custom_exe_name=True)
        if hit:
            return hit

    cfg_override = _configured_override_path(config_path)
    if cfg_override:
        hit = _existing_exe_file([cfg_override], allow_custom_exe_name=True)
        if hit:
            return hit

    running_hit = find_running_game_path()
    if running_hit:
        return running_hit

    candidates: list[Path | str] = []
    if running_path:
        rp = Path(_clean_path_text(running_path))
        candidates.append(rp)
        candidates.append(rp.parent / "nikke.exe")
    candidates.extend(_registry_candidates())
    candidates.extend(_common_candidates())
    return _existing_exe_file(candidates)


def resolve_launcher_exe_path(
    running_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    config_path: Path | None = None,
) -> str:
    """优先解析启动器 (`WeGameLauncher\\launcher.exe` / `wegame.exe`)；无 WeGame 环境时回退到 `nikke.exe`。"""
    source_env = env if env is not None else os.environ
    launcher_override = _clean_path_text(source_env.get(ENV_LAUNCHER_PATH, ""))
    if launcher_override:
        hit = _existing_exe_file([launcher_override], allow_custom_exe_name=True)
        if hit:
            return hit

    env_override = _clean_path_text(source_env.get(ENV_GAME_PATH, ""))
    if env_override:
        hit = _existing_exe_file([env_override], allow_custom_exe_name=True)
        if hit:
            return _prefer_launcher_for_candidate(hit)

    cfg_override = _configured_override_path(config_path)
    if cfg_override:
        hit = _existing_exe_file([cfg_override], allow_custom_exe_name=True)
        if hit:
            return _prefer_launcher_for_candidate(hit)

    if running_path:
        launcher_from_running = _wegame_launcher_for_game(running_path)
        if launcher_from_running:
            return launcher_from_running
        if is_launcher_exe_path(running_path):
            hit = _existing_exe_file([running_path], allow_custom_exe_name=True)
            if hit:
                return hit

    game_hit = resolve_game_exe_path(
        running_path=running_path,
        env=env,
        config_path=config_path,
    )
    if game_hit:
        return _prefer_launcher_for_candidate(game_hit)
    return ""


def calculate_pc_exe_path(running_path: str | os.PathLike[str] | None = None) -> str | None:
    """供 ok-script DeviceManager 调用的启动路径回调；国服优先拉起 WeGame 启动器。"""
    resolved = resolve_launcher_exe_path(running_path=running_path)
    return resolved or None
