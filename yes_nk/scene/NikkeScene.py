"""《胜利女神：新的希望》国服全量 16:9 归一化 ROI 区域与场景状态模型。

覆盖 MaaNikke 全部 20+ 条流水线涉及的界面区域（大厅、邮箱、好友、前哨基地、公告栏、
普通/付费商店、招募、咨询、装备、更生馆、方舟、拦截战、模拟室、竞技场、无限之塔、
协同作战、单人突击、联盟突袭、大型活动与通行证 PASS）。
所有坐标以 1920x1080 (16:9) 客户区为基准归一化到 [0.0, 1.0]。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Tuple

NormalizedBox = Tuple[float, float, float, float]


def maa_roi(x: float, y: float, w: float, h: float) -> NormalizedBox:
    """将 MaaNikke 的 1280x720 [x, y, w, h] 区域转换为归一化 (x1, y1, x2, y2)。"""
    x1 = max(0.0, min(1.0, float(x) / 1280.0))
    y1 = max(0.0, min(1.0, float(y) / 720.0))
    x2 = max(x1, min(1.0, float(x + w) / 1280.0))
    y2 = max(y1, min(1.0, float(y + h) / 720.0))
    return (x1, y1, x2, y2)


@dataclass(frozen=True)
class NikkeROI:
    # --- 大厅与通用导航（已按国服《胜利女神：新的希望》实机截图校准） ---
    LOBBY_BOTTOM_NAV: NormalizedBox = (0.24, 0.85, 0.76, 0.995)
    LOBBY_TOP_LEFT: NormalizedBox = (0.00, 0.00, 0.30, 0.24)
    LOBBY_TOP_RIGHT: NormalizedBox = (0.76, 0.00, 1.00, 0.66)
    LOBBY_PASS_BANNER: NormalizedBox = (0.84, 0.11, 1.00, 0.27)
    LOBBY_LEFT_BANNERS: NormalizedBox = (0.00, 0.14, 0.36, 0.68)
    LOBBY_LEFT_SHOP_OUTPOST: NormalizedBox = (0.20, 0.55, 0.43, 0.90)
    LOBBY_OUTPOST_ENTRY: NormalizedBox = (0.02, 0.66, 0.42, 0.94)
    LOBBY_OUTPOST_DEFENSE: NormalizedBox = (0.225, 0.805, 0.330, 0.890)
    LOBBY_DISPATCH_BULLETIN: NormalizedBox = (0.32, 0.78, 0.41, 0.88)
    LOBBY_RIGHT_SHORTCUTS: NormalizedBox = (0.58, 0.12, 1.00, 0.90)
    TOP_LEFT_BACK: NormalizedBox = (0.00, 0.00, 0.20, 0.995)
    MODAL_TOP_HEADER: NormalizedBox = (0.34, 0.07, 0.66, 0.20)
    MODAL_CLOSE_X_STRIP: NormalizedBox = (0.60, 0.07, 0.66, 0.32)
    EVENT_PROMO_HEADER_ROI: NormalizedBox = (0.32, 0.05, 0.72, 0.46)
    FULL_CENTER: NormalizedBox = (0.15, 0.18, 0.85, 0.86)

    # --- 弹窗与战斗通用 ---
    POPUP_TOP_RIGHT_CLOSE: NormalizedBox = (0.55, 0.02, 0.98, 0.34)
    POPUP_CENTER_DIALOG: NormalizedBox = (0.22, 0.24, 0.78, 0.82)
    POPUP_REWARD_HEADER: NormalizedBox = (0.38, 0.28, 0.62, 0.40)
    POPUP_BOTTOM_DISMISS: NormalizedBox = (0.28, 0.78, 0.72, 0.97)
    BATTLE_START_BTN: NormalizedBox = (0.32, 0.74, 0.76, 0.94)
    BATTLE_RESULT_AREA: NormalizedBox = (0.25, 0.72, 0.75, 0.96)

    # --- 邮箱 / 好友 / 通行证 / 任务 ---
    BOTTOM_ACTION_BAR: NormalizedBox = (0.25, 0.74, 0.85, 0.97)
    MAIL_HEADER_ROI: NormalizedBox = maa_roi(540, 45, 220, 120)
    MAIL_CLAIM_ALL_ROI: NormalizedBox = maa_roi(550, 520, 330, 175)
    FRIEND_HEADER_ROI: NormalizedBox = maa_roi(520, 50, 260, 100)
    FRIEND_SEND_BTN_ROI: NormalizedBox = maa_roi(620, 540, 240, 130)
    MISSION_TABS: NormalizedBox = (0.18, 0.12, 0.82, 0.24)
    MISSION_CLAIM_ALL: NormalizedBox = (0.35, 0.78, 0.90, 0.96)
    PASS_REWARD_AREA: NormalizedBox = (0.18, 0.10, 0.96, 0.92)

    # --- 前哨基地、派遣与循环室/同步器 ---
    OUTPOST_REWARD_ACTIONS: NormalizedBox = (0.26, 0.66, 0.74, 0.86)
    DISPATCH_ACTIONS: NormalizedBox = (0.35, 0.805, 0.66, 0.895)
    OUTPOST_FACILITIES: NormalizedBox = (0.04, 0.14, 0.92, 0.92)

    # --- 商店（普通 / 竞技场 / 付费商店） ---
    SHOP_SIDE_TABS: NormalizedBox = (0.02, 0.14, 0.20, 0.86)
    # 货架卡片主体位于 y=0.49..0.72，y1=0.49 可严格避开上方刷新栏“免费”徽章 (y<=0.45)
    SHOP_SHELF_SLOTS: Tuple[NormalizedBox, ...] = (
        (0.18, 0.49, 0.34, 0.78),
        (0.35, 0.49, 0.50, 0.78),
        (0.51, 0.49, 0.66, 0.78),
        (0.67, 0.49, 0.82, 0.78),
    )
    SHOP_REFRESH_BTN: NormalizedBox = (0.70, 0.24, 0.88, 0.36)
    CASH_SHOP_TOP_TABS: NormalizedBox = (0.04, 0.10, 0.88, 0.28)
    CASH_SHOP_FREE_GRID: NormalizedBox = (0.16, 0.24, 0.86, 0.82)

    # --- 招募 / 妮姬咨询 / 装备 / 更生馆 ---
    RECRUIT_BANNER_SWITCH: NormalizedBox = (0.04, 0.40, 0.96, 0.62)
    RECRUIT_PULL_AREA: NormalizedBox = (0.24, 0.74, 0.78, 0.92)
    NIKKE_LIST_TOP_BAR: NormalizedBox = (0.18, 0.05, 0.98, 0.32)
    NIKKE_ROSTER_GRID: NormalizedBox = (0.16, 0.22, 0.84, 0.86)
    ADVISE_DIALOG_CHOICES: NormalizedBox = (0.20, 0.58, 0.80, 0.88)
    ADVISE_ACTION_BAR: NormalizedBox = (0.24, 0.76, 0.82, 0.94)
    EQUIP_SLOT_AREA: NormalizedBox = (0.08, 0.34, 0.46, 0.84)
    EQUIP_UPGRADE_ACTIONS: NormalizedBox = (0.48, 0.68, 0.88, 0.92)
    LIBERATION_TASKS_AREA: NormalizedBox = (0.18, 0.34, 0.84, 0.86)

    # --- 方舟副本（拦截战 / 模拟室 / 竞技场 / 无限之塔 / 协同 / 单人突击） ---
    ARK_MODE_GRID: NormalizedBox = (0.12, 0.18, 0.88, 0.86)
    INTERCEPTION_BOSS_AREA: NormalizedBox = (0.16, 0.24, 0.84, 0.88)
    SIM_ROOM_DIFFICULTY: NormalizedBox = (0.16, 0.22, 0.84, 0.84)
    SIM_ROOM_STAGES: NormalizedBox = (0.14, 0.24, 0.86, 0.84)
    ARENA_MODE_SELECT: NormalizedBox = (0.16, 0.24, 0.84, 0.84)
    ARENA_OPPONENT_SLOTS: Tuple[NormalizedBox, ...] = (
        (0.550, 0.505, 0.660, 0.620),
        (0.550, 0.640, 0.660, 0.760),
        (0.550, 0.780, 0.660, 0.900),
    )
    ARK_RANKING_ICON_ROI: NormalizedBox = (0.87, 0.18, 0.99, 0.37)
    ARK_RANKING_CLAIM_ROI: NormalizedBox = (0.86, 0.88, 0.998, 0.99)
    ARENA_SEASON_END_BANNER_ROI: NormalizedBox = (0.34, 0.41, 0.66, 0.59)
    CHAMPION_ARENA_ENTRY_ROI: NormalizedBox = (0.33, 0.62, 0.65, 0.80)
    CHAMPION_CHEER_BTN_ROI: NormalizedBox = (0.40, 0.82, 0.60, 0.95)
    CHAMPION_CHEER_RATIO_ROI: NormalizedBox = (0.34, 0.44, 0.66, 0.50)
    CHAMPION_RESULT_PROMPT_ROI: NormalizedBox = (0.30, 0.58, 0.70, 0.84)
    OUTPOST_BRIEF_COUNT_ROI: NormalizedBox = (0.075, 0.072, 0.150, 0.125)
    OUTPOST_BRIEF_BUBBLE_ROI: NormalizedBox = (0.005, 0.072, 0.085, 0.125)
    OUTPOST_BRIEF_CARD1_ROI: NormalizedBox = (0.06, 0.26, 0.36, 0.42)
    TOWER_LIST_AREA: NormalizedBox = (0.14, 0.20, 0.86, 0.86)

    # --- 联盟突袭 & 大型活动 ---
    UNION_MENU_AREA: NormalizedBox = (0.16, 0.22, 0.86, 0.86)
    EVENT_MAIN_STAGE_AREA: NormalizedBox = (0.14, 0.20, 0.88, 0.88)

    # --- MaaNikke v2.4.2 国服登录 / 公告 / 月卡 / 菲比快闪 / PASS / 结算 / 前哨 / 派遣 ROI ---
    LOGIN_CUSTOMER_CENTER: NormalizedBox = maa_roi(3, 61, 60, 225)
    LOGIN_CLICK_START: NormalizedBox = maa_roi(531, 513, 231, 122)
    LOGIN_NOTICE_HEADER: NormalizedBox = maa_roi(418, 17, 454, 171)
    LOGIN_NOTICE_AWEEK_CHECKBOX: NormalizedBox = maa_roi(483, 533, 10, 10)
    LOGIN_NEW_CHAR_POPUP: NormalizedBox = maa_roi(464, 154, 354, 506)
    LOGIN_NEW_CHAR_CLOSE: NormalizedBox = maa_roi(1075, 458, 44, 65)
    LOGIN_EVENT_CLOSE: NormalizedBox = maa_roi(1059, 433, 41, 79)
    PASS_RECOMMEND_POPUP: NormalizedBox = maa_roi(436, 22, 431, 281)
    PASS_RECOMMEND_CLOSE: NormalizedBox = maa_roi(1134, 538, 22, 56)
    FEIBI_FLASH_SALE_AREA: NormalizedBox = (0.12, 0.12, 0.88, 0.88)
    RECRUIT_RESULT_ACTIONS: NormalizedBox = maa_roi(356, 560, 579, 149)
    SOLO_RAID_RESULT: NormalizedBox = maa_roi(344, 109, 620, 507)
    SOLO_RAID_RESULT_DISMISS: NormalizedBox = maa_roi(1081, 288, 24, 130)
    POPUP_NO_CLAIMABLE_REWARD: NormalizedBox = maa_roi(415, 250, 488, 230)
    POPUP_NO_CLAIMABLE_DISMISS: NormalizedBox = maa_roi(1076, 529, 116, 75)
    LOBBY_HOME_NAV_OCR: NormalizedBox = maa_roi(612, 655, 56, 60)
    BACK_HOME_BOTTOM_LEFT: NormalizedBox = maa_roi(1, 635, 155, 82)
    OUTPOST_TITLE_ROI: NormalizedBox = maa_roi(409, 39, 278, 130)
    OUTPOST_NO_TIME_REWARD: NormalizedBox = maa_roi(484, 413, 327, 166)
    OUTPOST_NO_REWARD_DIALOG: NormalizedBox = maa_roi(456, 138, 370, 408)
    OUTPOST_NO_REWARD_CONFIRM: NormalizedBox = maa_roi(504, 363, 271, 165)
    OUTPOST_WIPE_OUT_SPENDZUAN: NormalizedBox = maa_roi(588, 526, 219, 49)
    OUTPOST_WIPE_OUT_EXECUTE: NormalizedBox = maa_roi(586, 478, 245, 136)
    OUTPOST_WIPE_OUT_CONFIRM_DIAMOND: NormalizedBox = maa_roi(514, 244, 255, 161)
    OUTPOST_WIPE_OUT_CONFIRM_OK: NormalizedBox = maa_roi(639, 425, 178, 51)
    OUTPOST_WIPE_OUT_LIMIT_PAGE: NormalizedBox = maa_roi(434, 103, 406, 185)
    OUTPOST_EXIT_BTN: NormalizedBox = maa_roi(1097, 629, 51, 36)
    DISPATCH_HEADER_ROI: NormalizedBox = maa_roi(460, 75, 220, 65)


SCREEN_REGISTRY: dict[str, dict[str, Any]] = {
    "lobby": {
        "features": ["lobby_ark_icon", "lobby_nikke_nav"],
        "priority": 10,
    },
    "ark": {
        "features": ["ark_tribe_tower_entry", "ark_sim_room_entry"],
        "priority": 5,
    },
    "shop": {
        "keywords": ["百货商店"],
        "ocr_box": (0.0, 0.0, 0.18, 0.10),
    },
    "cash_shop": {
        "keywords": ["付费商店"],
        "ocr_box": (0.0, 0.0, 0.18, 0.10),
    },
    "arena_hub": {
        "keywords": ["新人竞技场", "特殊竞技场", "ROOKIE", "SPECIAL"],
        "ocr_box": NikkeROI.ARENA_MODE_SELECT,
    },
    "rookie_arena": {
        "keywords": ["ROOKIE ARENA", "新人竞技场"],
        "ocr_box": (0.38, 0.08, 0.62, 0.21),
        "absent": ["ark_arena_entry"],
    },
    "special_arena": {
        "keywords": ["SPECIAL ARENA", "特殊竞技场"],
        "ocr_box": (0.40, 0.06, 0.60, 0.20),
        "absent": ["ark_arena_entry"],
    },
    "champion_arena": {
        "keywords": ["冠军竞技场", "CHAMPION ARENA"],
        "ocr_box": (0.0, 0.0, 0.20, 0.10),
    },
    "simulation_room": {
        "any_features": ["simroom_5c", "simroom_exit"],
    },
    "interception": {
        "keywords": ["拦截战", "异常个体"],
        "ocr_box": (0.0, 0.0, 0.22, 0.10),
    },
    "tribe_tower": {
        "keywords": ["无限之塔", "企业塔"],
        "ocr_box": (0.0, 0.0, 0.22, 0.10),
    },
    "outpost": {
        "features": ["outpost_bulletin_icon"],
        "absent": ["lobby_ark_icon"],
    },
    "advise": {
        "keywords": ["咨询", "批量咨询"],
        "ocr_box": (0.18, 0.05, 0.98, 0.92),
        "absent": ["lobby_ark_icon"],
    },
    "event_stage_list": {
        "keywords": ["活动关卡"],
        "ocr_box": (0.0, 0.0, 0.16, 0.20),
        "priority": 2,
    },
    "event_home": {
        "keywords": ["剧情活动", "活动地区"],
        "ocr_box": NikkeROI.EVENT_MAIN_STAGE_AREA,
        "priority": 1,
    },
}

INTERRUPT_KEYWORDS: Tuple[str, ...] = (
    "网络异常",
    "连接已断开",
    "连接中断",
    "服务器维护",
    "维护中",
    "登录已过期",
    "其他设备登录",
    "账号已在其他",
)


try:
    from ok import BaseScene as _OkBaseScene
except Exception:  # pragma: no cover - 无 ok-script 环境下兜底

    class _OkBaseScene:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs) -> None:
            _ = (args, kwargs)


class NikkeScene(_OkBaseScene):
    """仿 YES-BD2 的场景状态缓存，避免子任务重复编写大厅与弹窗判定。"""

    LOBBY_ANCHOR_KEYWORDS = ("大厅", "妮姬", "部队", "物品栏", "队员招募", "背包", "商店", "前哨基地")
    POPUP_DISMISS_KEYWORDS = ("点击任意处进行下一步", "点击任意处", "点击继续", "点击画面继续", "点击进行下一步", "确认", "确定", "今日不再显示", "重新连接")

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.last_scene: str = "unknown"
        self.popup_dismissed_count: int = 0
        self._logged_in: bool = False
        self._in_combat: bool | None = None

    def mark(self, scene_name: str) -> str:
        self.last_scene = scene_name
        return scene_name

    def record_popup_dismissed(self) -> int:
        self.popup_dismissed_count += 1
        return self.popup_dismissed_count

    def reset(self) -> None:
        self.last_scene = "unknown"
        self.popup_dismissed_count = 0
        self._in_combat = None

    def logged_in(self) -> bool:
        return self._logged_in

    def set_logged_in(self, value: bool = True) -> None:
        self._logged_in = bool(value)

    def in_combat(self) -> bool | None:
        return self._in_combat

    def set_in_combat(self) -> bool:
        self._in_combat = True
        return True

    def set_not_in_combat(self) -> bool:
        self._in_combat = False
        return False
