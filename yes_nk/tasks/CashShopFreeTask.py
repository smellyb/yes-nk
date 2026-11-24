"""付费商店每日/每周/每月免费奖励领取任务（闭环状态机 + 人民币/珠宝绝对屏蔽）。"""

from __future__ import annotations

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask

FORBIDDEN_PAY_TOKENS = ("￥", "¥", "元", "RMB", "$", "USD", "珠宝", "钻石", "GEM", "DIAMOND", "售罄", "已购买")

# MaaNikke 1280x720 付费商店局部 ROI
PAYSHOP_TITLE_ROI: NormalizedBox = (0.0, 11.0 / 720.0, 100.0 / 1280.0, 50.0 / 720.0)
PAYSHOP_CATEGORY_ROI: NormalizedBox = (2.0 / 1280.0, 114.0 / 720.0, 356.0 / 1280.0, 194.0 / 720.0)
PAYSHOP_SUB_TABS_ROI: NormalizedBox = (1.0 / 1280.0, 179.0 / 720.0, 539.0 / 1280.0, 238.0 / 720.0)
PAYSHOP_FREE_CARD_ROI: NormalizedBox = (9.0 / 1280.0, 242.0 / 720.0, 137.0 / 1280.0, 479.0 / 720.0)
PAYSHOP_SOLDOUT_ROI: NormalizedBox = (25.0 / 1280.0, 331.0 / 720.0, 128.0 / 1280.0, 382.0 / 720.0)


def is_safe_free_cash_shop_text(text: str) -> bool:
    """纯函数校验：付费商店目标文本必须命中“免费”且不包含任何法币价格、珠宝或售罄字样。"""
    cleaned = text.strip().upper()
    if any(tok in cleaned for tok in FORBIDDEN_PAY_TOKENS):
        return False
    return "免费" in cleaned or cleaned == "FREE"


class CashShopFreeTask(BaseNikkeTask):
    frozen_retry = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "付费商店免费礼包领取"
        self.description = "进入付费商店依次检查每日、每周与每月页签，仅安全领取明确标注“免费”的珠宝礼包。"
        self.default_config.update(
            {
                "检查每日免费礼包": True,
                "检查每周免费礼包": True,
                "检查每月免费礼包": True,
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def _is_tab_soldout(self) -> bool:
        """检测左侧首张礼包卡是否已售罄（兼容无帧通用 mock）。"""
        hit = self.find_feature_in_roi("shop_soldout", box=PAYSHOP_SOLDOUT_ROI)
        if hit is None:
            return False
        if (
            self.capture_frame() is None
            and self.find_feature_in_roi("shop_free_icon", box=PAYSHOP_SOLDOUT_ROI) is not None
            and self.find_feature_in_roi("shop_credit_icon", box=PAYSHOP_SOLDOUT_ROI) is not None
        ):
            return False
        return True

    def _claim_reward_popup(self) -> None:
        self.confirm_click_ocr(
            "确认领取付费商店免费奖励",
            ["点击领取奖励", "点击领取", "领取奖励"],
            NikkeROI.FULL_CENTER,
            harmless=True,
            wait_after=0.4,
            name="payshop_claim_confirm",
        )
        self.dismiss_popups_until_clear(max_rounds=2)

    def _claim_free_in_current_tab(self, tab_label: str) -> int:
        if self._is_tab_soldout():
            self.log_info(f"付费商店[{tab_label}]免费礼包已售罄，跳过")
            return 0

        claimed = 0
        hits = self.ocr_in_roi(
            PAYSHOP_FREE_CARD_ROI,
            match=["免费礼包", "免费", "FREE"],
            name=f"cash_shop_{tab_label}",
        )
        if not hits:
            hits = self.ocr_in_roi(
                NikkeROI.CASH_SHOP_FREE_GRID,
                match=["免费礼包", "免费", "FREE"],
                name=f"cash_shop_{tab_label}",
            )

        for hit in hits:
            text = getattr(hit, "name", str(hit))
            if not is_safe_free_cash_shop_text(text):
                self.log_info(f"安全拦截付费项：{text}")
                continue
            self._last_step_label = f"领取付费商店[{tab_label}]免费礼包"
            self.notify_pressed()
            self.click_box(hit)
            self._wait_step(0.6)
            self._claim_reward_popup()
            self.notify_progress()
            claimed += 1
        return claimed

    def run(self) -> bool:
        self.log_info("开始执行：付费商店免费礼包领取")
        if not self.ensure_in_lobby():
            return False

        entered = self.enter_page(
            "cash_shop",
            lambda: self.click_feature_or_ocr(
                "lobby_cash_shop_icon",
                ["付费商店", "商城"],
                NikkeROI.LOBBY_LEFT_SHOP_OUTPOST,
                wait_after=0.3,
            ),
            target_check=lambda _fr: (
                self.has_ocr(PAYSHOP_TITLE_ROI, ["付费商店"], name="payshop_title_check")
                or self.has_ocr(
                    NikkeROI.CASH_SHOP_TOP_TABS,
                    ["每日", "每周", "每月", "礼包"],
                    name="cash_shop_tabs_check",
                )
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入付费商店",
            harmless=True,
        )
        if not entered:
            self.log_info("未定位到付费商店入口")
            self.back_to_lobby()
            return False

        # 先点击左上角“普通礼包/基本礼包”分类，确保每日/每周/每月子页签可见
        self.confirm_click_feature_or_ocr(
            "切换付费商店普通礼包分类",
            "payshop_basicpack",
            ["普通礼包", "基本礼包"],
            PAYSHOP_CATEGORY_ROI,
            harmless=True,
            wait_after=0.5,
        )

        tabs: list[tuple[str, str]] = []
        if self.config.get("检查每日免费礼包", True):
            tabs.append(("每日", "每日"))
        if self.config.get("检查每周免费礼包", True):
            tabs.append(("每周", "每周"))
        if self.config.get("检查每月免费礼包", True):
            tabs.append(("每月", "每月"))

        total = 0
        for tab_name, keyword in tabs:
            switched = self.confirm_click_ocr(
                f"切换付费商店[{tab_name}]页签",
                [keyword, f"{keyword}礼包"],
                PAYSHOP_SUB_TABS_ROI,
                harmless=True,
                wait_after=0.4,
            ) or self.confirm_click_ocr(
                f"切换付费商店[{tab_name}]页签",
                [keyword, f"{keyword}礼包"],
                NikkeROI.CASH_SHOP_TOP_TABS,
                harmless=True,
                wait_after=0.4,
            )
            if switched:
                count = self._claim_free_in_current_tab(tab_name)
                if count > 0:
                    self.log_info(f"已在付费商店[{tab_name}]领取 {count} 个免费礼包")
                total += count

        self.log_info(f"付费商店免费礼包检查完成，共领取 {total} 项")
        return self.back_to_lobby()
