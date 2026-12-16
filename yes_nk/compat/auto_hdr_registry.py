"""Windows DirectX UserGpuPreferences 单游戏 AutoHDR 查询与显式控制工具（纯 stdlib）。"""

from __future__ import annotations

import os
from typing import Literal

USER_GPU_PREFERENCES_SUBKEY = r"Software\Microsoft\DirectX\UserGpuPreferences"
AUTO_HDR_ENABLE_CODE = "2097"
AUTO_HDR_DISABLE_CODE = "2096"


def parse_gpu_preferences(raw: str) -> dict[str, str]:
    """解析 DirectX UserGpuPreferences 注册表项的分号分隔键值对。"""
    result: dict[str, str] = {}
    for item in str(raw or "").split(";"):
        part = item.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        key = k.strip()
        if key:
            result[key] = v.strip()
    return result


def format_gpu_preferences(settings: dict[str, str]) -> str:
    """将键值映射序列化为 DirectX UserGpuPreferences 标准分号结尾字符串。"""
    if not settings:
        return ""
    return ";".join(f"{k}={v}" for k, v in settings.items()) + ";"


def get_game_auto_hdr(game_path: str) -> Literal["enable", "disable", "unset"]:
    """读取指定游戏可执行文件在 HKCU 下的 Windows AutoHDR 状态；非 Windows 或未设置返回 unset。"""
    cleaned = str(game_path or "").strip()
    if not cleaned:
        return "unset"
    if not os.path.isabs(cleaned):
        raise ValueError(f"game_path must be an absolute path: {cleaned!r}")
    if os.name != "nt":
        return "unset"

    import winreg

    reg_key = os.path.normpath(cleaned)
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, USER_GPU_PREFERENCES_SUBKEY) as key:
            existing, _ = winreg.QueryValueEx(key, reg_key)
    except FileNotFoundError:
        return "unset"
    except OSError:
        return "unset"

    hdr_val = parse_gpu_preferences(str(existing)).get("AutoHDREnable")
    if hdr_val == AUTO_HDR_ENABLE_CODE:
        return "enable"
    if hdr_val == AUTO_HDR_DISABLE_CODE:
        return "disable"
    return "unset"


def set_game_auto_hdr(
    game_path: str,
    status: Literal["enable", "disable", "unset"] = "unset",
) -> None:
    """显式设置或取消指定游戏 exe 的 Windows AutoHDR 注册表项（保留同条其余 GPU 偏好）。"""
    cleaned = str(game_path or "").strip()
    if not os.path.isabs(cleaned):
        raise ValueError(f"game_path must be an absolute path: {cleaned!r}")
    if status not in ("enable", "disable", "unset"):
        raise ValueError(f"Invalid AutoHDR status: {status!r}")
    if os.name != "nt":
        return

    import winreg

    reg_key = os.path.normpath(cleaned)
    hdr_code = {
        "enable": AUTO_HDR_ENABLE_CODE,
        "disable": AUTO_HDR_DISABLE_CODE,
    }.get(status)

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, USER_GPU_PREFERENCES_SUBKEY) as key:
        try:
            existing, _ = winreg.QueryValueEx(key, reg_key)
        except FileNotFoundError:
            existing = ""
        settings = parse_gpu_preferences(str(existing))
        if status == "unset":
            if "AutoHDREnable" not in settings:
                return
            del settings["AutoHDREnable"]
            if settings:
                winreg.SetValueEx(key, reg_key, 0, winreg.REG_SZ, format_gpu_preferences(settings))
            else:
                try:
                    winreg.DeleteValue(key, reg_key)
                except FileNotFoundError:
                    pass
            return

        if hdr_code is not None:
            settings["AutoHDREnable"] = hdr_code
        winreg.SetValueEx(key, reg_key, 0, winreg.REG_SZ, format_gpu_preferences(settings))
