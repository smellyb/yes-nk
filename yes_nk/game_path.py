"""国服/国际服 NIKKE 可执行文件路径解析（对齐 YES-BD2 src/game_path.py）。

用于响应 ok-script `windows.calculate_pc_exe_path` 回调：
- 优先读取 `YES_NK_GAME_PATH` 环境变量与 `yes_nk_config.json` 中手动设置的路径；
- 其次从当前正在运行的 `nikke.exe` 进程或常见 WeGame / 国际服安装目录与注册表探测；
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
ENV_GAME_PATH = "YES_NK_GAME_PATH"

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
                            except OSError:
                                pass
                            low = f"{subname} {disp}".lower()
                            if not any(tok in low for tok in ("nikke", "胜利女神")):
                                continue
                            for val_name in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                try:
                                    raw = _clean_path_text(winreg.QueryValueEx(sub, val_name)[0])
                                except OSError:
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
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def resolve_game_exe_path(
    running_path: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
    config_path: Path | None = None,
) -> str:
    """按优先级解析有效的游戏/启动器可执行路径，找不到时返回空字符串。"""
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


def calculate_pc_exe_path(running_path: str | os.PathLike[str] | None = None) -> str | None:
    """供 ok-script DeviceManager 调用的路径回调；找不到时返回 None。"""
    resolved = resolve_game_exe_path(running_path=running_path)
    return resolved or None
