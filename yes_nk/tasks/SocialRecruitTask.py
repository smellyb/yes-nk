"""社交点招募日常任务（闭环状态机 + 珠宝卡池绝对防误抽护栏）。"""

from __future__ import annotations

import re

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask

# MaaNikke 1280x720 招募页面局部 ROI
RECRUIT_POINTS_SHOP_ROI: NormalizedBox = (573.0 / 1280.0, 69.0 / 720.0, 677.0 / 1280.0, 105.0 / 720.0)
RECRUIT_DAILY_FREE_ROI: NormalizedBox = (421.0 / 1280.0, 552.0 / 720.0, 870.0 / 1280.0, 636.0 / 720.0)
RECRUIT_SOCIAL_TITLE_ROI: NormalizedBox = (557.0 / 1280.0, 513.0 / 720.0, 724.0 / 1280.0, 568.0 / 720.0)
RECRUIT_SINGLE_BTN_ROI: NormalizedBox = (456.0 / 1280.0, 555.0 / 720.0, 646.0 / 1280.0, 625.0 / 720.0)
RECRUIT_NEXT_BTN_ROI: NormalizedBox = (1143.0 / 1280.0, 268.0 / 720.0, 1279.0 / 1280.0, 463.0 / 720.0)
RECRUIT_SKIP_ROI: NormalizedBox = (1150.0 / 1280.0, 0.0, 1.0, 60.0 / 720.0)
RECRUIT_OVER_ROI: NormalizedBox = (647.0 / 1280.0, 624.0 / 720.0, 802.0 / 1280.0, 698.0 / 720.0)
_RECRUIT_ENTRY_NAV_ROI: NormalizedBox = (0.56, 0.85, 0.70, 0.995)
_RECRUIT_ENTRY_FIXED_POS: tuple[float, float] = (0.612, 0.945)
_RECRUIT_SKIP_SEARCH_ROI: NormalizedBox = (
    NikkeROI.POPUP_TOP_RIGHT_CLOSE[0], 0.0, 1.0, NikkeROI.POPUP_TOP_RIGHT_CLOSE[3],
)
_RECRUIT_RESULT_SEARCH_ROI: NormalizedBox = (
    NikkeROI.RECRUIT_RESULT_ACTIONS[0],
    NikkeROI.RECRUIT_RESULT_ACTIONS[1],
    NikkeROI.RECRUIT_RESULT_ACTIONS[2],
    max(NikkeROI.RECRUIT_RESULT_ACTIONS[3], NikkeROI.POPUP_BOTTOM_DISMISS[3]),
)
_RECRUIT_BANNER_TEXT_ROI: NormalizedBox = (
    *NikkeROI.FULL_CENTER[:3], NikkeROI.RECRUIT_PULL_AREA[3],
)
_RECRUIT_SINGLE_LABELS = ("招募1次", "招募1名", "单次招募")
_RECRUIT_PULL_LABELS = (*_RECRUIT_SINGLE_LABELS, "招募10次", "招募10名")

_FORBIDDEN_FREE_RECRUIT_TOKENS = ("珠宝", "钻石", "付费", "RMB", "￥", "¥")


def is_social_recruit_banner(banner_text: str) -> bool:
    """安全校验：仅当卡池文案明确指向社交点/友情点招募时返回 True。"""
    normalized = banner_text.strip()
    return ("社交" in normalized or "友情" in normalized) and "限定" not in normalized


class SocialRecruitTask(BaseNikkeTask):
    frozen_retry = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "社交点招募（日常 1 抽）"
        self.description = "优先检查每日免费单抽，再按需切换到社交点数招募卡池执行招募，内置珠宝卡池防误抽护栏。"
        self.default_config.update(
            {
                "领取每日免费单抽": True,
                "每日免费单抽后仍抽社交点": False,
                "仅执行单抽 (10 社交点)": True,
                "切换卡池最大翻页次数": 6,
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

    def _finish_recruit_animation(self) -> None:
        """轮询等待并跳过招募演出动画，随后确认结算/弹窗直到回到招募界面。"""
        has_real_frame = False
        try:
            import numpy as _np

            has_real_frame = isinstance(self._peek_latest_frame(), _np.ndarray)
        except Exception:
            has_real_frame = False

        if not has_real_frame:
            if not self.click_ocr(["SKIP", "跳过"], RECRUIT_SKIP_ROI, wait_after=0.9, name="recruit_skip"):
                self.click_ocr(["SKIP", "跳过"], NikkeROI.POPUP_TOP_RIGHT_CLOSE, wait_after=0.9, name="recruit_skip")
            over_hits = self.ocr_in_roi(RECRUIT_OVER_ROI, name="recruit_over_check")
            over_text = " ".join(getattr(h, "name", str(h)) for h in over_hits)
            if any(tok in over_text for tok in ("再招募", "不足")):
                self.confirm_click_ocr(
                    "确认招募结果",
                    ["确认", "确定"],
                    NikkeROI.POPUP_BOTTOM_DISMISS,
                    harmless=True,
                    wait_after=0.5,
                    name="recruit_confirm",
                )
            else:
                self.click_ocr(
                    ["确认", "确定"],
                    NikkeROI.POPUP_BOTTOM_DISMISS,
                    wait_after=0.5,
                    name="recruit_confirm",
                )
            self.dismiss_popups_until_clear(max_rounds=2)
            return

        # 实机动画前 ~2-3 秒为 RECRUITMENT 转场/电梯门，需轮询等待“▶▶ 跳过”出现后再退出
        deadline = self._now() + 20.0
        skipped = False
        last_tap_at = self._now()
        while self._now() < deadline:
            self.watch_frame(self.capture_frame())
            if self.click_ocr(["跳过", "SKIP"], _RECRUIT_SKIP_SEARCH_ROI, wait_after=0.6, name="recruit_skip"):
                skipped = True
                self.notify_progress()
                last_tap_at = self._now()
                continue

            if self.click_ocr(
                ["确认", "确定", "返回", "点击画面继续", "点击继续"],
                _RECRUIT_RESULT_SEARCH_ROI,
                wait_after=0.5,
                name="recruit_confirm",
            ):
                self.notify_progress()
                last_tap_at = self._now()
                continue

            if self.has_ocr(RECRUIT_POINTS_SHOP_ROI, ["积分商店"], name="recruit_points_shop_check") or self.has_ocr(
                NikkeROI.RECRUIT_PULL_AREA,
                _RECRUIT_PULL_LABELS,
                name="recruit_page_check",
            ):
                break

            if skipped and self._now() - last_tap_at >= 2.2:
                self.notify_pressed()
                self.click_relative(0.50, 0.86)
                last_tap_at = self._now()
                self._wait_step(0.5)
                continue

            self._timed_sleep(0.45)

        self.dismiss_popups_until_clear(max_rounds=2)

    def _try_daily_free_recruit(self) -> bool:
        """优先检查并领取“每日免费1次”单抽，严防误点付费按钮。"""
        hits = self.ocr_in_roi(
            RECRUIT_DAILY_FREE_ROI,
            match=["每日免费1次", "每日免费"],
            name="recruit_daily_free",
        )
        for hit in hits:
            text = str(getattr(hit, "name", hit) or "")
            normalized = "".join(text.upper().split())
            if "每日免费" not in normalized:
                continue
            if any(tok in normalized for tok in _FORBIDDEN_FREE_RECRUIT_TOKENS) or re.search(r"[X×]10?", normalized):
                self.log_info(f"安全拦截非免费招募项：{text}")
                continue
            self._last_step_label = "触发每日免费单抽"
            self.notify_pressed()
            self.click_box(hit)
            self._wait_step(0.9)
            self.log_info("已触发每日免费单抽，跳过演出动画")
            self._finish_recruit_animation()
            self.notify_progress()
            return True
        return False

    def _is_current_banner_social(self) -> bool:
        if self._use_frame_cache() and self._peek_latest_frame() is not None:
            hits = self.ocr_in_roi(_RECRUIT_BANNER_TEXT_ROI, name="recruit_banner_title")
            for box in (NikkeROI.FULL_CENTER, RECRUIT_SOCIAL_TITLE_ROI, NikkeROI.RECRUIT_PULL_AREA):
                box_hits = self._ocr_hits_in_box(hits, self.roi(box))
                text = " ".join(str(getattr(hit, "name", hit) or "") for hit in box_hits)
                if is_social_recruit_banner(text):
                    return True
            return False

        center_hits = self.ocr_in_roi(NikkeROI.FULL_CENTER, name="recruit_banner_title")
        center_text = " ".join(getattr(h, "name", str(h)) for h in center_hits)
        if is_social_recruit_banner(center_text):
            return True

        sub_hits = self.ocr_in_roi(RECRUIT_SOCIAL_TITLE_ROI, name="recruit_social_title")
        sub_text = " ".join(getattr(h, "name", str(h)) for h in sub_hits)
        if is_social_recruit_banner(sub_text):
            return True

        pull_hits = self.ocr_in_roi(NikkeROI.RECRUIT_PULL_AREA, name="recruit_pull_area")
        pull_text = " ".join(getattr(h, "name", str(h)) for h in pull_hits)
        return is_social_recruit_banner(pull_text)

    def _click_recruit_entry(self) -> bool:
        """定位底部“队员招募”入口；支持“每天免费一次”蓝条及实机固定坐标兜底。"""
        if self.click_feature_or_ocr(
            "lobby_recruit_icon",
            ["队员招募", "招募"],
            NikkeROI.LOBBY_BOTTOM_NAV,
            wait_after=0.3,
        ):
            return True
        if self.click_ocr(
            ["每天免费一次", "每天免费", "免费一次"],
            _RECRUIT_ENTRY_NAV_ROI,
            wait_after=0.3,
            name="lobby_recruit_free_badge",
        ):
            return True
        frame = self._peek_latest_frame()
        try:
            import numpy as _np

            is_real = (
                isinstance(frame, _np.ndarray)
                and frame.ndim >= 3
                and int(frame.shape[0]) >= 200
                and int(frame.shape[1]) >= 300
            )
        except Exception:
            is_real = False
        if is_real and self.in_lobby(frame):
            self.notify_pressed()
            self.click_relative(_RECRUIT_ENTRY_FIXED_POS[0], _RECRUIT_ENTRY_FIXED_POS[1])
            self._wait_step(0.3)
            return True
        return False

    def run(self) -> bool:
        self.log_info("开始执行：社交点招募")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过社交点招募", overwrite_why=False)
            return False

        self._set_step("进入队员招募")
        entered = self.enter_page(
            "recruit",
            self._click_recruit_entry,
            target_check=lambda _fr: (
                self.has_ocr(RECRUIT_POINTS_SHOP_ROI, ["积分商店"], name="recruit_points_shop_check")
                or self.has_ocr(
                    NikkeROI.RECRUIT_PULL_AREA,
                    _RECRUIT_PULL_LABELS,
                    name="recruit_page_check",
                )
            ),
            before_check=lambda fr: self.in_lobby(fr),
            fixed=lambda: self.click_relative(
                _RECRUIT_ENTRY_FIXED_POS[0], _RECRUIT_ENTRY_FIXED_POS[1]
            ),
            label="进入队员招募",
            harmless=True,
            handle_popups=True,
        )
        if not entered:
            self.log_info("未定位到队员招募入口")
            self._preserve_failure_context("未定位到队员招募入口或未能进入招募界面")
            self.back_to_lobby()
            return False

        try_free = bool(self.config.get("领取每日免费单抽", True))
        continue_social = bool(self.config.get("每日免费单抽后仍抽社交点", False))
        max_pages = max(0, int(self.config.get("切换卡池最大翻页次数", 6)))
        claimed_free = False
        found_social = False

        for page_idx in range(max_pages + 1):
            self.watch_frame(self.capture_frame())
            if try_free and not claimed_free:
                self._set_step("检查每日免费单抽")
            if try_free and not claimed_free and self._try_daily_free_recruit():
                claimed_free = True
                if not continue_social:
                    self._set_step("返回大厅")
                    return self.back_to_lobby()
            self._set_step(f"寻找社交点卡池 ({page_idx + 1}/{max_pages + 1})")
            if self._is_current_banner_social():
                found_social = True
                break
            if page_idx == max_pages:
                break
            switched = self.confirm_click_feature_or_ocr(
                "切换下一招募卡池",
                "recruit_next_banner_btn",
                [">", "下一"],
                RECRUIT_NEXT_BTN_ROI,
                harmless=True,
                wait_after=0.5,
            )
            if not switched:
                self.confirm_click_feature_or_ocr(
                    "切换下一招募卡池",
                    "recruit_next_banner_btn",
                    [">", "下一"],
                    NikkeROI.RECRUIT_BANNER_SWITCH,
                    harmless=True,
                    wait_after=0.5,
                )

        if not found_social:
            self.log_info("未确认处于社交点数招募卡池，为防止误花珠宝已安全退出")
            self._preserve_failure_context("未确认处于社交点数招募卡池，已安全退出")
            self.back_to_lobby()
            return False

        self._set_step("执行社交点招募")
        single_only = bool(self.config.get("仅执行单抽 (10 社交点)", True))
        # 抽卡按钮严禁补按，防止二次消耗社交点或意外落点到珠宝池
        if single_only:
            triggered = self.confirm_click_feature_or_ocr(
                "触发社交点招募",
                "teamrecruit_start",
                _RECRUIT_SINGLE_LABELS,
                RECRUIT_SINGLE_BTN_ROI,
                harmless=False,
                wait_after=0.9,
            ) or self.confirm_click_ocr(
                "触发社交点招募",
                _RECRUIT_SINGLE_LABELS,
                NikkeROI.RECRUIT_PULL_AREA,
                harmless=False,
                wait_after=0.9,
                name="social_pull",
            )
        else:
            triggered = self.confirm_click_ocr(
                "触发社交点招募",
                ["招募10次", "招募10名", "招募1次"],
                NikkeROI.RECRUIT_PULL_AREA,
                harmless=False,
                wait_after=0.9,
                name="social_pull",
            )

        if triggered:
            self.log_info("已触发社交点招募，跳过演出动画")
            self._set_step("跳过招募演出动画")
            self._finish_recruit_animation()

        self._set_step("返回大厅")
        return self.back_to_lobby()
