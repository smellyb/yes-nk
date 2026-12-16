"""Windows 桌面客户端纯逻辑控制器（与 PySide6 解耦，便于跨平台单测）。

负责：
- 读写根目录 yes_nk_config.json（与 Web 工作台、DailyTask 和 yes_nk/config.py 100% 互通）；
- 同步全部 22 条 MaaNikke 转换流水线的开关与分组元数据；
- 对接与 YES-BD2 完全一致的 Windows Child Session 桌面分身自检、设定、打开、结束与一键还原；
- 校验 1080P 窗口客户区并触发 16:9 校准；
- 调度 MaaNikke 图像模板转换与 pipeline JSON 覆盖分析。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sys
from typing import Any

from tools.convert_maa_assets import (
    ConversionReport,
    PipelineMigrationReport,
    analyze_maa_pipeline_directory,
    convert_maa_directory_to_coco,
)
from yes_nk.config import PROJECT_ROOT, USER_OVERRIDE_CONFIG
from yes_nk.game_path import resolve_launcher_exe_path
from yes_nk.tasks.DailyTask import ALL_PIPELINE_SPECS
from yes_nk.utils import desktop_clone as clone
from yes_nk.utils.desktop_clone import (
    CloneCheck,
    DesktopCloneConfig,
    RunMode,
    WindowsDesktopCloneManager,
    resolve_ok_interaction_class,
    validate_run_mode,
)
from yes_nk.utils.window_1080p import (
    WindowGeometryReport,
    evaluate_client_geometry,
    find_nikke_hwnd,
    get_window_client_size,
    resize_client_to_16_9,
)

PIPELINE_CATEGORIES: tuple[str, ...] = (
    "启动与奖励",
    "商店相关",
    "日常养成",
    "副本挑战",
    "联盟与活动",
)

DEFAULT_DAILY_TOGGLES: dict[str, bool] = {
    key: default_enabled for key, _cat, default_enabled, _cls in ALL_PIPELINE_SPECS
}

BASIC_DAILY_KEYS: set[str] = {
    "邮箱一键领取",
    "好友友情点互赠",
    "前哨基地收菜与一举歼灭",
    "公告栏派遣收取与重派",
    "付费商店免费礼包领取",
    "道具商店每日采购",
    "每日任务与活跃奖励领取",
    "通行证 (PASS) 奖励领取",
}

TASK_UI_META: dict[str, dict[str, Any]] = {
    "启动登录与签到奖励": {
        "short_name": "启动登录",
        "icon": "log-in",
        "kind": "claim",
        "frequency": "daily",
        "pinyin": "qddl qdjl",
        "safety_note": "",
    },
    "邮箱一键领取": {
        "short_name": "收取邮箱",
        "icon": "mail",
        "kind": "claim",
        "frequency": "daily",
        "pinyin": "sqyx yxyj",
        "safety_note": "",
    },
    "好友友情点互赠": {
        "short_name": "好友点数",
        "icon": "users-round",
        "kind": "claim",
        "frequency": "daily",
        "pinyin": "hyds hyyq",
        "safety_note": "",
    },
    "前哨基地收菜与一举歼灭": {
        "short_name": "前哨防御",
        "icon": "shield",
        "kind": "claim",
        "frequency": "daily",
        "pinyin": "qsfy qsjd yjjm",
        "safety_note": "高危耗钻提示：若开启「使用钻石一举歼灭」，将消耗珠宝执行额外歼灭；默认仅执行每日 1 次免费一举歼灭。",
    },
    "公告栏派遣收取与重派": {
        "short_name": "派遣任务",
        "icon": "scroll-text",
        "kind": "grow",
        "frequency": "daily",
        "pinyin": "pqrw ggl",
        "safety_note": "",
    },
    "付费商店免费礼包领取": {
        "short_name": "付费免费礼包",
        "icon": "gift",
        "kind": "trade",
        "frequency": "daily",
        "pinyin": "ffmflb ffsd",
        "safety_note": "安全护栏已启用：仅领取明确标注「免费」的礼包档位，绝不触发付费金额或珠宝消费。",
    },
    "道具商店每日采购": {
        "short_name": "普通商店",
        "icon": "shopping-cart",
        "kind": "trade",
        "frequency": "daily",
        "pinyin": "ptsd djsd",
        "safety_note": "安全护栏提示：严禁耗钻刷新或购买普通商店商品，仅执行每日免费刷新与信用点折扣采购。",
    },
    "社交点招募（日常 1 抽）": {
        "short_name": "友情招募",
        "icon": "heart",
        "kind": "grow",
        "frequency": "daily",
        "pinyin": "yqzm sjdzm",
        "safety_note": "安全护栏已启用：仅在每日免费单抽或社交点数卡池招募，绝不动用珠宝、高级或普通招募券。",
    },
    "妮姬咨询与好感送礼": {
        "short_name": "妮姬咨询",
        "icon": "message-circle-heart",
        "kind": "grow",
        "frequency": "daily",
        "pinyin": "njzx hgsl",
        "safety_note": "库存消耗提示：若开启「顺带赠送 1 次好感礼物」，将消耗背包内的基础好感礼物库存。",
    },
    "装备升级（日常 1 次）": {
        "short_name": "装备强化",
        "icon": "hammer",
        "kind": "grow",
        "frequency": "daily",
        "pinyin": "zbqh zbsj",
        "safety_note": "安全策略：默认仅使用低阶强化素材升级 1 次未满级装备，绝不消耗珠宝或高阶企业共鸣材料。",
    },
    "同步器与循环室升级": {
        "short_name": "循环室同步器",
        "icon": "sparkles",
        "kind": "grow",
        "frequency": "daily",
        "pinyin": "xhstbq tbq xhs",
        "safety_note": "资源保护提示：「允许使用时间盒子道具」默认关闭，避免自动消耗囤积的资源箱子。",
    },
    "更生馆每日进度领取": {
        "short_name": "妮姬解放",
        "icon": "star",
        "kind": "grow",
        "frequency": "weekly",
        "pinyin": "njjf gsg",
        "safety_note": "安全护栏提示：仅领取已完成的解放任务点数，严禁消耗珠宝刷新或更换任务；全部角色解放后可关闭。",
    },
    "拦截战挑战与快速扫荡": {
        "short_name": "拦截战",
        "icon": "crosshair",
        "kind": "fight",
        "frequency": "daily",
        "pinyin": "ljz yclz",
        "safety_note": "",
    },
    "模拟室每日快速通关": {
        "short_name": "模拟室",
        "icon": "gamepad-2",
        "kind": "fight",
        "frequency": "daily",
        "pinyin": "mns",
        "safety_note": "",
    },
    "竞技场（新人 + 特殊 + 冠军）": {
        "short_name": "竞技场",
        "icon": "swords",
        "kind": "fight",
        "frequency": "daily",
        "pinyin": "jjc xr ts gj",
        "safety_note": "安全护栏已启用：仅使用免费刷新与免费挑战次数，检测到耗钻弹窗立刻中止。",
    },
    "无限之塔（企业塔每日推进）": {
        "short_name": "无限之塔",
        "icon": "castle",
        "kind": "fight",
        "frequency": "daily",
        "pinyin": "wxzt qvt",
        "safety_note": "",
    },
    "协同作战自动匹配": {
        "short_name": "协同作战",
        "icon": "link-2",
        "kind": "week",
        "frequency": "event",
        "pinyin": "xtzz",
        "safety_note": "",
    },
    "单人突击每日快速战斗": {
        "short_name": "单人突击",
        "icon": "sword",
        "kind": "week",
        "frequency": "event",
        "pinyin": "drtj",
        "safety_note": "",
    },
    "联盟突袭 (Beta)": {
        "short_name": "联盟突袭",
        "icon": "flame",
        "kind": "week",
        "frequency": "event",
        "pinyin": "lmtx",
        "safety_note": "",
    },
    "大型活动刷取与签到": {
        "short_name": "活动关卡",
        "icon": "calendar-range",
        "kind": "week",
        "frequency": "event",
        "pinyin": "hdgk dxhd",
        "safety_note": "",
    },
    "每日任务与活跃奖励领取": {
        "short_name": "每日任务",
        "icon": "list-checks",
        "kind": "claim",
        "frequency": "daily",
        "pinyin": "mrrw hyjl",
        "safety_note": "",
    },
    "通行证 (PASS) 奖励领取": {
        "short_name": "通行证奖励",
        "icon": "ticket",
        "kind": "claim",
        "frequency": "daily",
        "pinyin": "txzjl pass",
        "safety_note": "",
    },
}

_PIPELINE_SPEC_BY_KEY: dict[str, tuple[str, bool, Any]] = {
    key: (cat, default_enabled, task_cls)
    for key, cat, default_enabled, task_cls in ALL_PIPELINE_SPECS
}


def get_task_ui_meta(key: str) -> dict[str, Any]:
    """返回指定任务流水线的完整 UI 展示元数据（短名、Lucide 图标、语义分类、周期、拼音、安全提示）。"""
    spec = _PIPELINE_SPEC_BY_KEY.get(key)
    category = spec[0] if spec else "日常养成"
    default_enabled = spec[1] if spec else False
    raw = TASK_UI_META.get(key, {})
    return {
        "key": key,
        "category": category,
        "default_enabled": default_enabled,
        "short_name": str(raw.get("short_name") or key),
        "icon": str(raw.get("icon") or "circle-dashed"),
        "kind": str(raw.get("kind") or "plain"),
        "frequency": str(raw.get("frequency") or "daily"),
        "pinyin": str(raw.get("pinyin") or ""),
        "safety_note": str(raw.get("safety_note") or ""),
    }


def filter_tasks(
    query: str = "",
    category: str = "全部",
    frequency: str | None = None,
) -> list[str]:
    """按搜索词（支持中文名/短名/拼音首字母）、分类与周期过滤 22 条任务流水线。"""
    q = str(query or "").strip().casefold()
    cat_filter = str(category or "全部").strip()
    freq_filter = str(frequency).strip().casefold() if frequency else None
    if freq_filter in ("", "全部", "all"):
        freq_filter = None

    matched: list[str] = []
    for key, cat, _default_enabled, _cls in ALL_PIPELINE_SPECS:
        if cat_filter and cat_filter != "全部" and cat != cat_filter:
            continue
        meta = get_task_ui_meta(key)
        if freq_filter and meta["frequency"].casefold() != freq_filter:
            continue
        if q:
            haystack = " ".join(
                (key, meta["short_name"], meta["pinyin"], cat)
            ).casefold()
            if q not in haystack:
                continue
        matched.append(key)
    return matched


def get_grouped_pipelines() -> dict[str, list[tuple[str, bool]]]:
    """按 5 大类别返回全部 22 条流水线供桌面客户端分组渲染。"""
    grouped: dict[str, list[tuple[str, bool]]] = {cat: [] for cat in PIPELINE_CATEGORIES}
    for key, cat, default_enabled, _cls in ALL_PIPELINE_SPECS:
        grouped.setdefault(cat, []).append((key, default_enabled))
    return grouped


@dataclass
class DesktopLauncherState:
    run_mode: RunMode = "desktop_clone"
    desktop_name: str = "YES_NK_Desktop"
    switch_hotkey: str = "Minimize / Tray"
    window_title: str = ""
    resolution: str = "1920x1080"
    prefer_borderless_1080p: bool = True
    auto_close_desktop_on_exit: bool = False
    game_exe_path: str = ""
    ocr_confidence: float = 0.78
    template_threshold: float = 0.82
    theme_mode: str = "light"  # "light" (淡紫) | "dark" (深色)
    autorun_enabled: bool = False
    autorun_in_clone: bool = True
    record_frames: bool = False
    daily_toggles: dict[str, bool] | None = None

    def __post_init__(self) -> None:
        if self.daily_toggles is None:
            self.daily_toggles = dict(DEFAULT_DAILY_TOGGLES)


@dataclass(frozen=True)
class CloneLaunchOutcome:
    ok: bool
    status: str  # "opened" | "unsupported" | "need_setup" | "service_disabled" | "service_missing" | "hello_only" | "main_session_conflict" | "declined" | "blocked"
    message: str


class DesktopClientController:
    """桌面客户端业务状态与文件持久化控制器。"""

    def __init__(self, config_path: Path = USER_OVERRIDE_CONFIG) -> None:
        self.config_path = config_path
        self.state = self.load_state()

    def load_state(self) -> DesktopLauncherState:
        state = DesktopLauncherState()
        if not self.config_path.exists():
            return state
        try:
            data = json.loads(self.config_path.read_text(encoding="utf-8"))
        except Exception:
            return state

        dc = data.get("desktop_clone", {})
        client = data.get("client", {})
        ui = data.get("ui", {})
        state.run_mode = validate_run_mode(str(dc.get("run_mode", state.run_mode)))
        state.desktop_name = str(dc.get("desktop_name", state.desktop_name))
        state.switch_hotkey = str(dc.get("switch_hotkey", state.switch_hotkey))
        state.prefer_borderless_1080p = bool(
            dc.get("prefer_borderless_1080p", state.prefer_borderless_1080p)
        )
        state.auto_close_desktop_on_exit = bool(
            dc.get("auto_close_desktop_on_exit", state.auto_close_desktop_on_exit)
        )
        state.game_exe_path = str(dc.get("game_exe_path", state.game_exe_path))
        raw_title = str(client.get("windowTitle", state.window_title) or "").strip()
        state.window_title = (
            ""
            if raw_title.casefold() in {"nikke", "胜利女神：新的希望", "auto", "自动", "自动识别"}
            else raw_title
        )
        state.resolution = str(client.get("resolution", state.resolution))
        state.ocr_confidence = float(client.get("ocrConfidence", state.ocr_confidence))
        state.template_threshold = float(
            client.get("templateThreshold", state.template_threshold)
        )
        saved_theme = str(ui.get("theme_mode", state.theme_mode))
        state.theme_mode = "dark" if saved_theme == "dark" else "light"
        state.autorun_enabled = bool(ui.get("autorun_enabled", state.autorun_enabled))
        state.autorun_in_clone = bool(ui.get("autorun_in_clone", state.autorun_in_clone))
        state.record_frames = bool(ui.get("record_frames", state.record_frames))

        saved_daily = data.get("daily_toggles", {})
        if isinstance(saved_daily, dict):
            for key in DEFAULT_DAILY_TOGGLES:
                if key in saved_daily:
                    state.daily_toggles[key] = bool(saved_daily[key])  # type: ignore[index]
        return state

    def save_state(self) -> Path:
        """将当前桌面客户端配置写回 yes_nk_config.json 供 ok-script 运行时读取。"""
        dc_cfg = DesktopCloneConfig(
            run_mode=self.state.run_mode,
            desktop_name=self.state.desktop_name,
            switch_hotkey=self.state.switch_hotkey,
            auto_close_desktop_on_exit=self.state.auto_close_desktop_on_exit,
            prefer_borderless_1080p=self.state.prefer_borderless_1080p,
            game_exe_path=self.state.game_exe_path,
        )
        payload: dict[str, Any] = {
            "project": "YES-NK",
            "framework": "ok-script",
            "target_game": "胜利女神：新的希望 (国服 PC / WeGame)",
            "desktop_clone": {
                "run_mode": dc_cfg.run_mode,
                "desktop_name": dc_cfg.sanitized_desktop_name(),
                "switch_hotkey": dc_cfg.switch_hotkey,
                "auto_close_desktop_on_exit": dc_cfg.auto_close_desktop_on_exit,
                "prefer_borderless_1080p": dc_cfg.prefer_borderless_1080p,
                "game_exe_path": dc_cfg.game_exe_path,
                "resolved_interaction": resolve_ok_interaction_class(dc_cfg.run_mode),
            },
            "client": {
                "exe": "nikke.exe",
                "windowTitle": self.state.window_title,
                "resolution": self.state.resolution,
                "captureMethod": "WGC + BitBlt_RenderFull",
                "ocrEngine": "RapidOCR (ok-script 内置)",
                "ocrConfidence": self.state.ocr_confidence,
                "templateThreshold": self.state.template_threshold,
                "autoReturnLobby": True,
            },
            "ui": {
                "theme_mode": self.state.theme_mode,
                "autorun_enabled": self.state.autorun_enabled,
                "autorun_in_clone": self.state.autorun_in_clone,
                "record_frames": self.state.record_frames,
            },
            "daily_toggles": dict(self.state.daily_toggles or DEFAULT_DAILY_TOGGLES),
        }
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        self.config_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return self.config_path

    def build_ok_launch_argv(self, debug: bool = False) -> list[str]:
        """构造拉起 main.py (ok-script 核心) 的命令行参数。"""
        if getattr(sys, "frozen", False):
            base = [sys.executable, "--ok-core"]
        else:
            base = [sys.executable, str(PROJECT_ROOT / "main.py")]

        if self.state.run_mode == "desktop_clone":
            base.append("--desktop-clone")
        if debug:
            base.append("--debug")
        if self.state.record_frames:
            base.append("--record-frames")
        return base

    def check_clone_environment(self) -> list[CloneCheck]:
        return clone.check_this_pc()

    def run_clone_setup(self, undo: bool = False, allow_rdp: bool = False) -> bool:
        return clone.run_setup(undo=undo, allow_rdp=allow_rdp)

    def fix_remote_desktop_service(self) -> bool:
        return clone.enable_remote_desktop_service()

    def fix_windows_hello(self) -> bool:
        return clone.turn_off_hello_only()

    def open_clone_folder(self) -> bool:
        return clone.open_clone_folder()

    def end_clone_desktop(self) -> bool:
        return clone.end_clone()

    def launch_in_clone_desktop(
        self,
        launch_tool: bool = True,
        debug: bool = False,
        task_name: str = "全量日常一条龙",
        run_mode: str | None = None,
        conflict_policy: str = "ignore",
    ) -> CloneLaunchOutcome:
        """与 YES-BD2「在桌面分身跑」完全一致的前置检查、投递工单与启动流程。"""
        from yes_nk.gui.shell import clone_flow

        self.state.run_mode = "desktop_clone"
        self.save_state()

        if sys.platform != "win32" or not clone.supported():
            return CloneLaunchOutcome(
                ok=False,
                status="unsupported",
                message="桌面分身需要 Windows 10/11 专业版、企业版或教育版（家庭版不支持，请改用「后台窗口消息模式」）。",
            )

        if not clone.ready():
            if clone.viewer_removed():
                msg = (
                    "检测到 CloneDesktop.exe 不见了（常见于 360 / 火绒误删）。"
                    "请先将分身文件夹加入杀毒信任，再点击「第一次设定」重新建立。"
                )
            else:
                msg = "尚未完成桌面分身「第一次设定」（编译分身窗口并开启 Windows 子会话）。"
            return CloneLaunchOutcome(ok=False, status="need_setup", message=msg)

        svc = clone.remote_desktop_service()
        if svc == "missing":
            return CloneLaunchOutcome(
                ok=False,
                status="service_missing",
                message="本机缺少「远程桌面服务 (TermService)」（精简版系统），无法使用桌面分身，请改用主桌面后台模式。",
            )
        if svc == "disabled":
            return CloneLaunchOutcome(
                ok=False,
                status="service_disabled",
                message="Windows 的「远程桌面服务」已被禁用，桌面分身依赖它来建立本地子会话。",
            )

        if clone.hello_only():
            return CloneLaunchOutcome(
                ok=False,
                status="hello_only",
                message="当前微软账户开启了「仅允许 Windows Hello 登录」，会拦截分身密码登录。",
            )

        if launch_tool and conflict_policy in {"ask", "close"}:
            conflicts = clone.main_session_conflicts()
            if conflicts:
                names = "、".join(dict.fromkeys(item["name"] for item in conflicts))
                if conflict_policy == "ask":
                    return CloneLaunchOutcome(
                        ok=False,
                        status="main_session_conflict",
                        message=(
                            f"检测到主桌面正在运行 {names}。国服 NIKKE 需要先登录 WeGame 才能正常打开，"
                            "而主桌面运行的 WeGame/游戏会占用单开与缓存锁，导致分身内无法正常登录或拉起游戏。"
                        ),
                    )
                clone.close_main_session_conflicts()

        move_uri = self.state.game_exe_path or resolve_launcher_exe_path() or None
        rec = bool(self.state.record_frames)
        if launch_tool:
            opened, flow_msg = clone_flow.open_clone_for_task(
                task_name,
                run_mode=run_mode,
                debug=debug,
                move_uri=move_uri,
                record_frames=rec,
            )
        else:
            opened = clone.open_viewer(
                launch_tool=False,
                debug=debug,
                move_uri=move_uri,
                record_frames=rec,
            )
            flow_msg = ""

        if opened:
            return CloneLaunchOutcome(
                ok=True,
                status="opened",
                message=(
                    flow_msg
                    or "已打开 YES-NK 桌面分身窗口（1920×1080 独立窗口，最小化也会继续跑）。"
                    "首次使用请输入 Windows 账户密码（非 PIN）并勾选「记住」。"
                ),
            )

        why = clone.open_failure.get("why", "blocked")
        if why == "declined":
            return CloneLaunchOutcome(
                ok=False,
                status="declined",
                message="未在 Windows 管理员确认框中点击「是」，已取消打开桌面分身。",
            )
        return CloneLaunchOutcome(
            ok=False,
            status="blocked",
            message=(
                f"无法启动 CloneDesktop.exe（可能被杀毒软件拦截）。"
                f"请将 {clone.DATA_DIR} 加入信任区后点击「第一次设定」重试。"
            ),
        )

    def find_nikke_window_hwnd(self) -> int:
        return find_nikke_hwnd(self.state.window_title)

    def inspect_live_window(self, dpi_scale_percent: int = 100) -> WindowGeometryReport:
        hwnd = self.find_nikke_window_hwnd()
        if hwnd <= 0:
            return evaluate_client_geometry(0, 0, dpi_scale_percent)
        size = get_window_client_size(hwnd)
        if not size:
            return evaluate_client_geometry(0, 0, dpi_scale_percent)
        return evaluate_client_geometry(size[0], size[1], dpi_scale_percent)

    def calibrate_live_window_16_9(self, width: int = 1600, height: int = 900) -> bool:
        hwnd = self.find_nikke_window_hwnd()
        if hwnd <= 0:
            return False
        return resize_client_to_16_9(hwnd, target_width=width, target_height=height)

    def create_desktop_clone_manager(self) -> WindowsDesktopCloneManager:
        return WindowsDesktopCloneManager(
            DesktopCloneConfig(
                run_mode=self.state.run_mode,
                desktop_name=self.state.desktop_name,
                switch_hotkey=self.state.switch_hotkey,
                auto_close_desktop_on_exit=self.state.auto_close_desktop_on_exit,
                prefer_borderless_1080p=self.state.prefer_borderless_1080p,
                game_exe_path=self.state.game_exe_path,
            )
        )

    def import_maa_assets(self, maa_dir: Path) -> ConversionReport:
        return convert_maa_directory_to_coco(maa_image_dir=maa_dir)

    def analyze_maa_pipelines(self, pipeline_dir: Path) -> PipelineMigrationReport:
        return analyze_maa_pipeline_directory(pipeline_dir)
