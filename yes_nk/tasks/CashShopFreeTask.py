"""付费商店每日/每周/每月免费奖励领取任务（闭环状态机 + 人民币/珠宝绝对屏蔽）。"""

from __future__ import annotations

import re

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask

FORBIDDEN_PAY_TOKENS = ("￥", "¥", "元", "RMB", "$", "USD", "珠宝", "钻石", "GEM", "DIAMOND", "售罄", "已购买")

# MaaNikke 1280x720 付费商店局部 ROI
PAYSHOP_TITLE_ROI: NormalizedBox = (0.0, 11.0 / 720.0, 100.0 / 1280.0, 50.0 / 720.0)
PAYSHOP_CATEGORY_ROI: NormalizedBox = (2.0 / 1280.0, 114.0 / 720.0, 356.0 / 1280.0, 194.0 / 720.0)
PAYSHOP_SUB_TABS_ROI: NormalizedBox = (1.0 / 1280.0, 179.0 / 720.0, 0.58, 238.0 / 720.0)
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
    done_keys: dict[str, str] = {
        "cash_shop_stepup": "day",
        "cash_shop_daily": "day",
        "cash_shop_weekly": "week",
        "cash_shop_monthly": "month",
    }

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "付费商店免费礼包领取"
        self.description = "进入付费商店依次检查 STEP UP、每日、每周与每月页签，仅安全领取明确标注“免费”的珠宝礼包。"
        self.default_config.update(
            {
                "检查STEP UP免费礼包": True,
                "检查每日免费礼包": True,
                "检查每周免费礼包": True,
                "检查每月免费礼包": True,
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def _set_step(self, step: str) -> None:
        info_fn = getattr(self, "info_set", None)
        if callable(info_fn):
            info_fn("当前步骤", step)

    def _preserve_failure_context(self, why: str, *, overwrite_why: bool = True) -> None:
        from yes_nk.tasks import problem_report

        frame_getter = getattr(self, "_peek_latest_frame", None)
        failure_frame = frame_getter() if callable(frame_getter) else None
        self._failure_frame = failure_frame
        problem_report.note_leaving_step(self, failure_frame)
        if overwrite_why or not getattr(self, "_why", ""):
            self._why = why

    def _is_tab_soldout(self) -> bool:
        """检测左侧首张礼包卡是否已售罄（兼容无帧通用 mock 与实机暗化卡片检测）。"""
        hit = self.find_feature_in_roi("shop_soldout", box=PAYSHOP_SOLDOUT_ROI)
        if hit is not None:
            if (
                self.capture_frame() is None
                and self.find_feature_in_roi("shop_free_icon", box=PAYSHOP_SOLDOUT_ROI) is not None
                and self.find_feature_in_roi("shop_credit_icon", box=PAYSHOP_SOLDOUT_ROI) is not None
            ):
                return False
            return True

        frame = self._peek_latest_frame()
        try:
            import numpy as np
        except Exception:
            frame = None
        if (
            isinstance(frame, np.ndarray)
            and frame.ndim >= 3
            and frame.shape[0] >= 200
            and frame.shape[1] >= 300
            and float(frame.mean()) > 45.0
        ):
            fh, fw = int(frame.shape[0]), int(frame.shape[1])
            card = frame[int(0.34 * fh) : int(0.66 * fh), int(0.011 * fw) : int(0.103 * fw)]
            bar = frame[int(0.61 * fh) : int(0.65 * fh), int(0.014 * fw) : int(0.100 * fw)]
            if card.size > 0 and bar.size > 0:
                if float(bar.mean()) < 40.0 and float(card.mean()) < 55.0:
                    return True
        return False

    def _claim_reward_popup(self) -> bool:
        got_reward = bool(
            self.confirm_click_ocr(
                "确认领取付费商店免费奖励",
                ["点击领取奖励", "点击领取", "领取奖励"],
                NikkeROI.FULL_CENTER,
                harmless=True,
                wait_after=0.4,
                name="payshop_claim_confirm",
            )
        )
        if got_reward:
            self.dismiss_popups_until_clear(max_rounds=2)
        return got_reward

    def _dismiss_spending_limit_dialog(self) -> bool:
        """处理首次进入付费商店可能弹出的年龄/消费限制确认窗，绝不触碰付费商品。"""
        hits = self.ocr_in_roi(NikkeROI.POPUP_CENTER_DIALOG, name="cash_shop_spending_limit")
        joined = " ".join(str(getattr(h, "name", h) or "") for h in hits)
        if not any(tok in joined for tok in ("消费限制", "消费上限", "年龄确认", "20岁以上")):
            return False
        if self.click_ocr(
            ["20岁以上", "无限制", "确认", "确定"],
            NikkeROI.POPUP_CENTER_DIALOG,
            wait_after=0.4,
            name="cash_shop_spending_limit_confirm",
        ):
            self.log_info("已确认付费商店年龄/消费限制弹窗")
            return True
        return False

    def _find_stepup_tab_roi(self) -> NormalizedBox | None:
        for roi in (PAYSHOP_SUB_TABS_ROI, NikkeROI.CASH_SHOP_TOP_TABS):
            hits = self.ocr_in_roi(roi, name="payshop_stepup_peek")
            for hit in hits:
                normalized = "".join(str(getattr(hit, "name", hit) or "").split()).upper()
                if any(token in normalized for token in ("STEPUP", "阶梯", "步进")):
                    return roi
        return None

    def _claim_stepup_free_pack(self) -> int:
        """检查「限时礼包 -> STEP UP」阶梯免费礼包，严格经零RMB/零钻石守卫放行。"""
        if self.is_period_done("cash_shop_stepup", "day"):
            return 0

        sub_roi = self._find_stepup_tab_roi()
        if sub_roi is None:
            cat_hits = self.ocr_in_roi(PAYSHOP_CATEGORY_ROI, name="payshop_limited_peek")
            if not any(
                any(tok in str(getattr(h, "name", h) or "") for tok in ("限时礼包", "限时", "限定"))
                for h in cat_hits
            ):
                return 0

            if not self.confirm_click_ocr(
                "切换付费商店限时礼包分类",
                ["限时礼包", "限时", "限定"],
                PAYSHOP_CATEGORY_ROI,
                harmless=True,
                wait_after=0.5,
                name="payshop_limited_cat",
            ):
                return 0

            sub_roi = self._find_stepup_tab_roi()
            if sub_roi is None:
                return 0

        if not self.confirm_click_ocr(
            "切换 STEP UP 页签",
            ["STEP UP", "STEPUP", "STEP", "阶梯", "步进"],
            sub_roi,
            harmless=True,
            wait_after=0.5,
            name="payshop_stepup_tab",
        ):
            return 0

        single_hits = self.ocr_in_roi(PAYSHOP_FREE_CARD_ROI, name="cash_shop_stepup_card")
        used_single = bool(single_hits)
        hits = single_hits or self.ocr_in_roi(NikkeROI.CASH_SHOP_FREE_GRID, name="cash_shop_stepup_grid")
        if not hits:
            return 0

        raw_texts = [str(getattr(h, "name", h) or "") for h in hits]
        if used_single:
            joined = " ".join(raw_texts).upper()
            if "售罄" in joined or "已购买" in joined or re.search(r"(?<!\d)0\s*/\s*1(?!\d)", joined):
                return 0
            if any(tok in joined for tok in FORBIDDEN_PAY_TOKENS):
                self.log_info(f"安全拦截 STEP UP 付费项：{joined}")
                return 0

        frame = self._peek_latest_frame()
        shape = getattr(frame, "shape", None)
        fw = float(shape[1]) if shape is not None and len(shape) >= 2 and shape[1] > 0 else 1280.0
        forbidden_xs: list[float] = []
        for h in hits:
            txt = str(getattr(h, "name", h) or "").upper()
            if any(tok in txt for tok in FORBIDDEN_PAY_TOKENS):
                bx = getattr(h, "x", None)
                bw = getattr(h, "width", 0.0) or 0.0
                if isinstance(bx, (int, float)):
                    forbidden_xs.append(float(bx) + float(bw) / 2.0)

        safe_hits: list[object] = []
        for h in hits:
            txt = str(getattr(h, "name", h) or "")
            if not is_safe_free_cash_shop_text(txt):
                continue
            bx = getattr(h, "x", None)
            bw = getattr(h, "width", 0.0) or 0.0
            if isinstance(bx, (int, float)) and forbidden_xs:
                cx = float(bx) + float(bw) / 2.0
                if any(abs(cx - fx) < 0.06 * fw for fx in forbidden_xs):
                    continue
            safe_hits.append(h)

        if not safe_hits:
            return 0

        self.notify_pressed()
        self.click_box(safe_hits[0])
        self._wait_step(0.5)
        self._claim_reward_popup()
        self.mark_period_done("cash_shop_stepup", "day")
        self.log_info("已安全领取 STEP UP 免费礼包")
        return 1

    def _claim_free_in_current_tab(self, tab_label: str) -> int:
        if self._is_tab_soldout():
            self.log_info(f"付费商店[{tab_label}]免费礼包已售罄，跳过")
            return 0

        from_single_card_roi = True
        hits = self.ocr_in_roi(
            PAYSHOP_FREE_CARD_ROI,
            match=["免费礼包", "免费", "FREE", "售罄", "已购买", "0/1"],
            name=f"cash_shop_{tab_label}",
        )
        if not hits:
            from_single_card_roi = False
            hits = self.ocr_in_roi(
                NikkeROI.CASH_SHOP_FREE_GRID,
                match=["免费礼包", "免费", "FREE"],
                name=f"cash_shop_{tab_label}",
            )

        if from_single_card_roi and hits:
            raw_texts = [str(getattr(h, "name", h) or "") for h in hits]
            if any(
                "售罄" in txt or "已购买" in txt or re.search(r"(?:^|\D)0/1(?:\D|$)", txt)
                for txt in raw_texts
            ):
                self.log_info(f"付费商店[{tab_label}]免费礼包已售罄，跳过")
                return 0

        safe_hits: list[object] = []
        for hit in hits:
            text = getattr(hit, "name", str(hit))
            if not is_safe_free_cash_shop_text(text):
                self.log_info(f"安全拦截付费项：{text}")
                continue
            safe_hits.append(hit)

        if not safe_hits:
            return 0

        if from_single_card_roi:
            preferred = next(
                (h for h in safe_hits if "免费礼包" in str(getattr(h, "name", h) or "")),
                safe_hits[0],
            )
            targets = [preferred]
        else:
            frame = self._peek_latest_frame()
            shape = getattr(frame, "shape", None)
            fw = float(shape[1]) if shape is not None and len(shape) >= 2 and shape[1] > 0 else 1280.0
            targets = []
            seen_xs: list[float] = []
            seen_no_coord = False
            for h in safe_hits:
                bx = getattr(h, "x", None)
                bw = getattr(h, "width", None)
                if isinstance(bx, (int, float)):
                    cx = float(bx) + float(bw or 0) / 2.0
                    if any(abs(cx - px) < 0.08 * fw for px in seen_xs):
                        continue
                    seen_xs.append(cx)
                    targets.append(h)
                elif not seen_no_coord:
                    seen_no_coord = True
                    targets.append(h)

        claimed = 0
        for hit in targets:
            self._last_step_label = f"领取付费商店[{tab_label}]免费礼包"
            self.notify_pressed()
            self.click_box(hit)
            self._wait_step(0.6)
            got_reward = self._claim_reward_popup()
            if got_reward or self._is_tab_soldout() or self._peek_latest_frame() is None:
                self.notify_progress()
                claimed += 1
        return claimed

    def run(self) -> bool:
        self.log_info("开始执行：付费商店免费礼包领取")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过付费商店免费礼包", overwrite_why=False)
            return False

        self._set_step("进入付费商店")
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
            timeout=10.0,
        )
        if not entered:
            self.log_info("未定位到付费商店入口")
            self._preserve_failure_context("未定位到付费商店入口或未能进入付费商店")
            self.back_to_lobby()
            return False

        self._dismiss_spending_limit_dialog()

        total = 0
        if self.config.get("检查STEP UP免费礼包", True):
            self._set_step("检查 STEP UP 免费礼包")
            total += self._claim_stepup_free_pack()

        # 先点击左上角“普通礼包/基本礼包”分类，确保每日/每周/每月子页签可见
        self.confirm_click_feature_or_ocr(
            "切换付费商店普通礼包分类",
            "payshop_basicpack",
            ["普通礼包", "基本礼包"],
            PAYSHOP_CATEGORY_ROI,
            harmless=True,
            wait_after=0.5,
        )

        tabs: list[tuple[str, str, str, str]] = []
        if self.config.get("检查每日免费礼包", True):
            tabs.append(("每日", "每日", "cash_shop_daily", "day"))
        if self.config.get("检查每周免费礼包", True):
            tabs.append(("每周", "每周", "cash_shop_weekly", "week"))
        if self.config.get("检查每月免费礼包", True):
            tabs.append(("每月", "每月", "cash_shop_monthly", "month"))

        for tab_name, keyword, done_key, period in tabs:
            if self.is_period_done(done_key, period):
                continue
            self._set_step(f"检查付费商店[{tab_name}]免费礼包")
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
                    self.mark_period_done(done_key, period)
                elif self._is_tab_soldout():
                    self.mark_period_done(done_key, period)
                total += count

        self.log_info(f"付费商店免费礼包检查完成，共领取 {total} 项")
        self._set_step("返回大厅")
        return self.back_to_lobby()
