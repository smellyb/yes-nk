"""YES-NK 应用组合根配置（完全对齐 YES-BD2 的 ok-script config 规范）。

支持自动加载从 Web 配套工作台导出的 `yes_nk_config.json` 覆盖项，
并集成 HDR WGC 截图还原、纯 GDI BitBlt 兼容补丁、OpenVINO OCR 内存上限、
启动看门狗、主窗口几何防抖、分身防点亮屏幕、定时静默弹窗抑制、
自定义 NikkeInteraction 与 scene 状态机注册。
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
from typing import Any

from yes_nk import __version__
from yes_nk.compat.runtime_env import ensure_ok_runtime_on_path

ensure_ok_runtime_on_path()

from yes_nk.capture.hdr_wgc import install as install_hdr_aware_capture
from yes_nk.compat.bitblt_gdi import install as install_plain_gdi_bitblt
from yes_nk.compat.elevate import allow_game_start_in_clone
from yes_nk.compat.main_window_geometry import install_main_window_geometry_debounce
from yes_nk.compat.ocr_memory import install_ocr_memory_cap, install_onnxruntime_thread_cap
from yes_nk.compat.quiet_scheduled_open import install as install_quiet_scheduled_open
from yes_nk.compat.start_watchdog import install_start_watchdog
from yes_nk.compat.startup_speed import install as install_startup_speed
from yes_nk.compat.wegame_guard import enable_wegame_launch_guard
from yes_nk.compat.windows_graphics import (
    WGC_MIN_CAPTURE_SIZE,
    enable_windows_10_wgc,
    install_ocr_init_atexit_join,
)
from yes_nk.game_path import calculate_pc_exe_path
from yes_nk.interaction.NikkeInteraction import NikkeInteraction
from yes_nk.interaction.synthetic_touch import SyntheticTouchInteraction
from yes_nk.process_feature import process_feature
from yes_nk.utils import wait_settings
from yes_nk.utils.desktop_clone import (
    DesktopCloneConfig,
    resolve_ok_interaction_class,
    validate_run_mode,
)
from yes_nk.utils.keep_awake import install_clone_display_cap

if getattr(sys, "frozen", False):
    PROJECT_ROOT = Path(sys.executable).resolve().parent
    RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT)).resolve()
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    RESOURCE_ROOT = PROJECT_ROOT

USER_OVERRIDE_CONFIG = PROJECT_ROOT / "yes_nk_config.json"
LOGS_DIR = PROJECT_ROOT / "logs"

DEFAULT_CAPTURE_METHODS: tuple[str, ...] = ("WGC", "BitBlt_RenderFull", "ForegroundBitBlt")
_VALID_CAPTURE_METHODS: dict[str, str] = {
    "wgc": "WGC",
    "bitblt_renderfull": "BitBlt_RenderFull",
    "bitblt": "BitBlt",
    "foregroundbitblt": "ForegroundBitBlt",
    "dxgi": "DXGI",
    "adb": "ADB",
}


def install_runtime_compat() -> dict[str, bool]:
    """按 YES-BD2 顺序安全装配全部截图/WGC/GDI/OCR/WeGame/看门狗/分身兼容补丁（无 ok 时不报错）。"""
    results: dict[str, bool] = {}
    for name, fn in (
        ("wgc", enable_windows_10_wgc),
        ("bitblt_gdi", install_plain_gdi_bitblt),
        ("hdr_wgc", install_hdr_aware_capture),
        ("ocr_memory", install_ocr_memory_cap),
        ("ocr_threads", install_onnxruntime_thread_cap),
        ("ocr_atexit", install_ocr_init_atexit_join),
        ("startup_speed", install_startup_speed),
        ("wegame_guard", enable_wegame_launch_guard),
        ("clone_game_start", allow_game_start_in_clone),
        ("start_watchdog", install_start_watchdog),
        ("main_window_geometry", install_main_window_geometry_debounce),
        ("clone_display_cap", install_clone_display_cap),
        ("quiet_scheduled_open", install_quiet_scheduled_open),
    ):
        try:
            outcome = fn()
            results[name] = True if outcome is None else bool(outcome)
        except Exception:
            results[name] = False
    return results


def load_user_overrides(config_path: Path = USER_OVERRIDE_CONFIG) -> dict[str, Any]:
    """加载 Web 工作台或桌面客户端导出的 yes_nk_config.json（若不存在则返回空字典）。"""
    if not config_path.exists():
        return {}
    try:
        return json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def build_desktop_clone_config(overrides: dict[str, Any]) -> DesktopCloneConfig:
    dc = overrides.get("desktop_clone", {})
    return DesktopCloneConfig(
        run_mode=validate_run_mode(str(dc.get("run_mode", "desktop_clone"))),
        desktop_name=str(dc.get("desktop_name", "YES_NK_Desktop")),
        switch_hotkey=str(dc.get("switch_hotkey", "Ctrl+Alt+F12")),
        auto_close_desktop_on_exit=bool(dc.get("auto_close_desktop_on_exit", True)),
        launch_explorer_in_clone=bool(dc.get("launch_explorer_in_clone", False)),
        prefer_borderless_1080p=bool(dc.get("prefer_borderless_1080p", True)),
        game_exe_path=str(dc.get("game_exe_path", "")),
    )


GENERIC_WINDOW_TITLES = frozenset(
    {"", "nikke", "胜利女神：新的希望", "auto", "自动", "自动识别"}
)


def resolve_windows_title_filter(raw_title: Any) -> str | None:
    """将泛化窗口标题归一化为 None（改由 exe 匹配），避免写死导致国服/国际服互相漏检。"""
    cleaned = str(raw_title or "").strip()
    if cleaned.casefold() in GENERIC_WINDOW_TITLES:
        return None
    return cleaned


def resolve_windows_interactions(run_mode: str, interaction_backend: str = "") -> list[Any]:
    """对齐 YES-BD2：默认使用自定义 NikkeInteraction，支持显式切换 synthetic_touch 或 foreground_compat。"""
    backend = str(interaction_backend or "").strip().lower()
    if backend in ("synthetic_touch", "wm_pointer"):
        return [SyntheticTouchInteraction]
    if validate_run_mode(run_mode) == "foreground_compat":
        return [resolve_ok_interaction_class("foreground_compat")]
    return [NikkeInteraction]


def resolve_template_threshold(raw_value: Any, default: float = 0.7) -> float:
    """从 yes_nk_config.json 读取合法模板阈值（0.30~0.99），非法值回退默认。"""
    if isinstance(raw_value, bool) or raw_value is None:
        return default
    try:
        value = float(raw_value)
    except (TypeError, ValueError):
        return default
    if 0.3 <= value <= 0.99:
        return value
    return default


def resolve_capture_methods(raw_value: Any) -> list[str]:
    """解析 client.captureMethod 覆盖项（支持列表或 'WGC + BitBlt_RenderFull' 字符串），保留 ForegroundBitBlt 兜底。"""
    tokens: list[str] = []
    if isinstance(raw_value, (list, tuple)):
        tokens = [str(item or "").strip() for item in raw_value]
    elif isinstance(raw_value, str):
        tokens = [part.strip() for part in re.split(r"[+,/|]+", raw_value) if part.strip()]

    resolved: list[str] = []
    for token in tokens:
        canonical = _VALID_CAPTURE_METHODS.get(token.lower())
        if canonical and canonical not in resolved:
            resolved.append(canonical)
    if not resolved:
        return list(DEFAULT_CAPTURE_METHODS)
    if "ForegroundBitBlt" not in resolved:
        resolved.append("ForegroundBitBlt")
    return resolved


def resolve_start_timeout(default: int = 120) -> int:
    """读取 wait_settings 中的打开游戏超时（默认 180 秒），读取异常时回退 default。"""
    try:
        value = int(wait_settings.get(wait_settings.START_TIMEOUT))
        if value > 0:
            return value
    except Exception:
        pass
    return default


install_runtime_compat()

_overrides = load_user_overrides()
desktop_clone_config = build_desktop_clone_config(_overrides)
_client_overrides = _overrides.get("client", {}) if isinstance(_overrides.get("client"), dict) else {}

config: dict[str, Any] = {
    "custom_tasks": True,
    "debug": False,
    "check_mutex": False,
    "use_gui": True,
    "config_folder": str((PROJECT_ROOT / "configs").as_posix()),
    "gui_icon": str((RESOURCE_ROOT / "assets" / "icon.png").as_posix()),
    "gui_title": "YES-NK — 胜利女神：新的希望 日常自动化",
    "version": __version__,
    "wait_until_before_delay": 0,
    "wait_until_check_delay": 0,
    "wait_until_settle_time": 0,
    "ocr": {
        "default": {
            "lib": "onnxocr",
            "params": {
                "use_openvino": True,
                "use_npu": False,
            },
        },
    },
    # 针对 1080P 显示器双轨适配：
    # - 桌面分身内推荐使用 1920x1080 无边框全屏 (1:1 零缩放)
    # - 1080P 主桌面窗口化推荐使用 1600x900 或 1280x720 (严格 16:9 等比缩放)
    "supported_resolution": {
        "ratio": "16:9",
        "min_size": WGC_MIN_CAPTURE_SIZE,
        "resize_to": [(1920, 1080), (1600, 900), (1280, 720)],
    },
    "template_matching": {
        "coco_feature_json": str((RESOURCE_ROOT / "assets" / "result.json").as_posix()),
        "default_horizontal_variance": 0.002,
        "default_vertical_variance": 0.002,
        "default_threshold": resolve_template_threshold(_client_overrides.get("templateThreshold"), 0.7),
        "feature_processor": process_feature,
    },
    "windows": {
        "exe": ["nikke.exe", "NIKKE.exe"],
        "title": resolve_windows_title_filter(_client_overrides.get("windowTitle", "")),
        "calculate_pc_exe_path": calculate_pc_exe_path,
        "hwnd_class": None,
        "interaction": resolve_windows_interactions(
            desktop_clone_config.run_mode,
            str(_client_overrides.get("interactionBackend", "")),
        ),
        "capture_method": resolve_capture_methods(_client_overrides.get("captureMethod")),
        "can_bit_blt_flip": False,
        "check_hdr": False,
        "force_no_hdr": False,
        "require_bg": True,
        "force_no_dpi_scaling": True,
    },
    "start_timeout": resolve_start_timeout(120),
    "window_size": {
        "width": 1200,
        "height": 760,
        "min_width": 960,
        "min_height": 640,
    },
    "log_file": "logs/yes-nk.log",
    "error_log_file": "logs/yes-nk_error.log",
    "screenshots_folder": "screenshots",
    "my_app": [
        "yes_nk.globals",
        "Globals",
    ],
    "onetime_tasks": [
        ["yes_nk.tasks.DailyTask", "DailyTask"],
        ["yes_nk.tasks.AutoLoginTask", "AutoLoginTask"],
        ["yes_nk.tasks.MailTask", "MailTask"],
        ["yes_nk.tasks.FriendPointTask", "FriendPointTask"],
        ["yes_nk.tasks.OutpostDefenseTask", "OutpostDefenseTask"],
        ["yes_nk.tasks.DispatchTask", "DispatchTask"],
        ["yes_nk.tasks.CashShopFreeTask", "CashShopFreeTask"],
        ["yes_nk.tasks.ShopTask", "ShopTask"],
        ["yes_nk.tasks.SocialRecruitTask", "SocialRecruitTask"],
        ["yes_nk.tasks.AdviseGiftTask", "AdviseGiftTask"],
        ["yes_nk.tasks.EquipmentUpgradeTask", "EquipmentUpgradeTask"],
        ["yes_nk.tasks.LoopRoomAndSyncTask", "LoopRoomAndSyncTask"],
        ["yes_nk.tasks.LiberationTask", "LiberationTask"],
        ["yes_nk.tasks.InterceptionTask", "InterceptionTask"],
        ["yes_nk.tasks.SimulationRoomTask", "SimulationRoomTask"],
        ["yes_nk.tasks.ArenaTask", "ArenaTask"],
        ["yes_nk.tasks.TribeTowerTask", "TribeTowerTask"],
        ["yes_nk.tasks.RaidAndCoopTasks", "CoopOperationTask"],
        ["yes_nk.tasks.RaidAndCoopTasks", "SoloRaidTask"],
        ["yes_nk.tasks.RaidAndCoopTasks", "UnionRaidTask"],
        ["yes_nk.tasks.EventStoryTask", "EventStoryTask"],
        ["yes_nk.tasks.DailyMissionTask", "DailyMissionTask"],
        ["yes_nk.tasks.PassRewardTask", "PassRewardTask"],
    ],
    "trigger_tasks": [
        ["yes_nk.tasks.PopupGuardTrigger", "PopupGuardTrigger"],
    ],
    "scene": [
        "yes_nk.scene.NikkeScene",
        "NikkeScene",
    ],
}
