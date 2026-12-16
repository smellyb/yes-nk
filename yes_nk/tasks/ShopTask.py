"""道具商店每日采购任务（普通 / 竞技场 / 废铁 / 躯体标签四商店 + shop_guard 钻石零消费护栏）。"""

from __future__ import annotations

import re
from typing import Any, Sequence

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
SHOP_REFRESH_BADGE_WIDE_ROI: NormalizedBox = (0.15, 0.40, 0.24, 0.48)
SHOP_REFRESH_BAR_ROI: NormalizedBox = (77.0 / 1280.0, 305.0 / 720.0, 236.0 / 1280.0, 348.0 / 720.0)
SHOP_REFRESH_CONFIRM_ROI: NormalizedBox = (656.0 / 1280.0, 438.0 / 720.0, 801.0 / 1280.0, 463.0 / 720.0)
SHOP_REFRESH_COST_ROI: NormalizedBox = (0.38, 0.49, 0.62, 0.58)
SHOP_SHELF_GRID_ROI: NormalizedBox = (52.0 / 1280.0, 306.0 / 720.0, 1279.0 / 1280.0, 666.0 / 720.0)
SCRAP_SHELF_GRID_ROI: NormalizedBox = (65.0 / 1280.0, 341.0 / 720.0, 1277.0 / 1280.0, 655.0 / 720.0)
SHOP_DIALOG_MAX_ROI: NormalizedBox = (721.0 / 1280.0, 401.0 / 720.0, 805.0 / 1280.0, 482.0 / 720.0)
SHOP_DIALOG_BUY_ROI: NormalizedBox = (652.0 / 1280.0, 575.0 / 720.0, 754.0 / 1280.0, 610.0 / 720.0)
# 实机购买道具弹窗底部“取消/购买”与“0钻购买”图标位于 y=0.81..0.88，超出 POPUP_CENTER_DIALOG(y2=0.82)
SHOP_DIALOG_ACTION_ROI: NormalizedBox = (0.36, 0.78, 0.66, 0.90)
# 消耗资金胶囊条位于 y=0.67..0.745（避开下方 y>=0.748 的“持有资金 249766”）
SHOP_DIALOG_COST_ROI: NormalizedBox = (0.38, 0.67, 0.64, 0.745)
# 涵盖消耗胶囊与确认按钮的安全大区域（1600x900 下为 480x225，远大于 65x65 的 shop_diamond_icon 模板）
SHOP_DIALOG_COST_ACTION_ROI: NormalizedBox = (0.36, 0.65, 0.66, 0.90)
SHOP_CLAIM_POPUP_ROI: NormalizedBox = (461.0 / 1280.0, 217.0 / 720.0, 825.0 / 1280.0, 605.0 / 720.0)
SHOP_INSUFFICIENT_ROI: NormalizedBox = (401.0 / 1280.0, 233.0 / 720.0, 870.0 / 1280.0, 512.0 / 720.0)
# PC 端 16:9 百货商店横向 10 列布局第 2~10 张单卡 ROI（步进 ~0.0844，避免跨卡混入邻卡钻石价格）
PC_SHOP_EXTRA_SLOTS: tuple[NormalizedBox, ...] = tuple(
    (round(0.059 + i * 0.0844, 4), 0.49, round(0.141 + i * 0.0844, 4), 0.72)
    for i in range(1, 10)
)
# PC 端 16:9 竞技场商店第 1 行第 3、4、5 格（元素代码手册，长名称会滚动显示）
ARENA_CODE_MANUAL_SLOTS: tuple[tuple[NormalizedBox, str], ...] = (
    ((0.228, 0.490, 0.308, 0.720), "竞技场第3格代码手册"),
    ((0.313, 0.490, 0.393, 0.720), "竞技场第4格代码手册"),
    ((0.398, 0.490, 0.477, 0.720), "竞技场第5格代码手册"),
)
# 第 6、7 格（可选“兑换竞技场通用道具”：代码手册选择宝箱、企业装备熔炉）
ARENA_GENERAL_ITEM_SLOTS: tuple[tuple[NormalizedBox, str], ...] = (
    ((0.482, 0.490, 0.562, 0.720), "竞技场第6格代码手册宝箱"),
    ((0.567, 0.490, 0.647, 0.720), "竞技场第7格企业装备熔炉"),
)
ARENA_TAB_FIXED_POS: tuple[float, float] = (0.020, 0.628)

_JEWEL_DISCLAIMER_SNIPPETS: tuple[str, ...] = (
    "使用珠宝招募或购买道具时，优先扣除免费珠宝。",
    "使用珠宝招募或购买道具时，优先扣除免费珠宝",
    "免费珠宝不足时，自动扣除付费珠宝。",
    "免费珠宝不足时，自动扣除付费珠宝",
    "优先扣除免费珠宝",
    "自动扣除付费珠宝",
)

ARENA_CODE_MANUAL_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("shop_code_feng", "风代码"),
    ("shop_code_huo", "火代码"),
    ("shop_code_dian", "电代码"),
    ("shop_code_wu", "物理代码"),
    ("shop_code_shui", "水代码"),
)
ARENA_GENERAL_TEMPLATES: tuple[tuple[str, str], ...] = (
    ("shop_codebook", "代码手册宝箱"),
    ("shop_copgearforge", "企业装备熔炉"),
)
ARENA_ITEM_TEMPLATES: tuple[tuple[str, str], ...] = (
    ARENA_CODE_MANUAL_TEMPLATES + ARENA_GENERAL_TEMPLATES
)

SCRAP_ITEM_SPECS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("shop_scrap_diamond", ("珠宝", "钻石"), "废铁珠宝"),
    ("shop_scrap_redeyes1h", ("红眼1h", "芯尘1h", "红眼", "芯尘"), "废铁红眼1h"),
    ("shop_scrap_redeyes2h", ("红眼2h", "芯尘2h"), "废铁红眼2h"),
)
SCRAP_BONE_ITEM_SPECS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("", ("优秀团队合作宝箱", "团队合作宝箱"), "废铁合作宝箱"),
    ("", ("保养工具箱II", "保养工具箱"), "废铁保养工具箱"),
    ("", ("企业精选武装",), "废铁企业精选武装"),
)

_ARENA_ELEMENT_TEMPLATE_MAP: dict[str, str] = {
    "风": "shop_code_feng",
    "风压": "shop_code_feng",
    "火": "shop_code_huo",
    "燃烧": "shop_code_huo",
    "电": "shop_code_dian",
    "电击": "shop_code_dian",
    "铁": "shop_code_wu",
    "铁甲": "shop_code_wu",
    "物理": "shop_code_wu",
    "水": "shop_code_shui",
    "水冷": "shop_code_shui",
}
_ARENA_TEMPLATE_OCR_KEYWORDS: dict[str, tuple[str, ...]] = {
    "shop_code_feng": ("风压", "风代码", "风"),
    "shop_code_huo": ("燃烧", "火代码", "火"),
    "shop_code_dian": ("电击", "电代码", "电"),
    "shop_code_wu": ("铁甲", "物理代码", "物理"),
    "shop_code_shui": ("水冷", "水代码", "水"),
}

_PAID_RMB_TOKENS = ("￥", "¥", "RMB", "$", "USD", "付费", "元")


class ShopTask(BaseNikkeTask):
    frozen_retry = False
    done_keys: dict[str, str] = {
        "shop_general": "day",
        "shop_arena": "day",
        "shop_scrap": "week",
        "shop_bodytag": "day",
    }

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
                "购买竞技场商店技能书": True,
                "竞技场商店代码元素优先": "",
                "兑换竞技场通用道具": False,
                "兑换废铁商店道具": False,
                "兑换躯体标签商店道具": False,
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

    def _has_real_wide_frame(self) -> bool:
        frame = self._peek_latest_frame()
        try:
            import numpy as np
        except Exception:
            return False
        if not isinstance(frame, np.ndarray) or frame.ndim < 3:
            return False
        fh, fw = int(frame.shape[0]), int(frame.shape[1])
        return fh >= 200 and fw >= 1280 and float(frame.std()) >= 5.0

    def _is_shop_card_soldout_visual(self, box: NormalizedBox) -> bool:
        """实帧下通过卡片白底亮度与 SOLD OUT 横条双指标判断售罄暗化。"""
        frame = self._peek_latest_frame()
        try:
            import numpy as np
        except Exception:
            return False
        if not isinstance(frame, np.ndarray) or frame.ndim < 3:
            return False
        fh, fw = int(frame.shape[0]), int(frame.shape[1])
        if fh < 200 or fw < 300 or float(frame.mean()) <= 45.0 or float(frame.std()) < 5.0:
            return False
        x1 = max(0, int(box[0] * fw))
        x2 = min(fw, int(box[2] * fw))
        bh = box[3] - box[1]
        y1 = max(0, int((box[1] + 0.03 * bh) * fh))
        y2 = min(fh, int((box[1] + 0.58 * bh) * fh))
        if x2 <= x1 + 4 or y2 <= y1 + 4:
            return False
        if float(frame[y1:y2, x1:x2].mean()) < 110.0:
            return True
        sy1 = max(0, int((box[1] + 0.36 * bh) * fh))
        sy2 = min(fh, int((box[1] + 0.55 * bh) * fh))
        if sy2 > sy1 + 2:
            strip = frame[sy1:sy2, x1:x2]
            b_ch = strip[:, :, 0].astype(np.float32)
            g_ch = strip[:, :, 1].astype(np.float32)
            r_ch = strip[:, :, 2].astype(np.float32)
            lum = 0.114 * b_ch + 0.587 * g_ch + 0.299 * r_ch
            if float((lum < 100.0).mean()) > 0.70 and float(lum.std()) < 30.0:
                return True
        return False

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
        *,
        fixed_pos: tuple[float, float] | None = None,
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
            if self.click_ocr(ocr_keywords, NikkeROI.SHOP_SIDE_TABS, wait_after=0.4, name=page_name):
                return True
            if fixed_pos is not None and self._has_real_wide_frame():
                self.notify_pressed()
                self.click_relative(fixed_pos[0], fixed_pos[1])
                self._wait_step(0.4)
                return True
            return False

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
        # 必须先剥离“免费珠宝不足时，自动扣除付费珠宝”底部固定声明，否则“不足”二字会误杀全部购买弹窗
        cleaned = self._strip_jewel_disclaimer(joined)
        return any(tok in cleaned for tok in ("不足", "资金不足", "道具不足"))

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
        self.dismiss_transient_popups(max_rounds=2)

    @staticmethod
    def _strip_jewel_disclaimer(text: str) -> str:
        # 先兼容 OCR 在中文免责声明中间插入空格的场景
        cleaned = re.sub(
            r"(?:使用\s*珠\s*宝\s*招\s*募\s*或\s*购\s*买\s*道\s*具\s*时[，,]?\s*)?(?:优\s*先\s*扣\s*除\s*免\s*费\s*珠\s*宝[。.]?\s*)?(?:免\s*费\s*珠\s*宝\s*不\s*足\s*时[，,]?\s*自\s*动\s*扣\s*除\s*付\s*费\s*珠\s*宝[。.]?)?",
            "",
            text,
        )
        for snippet in _JEWEL_DISCLAIMER_SNIPPETS:
            cleaned = cleaned.replace(snippet, "")
        return cleaned

    def _has_zero_diamond_buy_btn(self) -> bool:
        return (
            self.find_feature_in_roi("shop_0zuanpay_btn", box=SHOP_DIALOG_ACTION_ROI) is not None
            or self.find_feature_in_roi("shop_0zuanpay_btn", box=NikkeROI.POPUP_CENTER_DIALOG) is not None
        )

    def _buy_dialog_visible(self, check_name: str, *, allow_zero_btn: bool = False) -> bool:
        if allow_zero_btn and self._has_zero_diamond_buy_btn():
            return True
        if (
            self.has_ocr(SHOP_DIALOG_ACTION_ROI, ["购买", "确认", "取消"], name=check_name)
            or self.has_ocr(SHOP_DIALOG_BUY_ROI, ["购买", "确认"], name=check_name)
        ):
            return True
        # 注意：普通商店背景横幅“可以购买常用的物品。”正好落在 POPUP_CENTER_DIALOG，禁止把含“购买”的说明文字误判为已打开弹窗
        center_hits = self.ocr_in_roi(NikkeROI.POPUP_CENTER_DIALOG, name=check_name)
        center_texts = [str(getattr(h, "name", "") or "").strip() for h in center_hits]
        joined = " ".join(center_texts)
        if any(tok in joined for tok in ("购买道具", "消耗资金", "持有资金")):
            return True
        return any(txt in ("购买", "确认") for txt in center_texts)

    def _dialog_has_forbidden_cost(
        self,
        allow_diamond_reward_title: bool = False,
        *,
        allow_zero_diamond: bool = False,
    ) -> bool:
        """在确认弹窗内二次检查是否误触发钻石或 RMB 支付。"""
        buy_btn_hits = self.ocr_in_roi(SHOP_DIALOG_BUY_ROI, name="shop_buy_btn_safety")
        buy_btn_text = self._strip_jewel_disclaimer(
            " ".join(getattr(h, "name", str(h)) for h in buy_btn_hits).upper()
        )
        if any(tok in buy_btn_text for tok in _PAID_RMB_TOKENS):
            return True
        # SHOP_DIALOG_BUY_ROI 只有 128x44 像素，直接搜 65x65 的 shop_diamond_icon 会触发 OpenCV Assertion；
        # 改用 480x225 的 SHOP_DIALOG_COST_ACTION_ROI，且 allow_zero_diamond=True 时 0 钻图标由下方费用 OCR 精确校验。
        if not allow_zero_diamond and (
            self.find_feature_in_roi("shop_diamond_icon", box=SHOP_DIALOG_COST_ACTION_ROI)
            is not None
        ):
            if not (
                self.capture_frame() is None
                and self.find_feature_in_roi("shop_free_icon", box=SHOP_DIALOG_COST_ACTION_ROI)
                is not None
            ):
                return True

        dialog_hits = self.ocr_in_roi(NikkeROI.POPUP_CENTER_DIALOG, name="shop_dialog_safety")
        dialog_text = " ".join(getattr(h, "name", str(h)) for h in dialog_hits).upper()
        stripped_dialog = self._strip_jewel_disclaimer(dialog_text)
        if any(tok in stripped_dialog for tok in _PAID_RMB_TOKENS):
            return True

        if not allow_diamond_reward_title and any(
            tok in stripped_dialog for tok in FORBIDDEN_CURRENCY_KEYWORDS
        ):
            return True

        cost_hits = self.ocr_in_roi(SHOP_DIALOG_COST_ROI, name="shop_cost_pill_safety")
        cost_text = self._strip_jewel_disclaimer(
            " ".join(getattr(h, "name", str(h)) for h in cost_hits).upper()
        )
        if any(tok in cost_text for tok in _PAID_RMB_TOKENS):
            return True
        cost_no_held = re.sub(r"持有资金.*", "", cost_text)
        cost_no_pct = re.sub(r"\d+\s*%", "", cost_no_held)
        nonzero_cost = [int(n) for n in re.findall(r"\d+", cost_no_pct) if int(n) > 0]
        is_explicit_zero_cost = (
            "100%" in cost_text
            or "免费" in cost_text
            or "FREE" in cost_text
            or (bool(re.search(r"(?:^|\D)0(?:\D|$)", cost_no_pct)) and not nonzero_cost)
        )

        if allow_zero_diamond:
            # 注意：shop_0zuanpay_btn 仅匹配“购买”蓝色按钮图标，不能单独证明价格为 0；
            # 若实机读到费用胶囊区域，必须明确看到 100% / 免费 / 0 才允许放行，90 钻等非零价格一律拦截。
            if cost_no_held.strip():
                return not is_explicit_zero_cost
            if "100%" in dialog_text or "免费" in stripped_dialog:
                return False
            if self.capture_frame() is None and self._has_zero_diamond_buy_btn():
                return False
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
            self.dismiss_transient_popups(max_rounds=2)
            return False, True

        if click_max:
            if not self.click_ocr(["MAX", "MA"], SHOP_DIALOG_MAX_ROI, wait_after=0.25, name="shop_max"):
                self.click_ocr(["MAX"], NikkeROI.POPUP_CENTER_DIALOG, wait_after=0.25, name="shop_max")

        if self._dialog_has_forbidden_cost(
            allow_diamond_reward_title=allow_diamond_reward_title,
            allow_zero_diamond=prefer_zero_diamond_btn,
        ):
            self.log_info(f"安全拦截：购买弹窗检测到高危付费标识，取消 {label}")
            self.dismiss_popups_until_clear(max_rounds=2)
            return False, False

        confirmed = False
        if prefer_zero_diamond_btn and self._has_zero_diamond_buy_btn():
            confirmed = (
                self.confirm_click_feature_or_ocr(
                    label,
                    "shop_0zuanpay_btn",
                    ["购买", "确认"],
                    SHOP_DIALOG_ACTION_ROI,
                    harmless=False,
                    wait_after=0.6,
                )
                or self.confirm_click_feature_or_ocr(
                    label,
                    "shop_0zuanpay_btn",
                    ["购买", "确认"],
                    NikkeROI.POPUP_CENTER_DIALOG,
                    harmless=False,
                    wait_after=0.6,
                )
            )
        if not confirmed:
            confirmed = (
                self.confirm_click_ocr(
                    label,
                    ["购买", "确认"],
                    SHOP_DIALOG_BUY_ROI,
                    harmless=False,
                    wait_after=0.6,
                    name="shop_buy_confirm",
                )
                or self.confirm_click_ocr(
                    label,
                    ["购买", "确认"],
                    SHOP_DIALOG_ACTION_ROI,
                    harmless=False,
                    wait_after=0.6,
                    name="shop_buy_confirm",
                )
                or self.confirm_click_ocr(
                    label,
                    ["购买", "确认"],
                    NikkeROI.POPUP_CENTER_DIALOG,
                    harmless=False,
                    wait_after=0.6,
                    name="shop_buy_confirm",
                )
            )

        if not confirmed:
            self.dismiss_popups_until_clear(max_rounds=2)
            return False, False

        if self._has_real_wide_frame() or getattr(self, "_force_purchase_race", False):
            winner, _val = self.race_until(
                {
                    "insufficient": self._has_insufficient_currency,
                    "reward": lambda: self.has_ocr(
                        SHOP_CLAIM_POPUP_ROI,
                        ["点击领取奖励", "点击领取", "领取奖励"],
                        name="shop_claim_popup",
                    ),
                },
                timeout=2.0,
                poll_interval=0.15,
            )
            if winner == "insufficient":
                self.dismiss_transient_popups(max_rounds=2)
                return False, True
            if winner == "reward":
                self._click_claim_reward_popup()
                return True, False

        if self._has_insufficient_currency():
            self.dismiss_transient_popups(max_rounds=2)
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
            target_check=lambda _fr: self._buy_dialog_visible("shop_buy_dialog_check", allow_zero_btn=True),
            label="打开普通商店首格免费商品",
            harmless=True,
        )
        if not opened_buy:
            self.dismiss_popups_until_clear(max_rounds=1)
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
        frame = self._peek_latest_frame()
        shape = getattr(frame, "shape", None)
        has_real_frame = (
            frame is not None
            and shape is not None
            and len(shape) >= 2
            and int(shape[0]) >= 200
            and int(shape[1]) >= 300
        )
        if (
            has_real_frame
            and not allow_credit
            and (
                bought > 0
                or self._is_soldout_in_roi(BASIC_SHOP_SOLDOUT_ROI)
                or self._is_soldout_in_roi(BASIC_SHOP_FIRST_SLOT_ROI)
            )
        ):
            return bought

        shelf_slots = (
            PC_SHOP_EXTRA_SLOTS
            if (has_real_frame and int(shape[1]) >= 1280)
            else NikkeROI.SHOP_SHELF_SLOTS
        )
        for idx, slot_box in enumerate(shelf_slots):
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
                target_check=lambda _fr: self._buy_dialog_visible(
                    "shop_buy_dialog_check",
                    allow_zero_btn=True,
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
        has_free_badge = (
            self.has_ocr(SHOP_REFRESH_BADGE_WIDE_ROI, ["免费"], name="shop_refresh_badge_free")
            or self.has_ocr(SHOP_REFRESH_BADGE_ROI, ["免费"], name="shop_refresh_badge_free")
        )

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

        refresh_hits = self.ocr_in_roi(
            NikkeROI.POPUP_CENTER_DIALOG,
            name="shop_free_refresh_check",
        )
        refresh_dialog_text = " ".join(getattr(h, "name", str(h)) for h in refresh_hits)
        stripped_refresh_text = self._strip_jewel_disclaimer(refresh_dialog_text).upper()
        has_forbidden_in_refresh = any(
            tok in stripped_refresh_text for tok in (*FORBIDDEN_CURRENCY_KEYWORDS, *_PAID_RMB_TOKENS)
        )
        cost_hits = self.ocr_in_roi(SHOP_REFRESH_COST_ROI, name="shop_refresh_cost_check")
        cost_text = re.sub(
            r"持有资金.*",
            "",
            " ".join(getattr(h, "name", str(h)) for h in cost_hits),
        )
        nonzero_digits = [int(m) for m in re.findall(r"\d+", cost_text) if int(m) > 0]
        cost_clean = (
            not nonzero_digits
            and not has_forbidden_in_refresh
            and not any(tok in cost_text.upper() for tok in _PAID_RMB_TOKENS)
        )
        free_refresh = bool(
            ("免费" in stripped_refresh_text or "FREE" in stripped_refresh_text or has_free_badge)
            and cost_clean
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
        self._set_step("扫描普通商店")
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
            self._set_step("免费刷新商店")
            bought += self._scan_and_buy_current_shelf()
        return bought

    def _buy_arena_slot_box(self, slot_box: NormalizedBox, label: str, ocr_name: str) -> tuple[bool, bool]:
        """点击并购买单个竞技场商品格（兼容长商品名滚动），返回 (是否购入, 是否兑换券不足)。"""
        if self._is_soldout_in_roi(slot_box) or self._is_shop_card_soldout_visual(slot_box):
            self.log_info(f"{label} 已售罄，跳过")
            return False, False
        ocr_hits = self.ocr_in_roi(slot_box, name=ocr_name)
        joined = " ".join(getattr(item, "name", str(item)) for item in ocr_hits)
        has_diamond = self.find_feature_in_roi("shop_diamond_icon", box=slot_box) is not None
        if (
            has_diamond
            or any(tok in joined for tok in (*SOLD_OUT_KEYWORDS, "0/1"))
            or any(tok in joined.upper() for tok in (*FORBIDDEN_CURRENCY_KEYWORDS, *_PAID_RMB_TOKENS))
        ):
            self.log_info(f"{label} 检测到售罄或高危货币标识，跳过")
            return False, False

        x1, y1, x2, y2 = slot_box
        opened_buy = self.enter_page(
            "arena_shop_buy_dialog",
            lambda cx=(x1 + x2) / 2, cy=(y1 + y2) / 2: self.click_relative(cx, cy),
            target_check=lambda _fr: self._buy_dialog_visible("arena_buy_dialog_check"),
            label=f"打开{label}",
            harmless=True,
        )
        if not opened_buy:
            self.dismiss_transient_popups(max_rounds=1)
            return False, False
        return self._complete_dialog_purchase(
            f"确认购买{label}",
            click_max=False,
        )

    def _parse_arena_preferred_templates(self) -> list[str]:
        raw = str(self.config.get("竞技场商店代码元素优先", "") or "").strip()
        if not raw:
            return []
        templates: list[str] = []
        for token in re.split(r"[,，、;\s]+", raw):
            t = token.strip()
            if not t:
                continue
            feat = _ARENA_ELEMENT_TEMPLATE_MAP.get(t)
            if feat and feat not in templates:
                templates.append(feat)
        return templates

    def _slot_matches_preferred_element(
        self,
        slot_box: NormalizedBox,
        preferred_feats: Sequence[str],
        ocr_name: str,
    ) -> bool:
        for feat in preferred_feats:
            if self.find_feature_in_roi(feat, box=slot_box) is not None:
                return True
        hits = self.ocr_in_roi(slot_box, name=ocr_name)
        joined = " ".join(str(getattr(h, "name", h) or "") for h in hits)
        if not joined:
            return False
        for feat in preferred_feats:
            if any(kw in joined for kw in _ARENA_TEMPLATE_OCR_KEYWORDS.get(feat, ())):
                return True
        return False

    def _scan_arena_shop(self) -> int:
        """切换至竞技场商店，按格子坐标（适配滚动长商品名与同元素多槽）与模板/OCR 采购代码手册。"""
        self._set_step("扫描竞技场商店")
        buy_code_manuals = bool(self.config.get("购买竞技场商店技能书", True))
        buy_general = bool(self.config.get("兑换竞技场通用道具", False))
        if not buy_code_manuals and not buy_general:
            return 0

        switched = self._switch_shop_tab(
            "arena_shop",
            ("shop_arena_tab_v2", "shop_arena_tab"),
            ("竞技场商店", "竞技场"),
            "切换竞技场商店",
            fixed_pos=ARENA_TAB_FIXED_POS,
        )
        if not switched:
            self.log_info("未检测到竞技场商店页签，跳过竞技场商店采购")
            return 0

        bought = 0
        preferred_feats = self._parse_arena_preferred_templates()
        if self._has_real_wide_frame() or getattr(self, "_force_arena_wide_slots", False):
            target_slots: list[tuple[NormalizedBox, str]] = []
            if buy_code_manuals:
                for idx, (slot_box, label) in enumerate(ARENA_CODE_MANUAL_SLOTS):
                    if preferred_feats and not self._slot_matches_preferred_element(
                        slot_box,
                        preferred_feats,
                        f"arena_shop_elem_{idx}",
                    ):
                        continue
                    target_slots.append((slot_box, label))
            if buy_general:
                target_slots.extend(ARENA_GENERAL_ITEM_SLOTS)
            for idx, (slot_box, label) in enumerate(target_slots):
                self.watch_frame(self.capture_frame())
                ok_buy, insufficient = self._buy_arena_slot_box(
                    slot_box,
                    label,
                    f"arena_shop_slot_{idx}",
                )
                if insufficient:
                    self.log_info("竞技场兑换货币不足，停止竞技场商店采购")
                    return bought
                if ok_buy:
                    bought += 1
            return bought

        code_templates: tuple[tuple[str, str], ...] = ()
        if buy_code_manuals:
            if preferred_feats:
                code_templates = tuple(
                    (fn, lbl) for fn, lbl in ARENA_CODE_MANUAL_TEMPLATES if fn in preferred_feats
                )
            else:
                code_templates = ARENA_CODE_MANUAL_TEMPLATES
        templates = code_templates + (ARENA_GENERAL_TEMPLATES if buy_general else ())
        matched_templates = False
        for feat_name, label in templates:
            prev_sig: tuple[Any, ...] | None = None
            for _dup in range(3):
                self.watch_frame(self.capture_frame())
                hit = self.find_feature_in_roi(feat_name, box=SHOP_SHELF_GRID_ROI)
                if hit is None:
                    break
                cur_sig = (
                    round(float(getattr(hit, "x", 0.0) or 0.0), 1),
                    round(float(getattr(hit, "y", 0.0) or 0.0), 1),
                    round(float(getattr(hit, "width", 0.0) or 0.0), 1),
                    round(float(getattr(hit, "height", 0.0) or 0.0), 1),
                )
                if _dup > 0 and self._peek_latest_frame() is None and cur_sig == prev_sig:
                    break
                prev_sig = cur_sig
                matched_templates = True
                opened = self.enter_page(
                    "arena_shop_buy_dialog",
                    lambda h=hit: self.click_box(h),
                    target_check=lambda _fr: self._buy_dialog_visible("arena_buy_dialog_check"),
                    label=f"打开竞技场商品[{label}]",
                    harmless=True,
                )
                if not opened:
                    break
                ok_buy, insufficient = self._complete_dialog_purchase(
                    f"确认购买竞技场商品[{label}]",
                    click_max=False,
                )
                if insufficient:
                    self.log_info("竞技场兑换货币不足，停止竞技场商店采购")
                    return bought
                if ok_buy:
                    bought += 1
                else:
                    break
                if self._peek_latest_frame() is None and cur_sig == (0.0, 0.0, 0.0, 0.0):
                    break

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
                    target_check=lambda _fr: self._buy_dialog_visible("arena_buy_dialog_check"),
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

    @staticmethod
    def _box_iou(a: Any, b: Any) -> float:
        ax1 = float(getattr(a, "x", 0.0) or 0.0)
        ay1 = float(getattr(a, "y", 0.0) or 0.0)
        aw = max(0.0, float(getattr(a, "width", 0.0) or 0.0))
        ah = max(0.0, float(getattr(a, "height", 0.0) or 0.0))
        bx1 = float(getattr(b, "x", 0.0) or 0.0)
        by1 = float(getattr(b, "y", 0.0) or 0.0)
        bw = max(0.0, float(getattr(b, "width", 0.0) or 0.0))
        bh = max(0.0, float(getattr(b, "height", 0.0) or 0.0))
        if aw <= 0.0 or ah <= 0.0 or bw <= 0.0 or bh <= 0.0:
            return 0.0
        ax2, ay2 = ax1 + aw, ay1 + ah
        bx2, by2 = bx1 + bw, by1 + bh
        ix1, iy1 = max(ax1, bx1), max(ay1, by1)
        ix2, iy2 = min(ax2, bx2), min(ay2, by2)
        if ix2 <= ix1 or iy2 <= iy1:
            return 0.0
        inter = (ix2 - ix1) * (iy2 - iy1)
        union = aw * ah + bw * bh - inter
        return inter / union if union > 0.0 else 0.0

    def _scan_scrap_shop(self) -> int:
        """切换至废铁商店，按废铁核心(core)与遗骸(bone)双货币独立容错采购并支持下滑续扫。"""
        self._set_step("扫描废铁商店")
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
        exhausted: dict[str, bool] = {"core": False, "bone": False}
        has_real_wide = self._has_real_wide_frame()
        max_scrolls = 2 if (has_real_wide and callable(getattr(self, "swipe_relative", None))) else 0

        all_specs: list[tuple[str, str, tuple[str, ...], str]] = [
            ("core", fn, kws, lbl) for fn, kws, lbl in SCRAP_ITEM_SPECS
        ] + [
            ("bone", fn, kws, lbl) for fn, kws, lbl in SCRAP_BONE_ITEM_SPECS
        ]

        for scroll_idx in range(max_scrolls + 1):
            seen_boxes: list[Any] = []
            frame = self._peek_latest_frame()
            shape = getattr(frame, "shape", None)
            fh = int(shape[0]) if (shape is not None and len(shape) >= 2) else 720
            grid_top_px = SCRAP_SHELF_GRID_ROI[1] * fh

            for spec_idx, (bucket, feat_name, ocr_keywords, label) in enumerate(all_specs):
                if exhausted[bucket]:
                    continue
                self.watch_frame(self.capture_frame())
                hit = None
                if feat_name:
                    hit = self.find_feature_in_roi(feat_name, box=SCRAP_SHELF_GRID_ROI)
                if hit is None:
                    if bucket == "core":
                        ocr_hits = self.ocr_in_roi(
                            SCRAP_SHELF_GRID_ROI,
                            match=list(ocr_keywords),
                            name=f"scrap_{feat_name}",
                        )
                    else:
                        raw_hits = self.ocr_in_roi(
                            SCRAP_SHELF_GRID_ROI,
                            name=f"scrap_bone_{spec_idx}",
                        )
                        ocr_hits = [
                            h
                            for h in raw_hits
                            if any(kw in str(getattr(h, "name", h) or "") for kw in ocr_keywords)
                        ]
                    safe_hits = [
                        h
                        for h in ocr_hits
                        if not any(tok in getattr(h, "name", str(h)).upper() for tok in _PAID_RMB_TOKENS)
                    ]
                    hit = safe_hits[0] if safe_hits else None
                if hit is None:
                    continue

                if has_real_wide:
                    hy = getattr(hit, "y", None)
                    if isinstance(hy, (int, float)) and float(hy) < grid_top_px + 0.015 * fh:
                        continue
                if any(self._box_iou(hit, prev) > 0.5 for prev in seen_boxes):
                    continue
                seen_boxes.append(hit)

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
                    self.log_info(f"废铁商店[{bucket}]货币不足，跳过该货币剩余商品")
                    exhausted[bucket] = True
                    continue
                if ok_buy:
                    bought += 1

            if scroll_idx >= max_scrolls or all(exhausted.values()):
                break
            swipe_fn = getattr(self, "swipe_relative", None)
            if not callable(swipe_fn):
                break
            swipe_fn(0.50, 0.78, 0.50, 0.42, duration=0.45)
            self._wait_step(0.4)
        return bought

    def _scan_bodytag_shop(self) -> int:
        """切换至躯体标签商店，按 40% / SALE 查找高折扣商品并 MAX 兑换。"""
        self._set_step("扫描躯体标签商店")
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
            target_check=lambda _fr: self._buy_dialog_visible("bodytag_buy_dialog_check"),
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
        do_general = bool(self.config.get("购买普通商店道具", True)) and not self.is_period_done(
            "shop_general", "day"
        )
        do_arena = (
            bool(self.config.get("购买竞技场商店技能书", True))
            or bool(self.config.get("兑换竞技场通用道具", False))
        ) and not self.is_period_done("shop_arena", "day")
        do_scrap = bool(self.config.get("兑换废铁商店道具", False)) and not self.is_period_done(
            "shop_scrap", "week"
        )
        do_bodytag = bool(self.config.get("兑换躯体标签商店道具", False)) and not self.is_period_done(
            "shop_bodytag", "day"
        )
        if not (do_general or do_arena or do_scrap or do_bodytag):
            self.log_info("各启用的商店周期任务均已完成，跳过进入百货商店")
            return True

        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self.log_error("无法回到大厅，跳过商店采购")
            self._preserve_failure_context("无法回到游戏大厅，跳过道具商店采购", overwrite_why=False)
            return False

        self._set_step("进入道具商店")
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
            timeout=10.0,
        )
        if not entered:
            self.log_info("未定位到商店入口")
            self._preserve_failure_context("未定位到道具商店入口或未能进入商店")
            self.back_to_lobby()
            return False

        total_bought = 0
        if do_general:
            total_bought += self._scan_basic_shop()
            self.mark_period_done("shop_general", "day")

        if do_arena:
            total_bought += self._scan_arena_shop()
            self.mark_period_done("shop_arena", "day")

        if do_scrap:
            total_bought += self._scan_scrap_shop()
            self.mark_period_done("shop_scrap", "week")

        if do_bodytag:
            total_bought += self._scan_bodytag_shop()
            self.mark_period_done("shop_bodytag", "day")

        self.log_info(f"道具商店采购结束，本次共购入 {total_bought} 项商品")
        self._set_step("返回大厅")
        return self.back_to_lobby()
