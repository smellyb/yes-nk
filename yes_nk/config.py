"""YES-NK 应用组合根配置（完全对齐 YES-BD2 的 ok-script config 规范）。

支持自动加载从 Web 配套工作台导出的 `yes_nk_config.json` 覆盖项，
并集成 HDR WGC 截图还原、纯 GDI BitBlt 兼容补丁、OpenVINO OCR 内存上限、
自定义 NikkeInteraction 与 scene 状态机注册。
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any

from yes_nk import __version__
from yes_nk.compat.runtime_env import ensure_ok_runtime_on_path

ensure_ok_runtime_on_path()

from yes_nk.capture.hdr_wgc import install as install_hdr_aware_capture
from yes_nk.compat.bitblt_gdi import install as install_plain_gdi_bitblt
from yes_nk.compat.ocr_memory import install_ocr_memory_cap
from yes_nk.compat.startup_speed import install as install_startup_speed
from yes_nk.compat.windows_graphics import WGC_MIN_CAPTURE_SIZE, enable_windows_10_wgc
from yes_nk.game_path import calculate_pc_exe_path
from yes_nk.interaction.NikkeInteraction import NikkeInteraction
from yes_nk.process_feature import process_feature
from yes_nk.utils.desktop_clone import (
    DesktopCloneConfig,
    resolve_ok_interaction_class,
    validate_run_mode,
)

if getattr(sys, "frozen", False):
    PROJECT_ROOT = Path(sys.executable).resolve().parent
    RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT)).resolve()
else:
    PROJECT_ROOT = Path(__file__).resolve().parent.parent
    RESOURCE_ROOT = PROJECT_ROOT

USER_OVERRIDE_CONFIG = PROJECT_ROOT / "yes_nk_config.json"
LOGS_DIR = PROJECT_ROOT / "logs"


def install_runtime_compat() -> dict[str, bool]:
    """按 YES-BD2 顺序安全装配截图/WGC/GDI/OCR 兼容补丁（无 ok 时不报错）。"""
    results: dict[str, bool] = {}
    for name, fn in (
        ("wgc", enable_windows_10_wgc),
        ("bitblt_gdi", install_plain_gdi_bitblt),
        ("hdr_wgc", install_hdr_aware_capture),
        ("ocr_memory", install_ocr_memory_cap),
        ("startup_speed", install_startup_speed),
    ):
        try:
            results[name] = bool(fn())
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


def resolve_windows_interactions(run_mode: str) -> list[Any]:
    """对齐 YES-BD2：桌面分身与后台模式优先使用自定义 NikkeInteraction，前台兼容使用 Pynput。"""
    if validate_run_mode(run_mode) == "foreground_compat":
        return [resolve_ok_interaction_class("foreground_compat")]
    return [NikkeInteraction]


install_runtime_compat()

_overrides = load_user_overrides()
desktop_clone_config = build_desktop_clone_config(_overrides)
_client_overrides = _overrides.get("client", {})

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
        "default_threshold": 0.7,
        "feature_processor": process_feature,
    },
    "windows": {
        "exe": ["nikke.exe", "NIKKE.exe"],
        "title": resolve_windows_title_filter(_client_overrides.get("windowTitle", "")),
        "calculate_pc_exe_path": calculate_pc_exe_path,
        "hwnd_class": None,
        "interaction": resolve_windows_interactions(desktop_clone_config.run_mode),
        "capture_method": ["WGC", "BitBlt_RenderFull", "ForegroundBitBlt"],
        "can_bit_blt_flip": False,
        "check_hdr": False,
        "force_no_hdr": False,
        "require_bg": True,
        "force_no_dpi_scaling": True,
    },
    "start_timeout": 120,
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
