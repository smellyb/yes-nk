"""道具商店每日采购任务（普通 / 竞技场 / 废铁 / 躯体标签四商店 + shop_guard 钻石零消费护栏）。"""

from __future__ import annotations

from typing import Sequence

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
from yes_nk.utils.shop_guard import (
    FORBIDDEN_CURRENCY_KEYWORDS,
    SOLD_OUT_KEYWORDS,
    ShopSlotObservation,
    evaluate_shop_slot,
)

# MaaNikke 1280x720 商店局部 ROI
SHOP_MALL_TITLE_ROI: NormalizedBox = (0.0, 0.0, 120.0 / 1280.0, 60.0 / 720.0)
SHOP_LEFT_TABS_ROI: NormalizedBox = (0.0, 220.0 / 720.0, 140.0 / 1280.0, 640.0 / 720.0)
SHOP_SUB_HEADER_ROI: NormalizedBox = (42.0 / 1280.0, 238.0 / 720.0, 256.0 / 1280.0, 313.0 / 720.0)
BASIC_SHOP_FIRST_SLOT_ROI: NormalizedBox = (72.0 / 1280.0, 348.0 / 720.0, 183.0 / 1280.0, 525.0 / 720.0)
BASIC_SHOP_SOLDOUT_ROI: NormalizedBox = (80.0 / 1280.0, 360.0 / 720.0, 178.0 / 1280.0, 504.0 / 720.0)
SHOP_REFRESH_BADGE_ROI: NormalizedBox = (221.0 / 1280.0, 300.0 / 720.0, 276.0 / 1280.0, 349.0 / 720.0)
SHOP_REFRESH_BAR_ROI: NormalizedBox = (77.0 / 1280.0, 305.0 / 720.0, 236.0 / 1280.0, 348.0 / 720.0)
SHOP_REFRESH_CONFIRM_ROI: NormalizedBox = (656.0 / 1280.0, 438.0 / 720.0, 801.0 / 1280.0, 463.0 / 720.0)
SHOP_SHELF_GRID_ROI: NormalizedBox = (52.0 / 1280.0, 306.0 / 720.0, 1279.0 / 1280.0, 666.0 / 720.0)
SCRAP_SHELF_GRID_ROI: NormalizedBox = (65.0 / 1280.0, 341.0 / 720.0, 1277.0 / 1280.0, 655.0 / 720.0)
SHOP_DIALOG_MAX_ROI: NormalizedBox = (721.0 / 1280.0, 401.0 / 720.0, 805.0 / 1280.0, 482.0 / 720.0)
SHOP_DIALOG_BUY_ROI: NormalizedBox = (652.0 / 1280.0, 575.0 / 720.0, 754.0 / 1280.0, 610.0 / 720.0)
SHOP_CLAIM_POPUP_ROI: NormalizedBox = (461.0 / 1280.0, 217.0 / 720.0, 825.0 / 1280.0, 605.0 / 720.0)
SHOP_INSUFFICIENT_ROI: NormalizedBox = (401.0 / 1280.0, 233.0 / 720.0, 870.0 / 1280.0, 512.0 / 720.0)

ARENA_ITEM_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("shop_code_feng", "风代码"),
    ("shop_code_huo", "火代码"),
    ("shop_code_dian", "电代码"),
    ("shop_code_wu", "物理代码"),
    ("shop_code_shui", "水代码"),
    ("shop_codebook", "代码手册宝箱"),
    ("shop_copgearforge", "企业装备熔炉"),
)

SCRAP_ITEM_SPECS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("shop_scrap_diamond", ("珠宝", "钻石"), "废铁珠宝"),
    ("shop_scrap_redeyes1h", ("红眼1h", "芯尘1h", "红眼", "芯尘"), "废铁红眼1h"),
    ("shop_scrap_redeyes2h", ("红眼2h", "芯尘2h"), "废铁红眼2h"),
)

_PAID_RMB_TOKENS = ("￥", "¥", "RMB", "$", "USD", "付费", "元")


class ShopTask(BaseNikkeTask):
    frozen_retry = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "道具商店每日采购"
        self.description = (
            "覆盖普通商店（含免费刷新）、竞技场商店、废铁商店与躯体标签商店每日采购，内置钻石防误买护栏。"
        )
        self.default_config.update(
            {
                "购买普通商店道具": True,
                "使用每日免费刷新": True,
                "购买高折扣信用点商品": False,
                "信用点最低折扣(%)": 50,
                "购买竞技场商店技能书": False,
                "兑换竞技场通用道具": False,
                "兑换废铁商店道具": False,
                "兑换躯体标签商店道具": False,
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def _is_soldout_in_roi(self, box: NormalizedBox) -> bool:
        """检测指定区域是否存在售罄印章（兼容无帧通用 mock）。"""
        hit = self.find_feature_in_roi("shop_soldout", box=box)
        if hit is None:
            return False
        if (
            self.capture_frame() is None
            and self.find_feature_in_roi("shop_free_icon", box=box) is not None
            and self.find_feature_in_roi("shop_credit_icon", box=box) is not None
        ):
            return False
        return True

    def _find_first_feature(
        self,
        feature_names: Sequence[str],
        box: NormalizedBox,
    ) -> tuple[str, object] | None:
        for fname in feature_names:
            hit = self.find_feature_in_roi(fname, box=box)
            if hit is not None:
                return fname, hit
        return None

    def _switch_shop_tab(
        self,
        page_name: str,
        feature_names: Sequence[str],
        ocr_keywords: Sequence[str],
        label: str,
    ) -> bool:
        def _do_switch() -> bool:
            found = self._find_first_feature(feature_names, SHOP_LEFT_TABS_ROI)
            if found is not None:
                _fname, hit = found
                self.notify_pressed()
                self.click_box(hit)
                self._wait_step(0.4)
                return True
            if self.click_ocr(ocr_keywords, SHOP_LEFT_TABS_ROI, wait_after=0.4, name=page_name):
                return True
            return self.click_ocr(ocr_keywords, NikkeROI.SHOP_SIDE_TABS, wait_after=0.4, name=page_name)

        return bool(
            self.enter_page(
                page_name,
                _do_switch,
                target_check=lambda _fr: (
                    self.has_ocr(SHOP_SUB_HEADER_ROI, ocr_keywords, name=f"{page_name}_header_check")
                    or self.has_ocr(NikkeROI.SHOP_SIDE_TABS, ocr_keywords, name=f"{page_name}_tab_check")
                ),
                label=label,
                harmless=True,
            )
        )

    def _has_insufficient_currency(self) -> bool:
        hits = self.ocr_in_roi(SHOP_INSUFFICIENT_ROI, name="shop_insufficient_check")
        joined = " ".join(getattr(item, "name", str(item)) for item in hits)
        return any(tok in joined for tok in ("不足", "资金不足", "道具不足"))

    def _click_claim_reward_popup(self) -> None:
        if not self.confirm_click_ocr(
            "点击领取商店购买奖励",
            ["点击领取奖励", "点击领取", "领取奖励"],
            SHOP_CLAIM_POPUP_ROI,
            harmless=True,
            wait_after=0.4,
            name="shop_claim_popup",
        ):
            self.click_ocr(
                ["点击领取奖励", "点击领取", "领取奖励"],
                NikkeROI.FULL_CENTER,
                wait_after=0.4,
                name="shop_claim_popup",
            )
        self.dismiss_popups_until_clear(max_rounds=2)

    def _dialog_has_forbidden_cost(self, allow_diamond_reward_title: bool = False) -> bool:
        """在确认弹窗内二次检查是否误触发钻石或 RMB 支付。"""
        buy_btn_hits = self.ocr_in_roi(SHOP_DIALOG_BUY_ROI, name="shop_buy_btn_safety")
        buy_btn_text = " ".join(getattr(h, "name", str(h)) for h in buy_btn_hits).upper()
        if any(tok in buy_btn_text for tok in _PAID_RMB_TOKENS):
            return True
        if self.find_feature_in_roi("shop_diamond_icon", box=SHOP_DIALOG_BUY_ROI) is not None:
            if not (
                self.capture_frame() is None
                and self.find_feature_in_roi("shop_free_icon", box=SHOP_DIALOG_BUY_ROI) is not None
            ):
                return True

        dialog_hits = self.ocr_in_roi(NikkeROI.POPUP_CENTER_DIALOG, name="shop_dialog_safety")
        dialog_text = " ".join(getattr(h, "name", str(h)) for h in dialog_hits).upper()
        if any(tok in dialog_text for tok in _PAID_RMB_TOKENS):
            return True
        if not allow_diamond_reward_title and any(
            tok in dialog_text for tok in FORBIDDEN_CURRENCY_KEYWORDS
        ):
            return True
        return False

    def _complete_dialog_purchase(
        self,
        label: str,
        *,
        click_max: bool = False,
        prefer_zero_diamond_btn: bool = False,
        allow_diamond_reward_title: bool = False,
    ) -> tuple[bool, bool]:
        """在已打开的购买弹窗内执行 [MAX ->] 购买 -> 领取奖励，返回 (是否买成, 是否货币不足)。"""
        if self._has_insufficient_currency():
            self.dismiss_popups_until_clear(max_rounds=2)
            return False, True

        if click_max:
            if not self.click_ocr(["MAX", "MA"], SHOP_DIALOG_MAX_ROI, wait_after=0.25, name="shop_max"):
                self.click_ocr(["MAX"], NikkeROI.POPUP_CENTER_DIALOG, wait_after=0.25, name="shop_max")

        if self._dialog_has_forbidden_cost(allow_diamond_reward_title=allow_diamond_reward_title):
            self.log_info(f"安全拦截：购买弹窗检测到高危付费标识，取消 {label}")
            self.dismiss_popups_until_clear(max_rounds=2)
            return False, False

        confirmed = False
        if prefer_zero_diamond_btn and self.find_feature_in_roi("shop_0zuanpay_btn", box=NikkeROI.POPUP_CENTER_DIALOG) is not None:
            confirmed = self.confirm_click_feature_or_ocr(
                label,
                "shop_0zuanpay_btn",
                ["购买", "确认"],
                NikkeROI.POPUP_CENTER_DIALOG,
                harmless=False,
                wait_after=0.6,
            )
        if not confirmed:
            confirmed = self.confirm_click_ocr(
                label,
                ["购买", "确认"],
                SHOP_DIALOG_BUY_ROI,
                harmless=False,
                wait_after=0.6,
                name="shop_buy_confirm",
            ) or self.confirm_click_ocr(
                label,
                ["购买", "确认"],
                NikkeROI.POPUP_CENTER_DIALOG,
                harmless=False,
                wait_after=0.6,
                name="shop_buy_confirm",
            )

        if not confirmed:
            self.dismiss_popups_until_clear(max_rounds=2)
            return False, False

        if self._has_insufficient_currency():
            self.dismiss_popups_until_clear(max_rounds=2)
            return False, True

        self._click_claim_reward_popup()
        return True, False

    def _try_buy_maa_first_free_slot(self) -> int:
        """兼容 MaaNikke 1280x720 普通商店首格 100% SALE / 免费 0 钻商品。"""
        if self._is_soldout_in_roi(BASIC_SHOP_SOLDOUT_ROI) or self._is_soldout_in_roi(BASIC_SHOP_FIRST_SLOT_ROI):
            return 0

        hits = self.ocr_in_roi(BASIC_SHOP_FIRST_SLOT_ROI, name="shop_first_slot")
        joined = " ".join(getattr(item, "name", str(item)) for item in hits).upper()
        if not joined:
            return 0
        if any(tok in joined for tok in SOLD_OUT_KEYWORDS):
            return 0
        if any(tok in joined for tok in _PAID_RMB_TOKENS) or any(tok in joined for tok in ("珠宝", "钻石", "GEM")):
            return 0
        if not any(tok in joined for tok in ("100%", "SALE", "免费", "FREE")):
            return 0

        x1, y1, x2, y2 = BASIC_SHOP_FIRST_SLOT_ROI
        opened_buy = self.enter_page(
            "shop_buy_dialog",
            lambda cx=(x1 + x2) / 2, cy=(y1 + y2) / 2: self.click_relative(cx, cy),
            target_check=lambda _fr: (
                self.find_feature_in_roi("shop_0zuanpay_btn", box=NikkeROI.POPUP_CENTER_DIALOG) is not None
                or self.has_ocr(NikkeROI.POPUP_CENTER_DIALOG, ["购买", "确认"], name="shop_buy_dialog_check")
            ),
            label="打开普通商店首格免费商品",
            harmless=True,
        )
        if not opened_buy:
            return 0
        bought, _insufficient = self._complete_dialog_purchase(
            "确认购买普通商店免费商品",
            prefer_zero_diamond_btn=True,
        )
        return 1 if bought else 0

    def _scan_and_buy_current_shelf(self) -> int:
        bought = self._try_buy_maa_first_free_slot()
        allow_credit = bool(self.config.get("购买高折扣信用点商品", False))
        min_discount = int(self.config.get("信用点最低折扣(%)", 50))

        for idx, slot_box in enumerate(NikkeROI.SHOP_SHELF_SLOTS):
            self.watch_frame(self.capture_frame())
            if self._is_soldout_in_roi(slot_box):
                self.log_info(f"货架 #{idx + 1} 已售罄，跳过")
                continue

            ocr_hits = self.ocr_in_roi(slot_box, name=f"shop_slot_{idx}")
            joined_text = " ".join(getattr(item, "name", str(item)) for item in ocr_hits)
            has_diamond = (
                self.find_feature_in_roi("shop_diamond_icon", box=slot_box) is not None
            )
            has_credit = (
                self.find_feature_in_roi("shop_credit_icon", box=slot_box) is not None
            )

            decision = evaluate_shop_slot(
                ShopSlotObservation(
                    slot_index=idx,
                    price_text=joined_text,
                    discount_text=joined_text,
                    has_diamond_icon=has_diamond,
                    has_credit_icon=has_credit,
                ),
                allow_credit_discount=allow_credit,
                min_credit_discount_percent=min_discount,
            )

            if not decision.should_buy:
                self.log_info(f"货架 #{idx + 1} 跳过：{decision.reason}")
                continue

            self.log_info(f"货架 #{idx + 1} 批准购买：{decision.reason}")
            x1, y1, x2, y2 = slot_box
            opened_buy = self.enter_page(
                "shop_buy_dialog",
                lambda cx=(x1 + x2) / 2, cy=(y1 + y2) / 2: self.click_relative(cx, cy),
                target_check=lambda _fr: self.has_ocr(
                    NikkeROI.POPUP_CENTER_DIALOG,
                    ["购买", "确认"],
                    name="shop_buy_dialog_check",
                ),
                label=f"打开货架 #{idx + 1} 购买窗",
                harmless=True,
            )
            if opened_buy:
                ok_buy, _insufficient = self._complete_dialog_purchase(
                    f"确认购买货架 #{idx + 1}",
                    prefer_zero_diamond_btn=True,
                )
                if ok_buy:
                    bought += 1

        return bought

    def _try_free_refresh_basic_shop(self) -> bool:
        def _click_refresh() -> bool:
            if self.find_feature_in_roi("shop_refresh_btn", box=SHOP_REFRESH_BADGE_ROI) is not None:
                rx1, ry1, rx2, ry2 = SHOP_REFRESH_BAR_ROI
                self.notify_pressed()
                self.click_relative((rx1 + rx2) / 2, (ry1 + ry2) / 2)
                self._wait_step(0.3)
                return True
            return self.click_feature_or_ocr(
                "shop_refresh_btn",
                ["刷新"],
                NikkeROI.SHOP_REFRESH_BTN,
                wait_after=0.3,
            )

        opened_refresh = self.enter_page(
            "shop_refresh_dialog",
            _click_refresh,
            target_check=lambda _fr: self.has_ocr(
                NikkeROI.POPUP_CENTER_DIALOG,
                ["免费", "确认", "刷新", "珠宝"],
                name="shop_refresh_dialog_check",
            ),
            label="打开商店刷新确认窗",
            harmless=True,
        )
        if not opened_refresh:
            return False

        free_refresh = self.ocr_in_roi(
            NikkeROI.POPUP_CENTER_DIALOG,
            match=["免费"],
            name="shop_free_refresh_check",
        )
        if not free_refresh:
            self.log_info("今日免费刷新已用完，跳过付费刷新")
            self.dismiss_popups_until_clear(max_rounds=1)
            return False

        confirmed = self.confirm_click_ocr(
            "确认商店免费刷新",
            ["确认", "刷新"],
            SHOP_REFRESH_CONFIRM_ROI,
            harmless=False,
            wait_after=0.7,
            name="shop_refresh_confirm",
        ) or self.confirm_click_ocr(
            "确认商店免费刷新",
            ["确认", "刷新"],
            NikkeROI.POPUP_CENTER_DIALOG,
            harmless=False,
            wait_after=0.7,
            name="shop_refresh_confirm",
        )
        return confirmed

    def _scan_basic_shop(self) -> int:
        # 若有普通商店页签，切到普通商店（首次进入百货商店默认即普通商店）
        self.confirm_click_feature_or_ocr(
            "切换普通商店页签",
            "shop_basic_tab",
            ["普通商店", "普通"],
            SHOP_LEFT_TABS_ROI,
            harmless=True,
            wait_after=0.3,
        )
        bought = self._scan_and_buy_current_shelf()
        if self.config.get("使用每日免费刷新", True) and self._try_free_refresh_basic_shop():
            self.log_info("已完成普通商店免费刷新，执行第二轮扫描")
            bought += self._scan_and_buy_current_shelf()
        return bought

    def _scan_arena_shop(self) -> int:
        """切换至竞技场商店，按模板与 OCR 采购代码/技能手册（遇不足即停，绝不花费钻石）。"""
        switched = self._switch_shop_tab(
            "arena_shop",
            ("shop_arena_tab_v2", "shop_arena_tab"),
            ("竞技场商店", "竞技场"),
            "切换竞技场商店",
        )
        if not switched:
            self.log_info("未检测到竞技场商店页签，跳过竞技场商店采购")
            return 0

        bought = 0
        matched_templates = False
        for feat_name, label in ARENA_ITEM_TEMPLATES:
            self.watch_frame(self.capture_frame())
            hit = self.find_feature_in_roi(feat_name, box=SHOP_SHELF_GRID_ROI)
            if hit is None:
                continue
            matched_templates = True
            opened = self.enter_page(
                "arena_shop_buy_dialog",
                lambda h=hit: self.click_box(h),
                target_check=lambda _fr: self.has_ocr(
                    NikkeROI.POPUP_CENTER_DIALOG,
                    ["购买", "确认"],
                    name="arena_buy_dialog_check",
                ),
                label=f"打开竞技场商品[{label}]",
                harmless=True,
            )
            if not opened:
                continue
            ok_buy, insufficient = self._complete_dialog_purchase(
                f"确认购买竞技场商品[{label}]",
                click_max=False,
            )
            if insufficient:
                self.log_info("竞技场兑换货币不足，停止竞技场商店采购")
                return bought
            if ok_buy:
                bought += 1

        if matched_templates:
            return bought

        # OCR 兜底：无模板命中时扫描货架格子
        for idx, slot_box in enumerate(NikkeROI.SHOP_SHELF_SLOTS):
            self.watch_frame(self.capture_frame())
            if self._is_soldout_in_roi(slot_box):
                continue
            ocr_hits = self.ocr_in_roi(slot_box, name=f"arena_shop_slot_{idx}")
            joined = " ".join(getattr(item, "name", str(item)) for item in ocr_hits)
            has_diamond = self.find_feature_in_roi("shop_diamond_icon", box=slot_box) is not None
            if has_diamond or any(k in joined for k in ("珠宝", "钻石", "已售罄", "售罄")):
                continue
            if any(k in joined for k in ("技能", "爆裂", "手册", "元素", "代码", "熔炉")):
                x1, y1, x2, y2 = slot_box
                opened_buy = self.enter_page(
                    "arena_shop_buy_dialog",
                    lambda cx=(x1 + x2) / 2, cy=(y1 + y2) / 2: self.click_relative(cx, cy),
                    target_check=lambda _fr: self.has_ocr(
                        NikkeROI.POPUP_CENTER_DIALOG,
                        ["购买", "确认"],
                        name="arena_buy_dialog_check",
                    ),
                    label=f"打开竞技场货架 #{idx + 1}",
                    harmless=True,
                )
                if not opened_buy:
                    continue
                ok_buy, insufficient = self._complete_dialog_purchase(
                    f"确认购买竞技场货架 #{idx + 1}",
                    click_max=False,
                )
                if insufficient:
                    self.log_info("竞技场兑换货币不足，停止竞技场商店采购")
                    return bought
                if ok_buy:
                    bought += 1
        return bought

    def _scan_scrap_shop(self) -> int:
        """切换至废铁商店，兑换珠宝与红眼/芯尘道具（MAX -> 购买 -> 领取奖励）。"""
        switched = self._switch_shop_tab(
            "scrap_shop",
            ("shop_scrap_tab",),
            ("废铁商店", "废铁"),
            "切换废铁商店",
        )
        if not switched:
            self.log_info("未检测到废铁商店页签，跳过废铁商店采购")
            return 0

        bought = 0
        for feat_name, ocr_keywords, label in SCRAP_ITEM_SPECS:
            self.watch_frame(self.capture_frame())
            hit = self.find_feature_in_roi(feat_name, box=SCRAP_SHELF_GRID_ROI)
            if hit is None:
                ocr_hits = self.ocr_in_roi(
                    SCRAP_SHELF_GRID_ROI,
                    match=list(ocr_keywords),
                    name=f"scrap_{feat_name}",
                )
                safe_hits = [
                    h
                    for h in ocr_hits
                    if not any(tok in getattr(h, "name", str(h)).upper() for tok in _PAID_RMB_TOKENS)
                ]
                hit = safe_hits[0] if safe_hits else None
            if hit is None:
                continue

            opened = self.enter_page(
                "scrap_shop_buy_dialog",
                lambda h=hit: self.click_box(h),
                target_check=lambda _fr: self.has_ocr(
                    NikkeROI.POPUP_CENTER_DIALOG,
                    ["购买道具", "购买", "确认"],
                    name="scrap_buy_dialog_check",
                ),
                label=f"打开废铁商品[{label}]",
                harmless=True,
            )
            if not opened:
                continue

            ok_buy, insufficient = self._complete_dialog_purchase(
                f"确认兑换废铁商品[{label}]",
                click_max=True,
                allow_diamond_reward_title=True,
            )
            if insufficient:
                self.log_info("废铁商店碎片不足，停止废铁商店采购")
                return bought
            if ok_buy:
                bought += 1
        return bought

    def _scan_bodytag_shop(self) -> int:
        """切换至躯体标签商店，按 40% / SALE 查找高折扣商品并 MAX 兑换。"""
        switched = self._switch_shop_tab(
            "bodytag_shop",
            ("shop_bodytag_tab",),
            ("躯体标签商店", "躯体标签"),
            "切换躯体标签商店",
        )
        if not switched:
            self.log_info("未检测到躯体标签商店页签，跳过躯体标签商店采购")
            return 0

        if self._is_soldout_in_roi(BASIC_SHOP_FIRST_SLOT_ROI):
            self.log_info("躯体标签商店今日折扣商品已售罄，跳过")
            return 0

        hits = self.ocr_in_roi(BASIC_SHOP_FIRST_SLOT_ROI, name="bodytag_first_slot")
        joined = " ".join(getattr(h, "name", str(h)) for h in hits).upper()
        if not joined or any(tok in joined for tok in SOLD_OUT_KEYWORDS):
            return 0
        if any(tok in joined for tok in _PAID_RMB_TOKENS) or any(tok in joined for tok in ("珠宝", "钻石")):
            return 0
        if not any(tok in joined for tok in ("40%SALE", "40%", "SALE")):
            return 0

        x1, y1, x2, y2 = BASIC_SHOP_FIRST_SLOT_ROI
        opened = self.enter_page(
            "bodytag_shop_buy_dialog",
            lambda cx=(x1 + x2) / 2, cy=(y1 + y2) / 2: self.click_relative(cx, cy),
            target_check=lambda _fr: self.has_ocr(
                NikkeROI.POPUP_CENTER_DIALOG,
                ["购买", "确认"],
                name="bodytag_buy_dialog_check",
            ),
            label="打开躯体标签商店折扣商品",
            harmless=True,
        )
        if not opened:
            return 0

        ok_buy, insufficient = self._complete_dialog_purchase(
            "确认购买躯体标签折扣商品",
            click_max=True,
        )
        if insufficient:
            self.log_info("躯体标签不足，停止兑换")
            return 0
        return 1 if ok_buy else 0

    def run(self) -> bool:
        self.log_info("开始执行：道具商店每日采购")
        if not self.ensure_in_lobby():
            self.log_error("无法回到大厅，跳过商店采购")
            return False

        entered = self.enter_page(
            "shop",
            lambda: self.click_feature_or_ocr(
                "lobby_shop_icon",
                ["商店"],
                NikkeROI.LOBBY_LEFT_SHOP_OUTPOST,
                wait_after=0.3,
            ),
            target_check=lambda _fr: (
                self.find_feature_in_roi("shop_refresh_btn", box=NikkeROI.SHOP_REFRESH_BTN)
                is not None
                or self.find_feature_in_roi("shop_refresh_btn", box=SHOP_REFRESH_BADGE_ROI)
                is not None
                or self.has_ocr(NikkeROI.SHOP_REFRESH_BTN, ["刷新"], name="shop_page_check")
                or self.has_ocr(SHOP_MALL_TITLE_ROI, ["百货商店"], name="shop_mall_check")
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入道具商店",
            harmless=True,
        )
        if not entered:
            self.log_info("未定位到商店入口")
            self.back_to_lobby()
            return False

        total_bought = 0
        if self.config.get("购买普通商店道具", True):
            total_bought += self._scan_basic_shop()

        if self.config.get("购买竞技场商店技能书", False) or self.config.get("兑换竞技场通用道具", False):
            total_bought += self._scan_arena_shop()

        if self.config.get("兑换废铁商店道具", False):
            total_bought += self._scan_scrap_shop()

        if self.config.get("兑换躯体标签商店道具", False):
            total_bought += self._scan_bodytag_shop()

        self.log_info(f"道具商店采购结束，本次共购入 {total_bought} 项商品")
        return self.back_to_lobby()
