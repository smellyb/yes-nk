"""社交点招募日常任务（闭环状态机 + 珠宝卡池绝对防误抽护栏）。"""

from __future__ import annotations

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask

# MaaNikke 1280x720 招募页面局部 ROI
RECRUIT_POINTS_SHOP_ROI: NormalizedBox = (573.0 / 1280.0, 69.0 / 720.0, 677.0 / 1280.0, 105.0 / 720.0)
RECRUIT_DAILY_FREE_ROI: NormalizedBox = (421.0 / 1280.0, 552.0 / 720.0, 870.0 / 1280.0, 636.0 / 720.0)
RECRUIT_SOCIAL_TITLE_ROI: NormalizedBox = (557.0 / 1280.0, 513.0 / 720.0, 724.0 / 1280.0, 568.0 / 720.0)
RECRUIT_SINGLE_BTN_ROI: NormalizedBox = (456.0 / 1280.0, 555.0 / 720.0, 646.0 / 1280.0, 625.0 / 720.0)
RECRUIT_NEXT_BTN_ROI: NormalizedBox = (1143.0 / 1280.0, 268.0 / 720.0, 1279.0 / 1280.0, 463.0 / 720.0)
RECRUIT_SKIP_ROI: NormalizedBox = (1200.0 / 1280.0, 8.0 / 720.0, 1277.0 / 1280.0, 36.0 / 720.0)
RECRUIT_OVER_ROI: NormalizedBox = (647.0 / 1280.0, 624.0 / 720.0, 802.0 / 1280.0, 698.0 / 720.0)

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

    def _finish_recruit_animation(self) -> None:
        """跳过招募演出动画并确认结算/不足弹窗。"""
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

    def _try_daily_free_recruit(self) -> bool:
        """优先检查并领取“每日免费1次”单抽，严防误点付费按钮。"""
        hits = self.ocr_in_roi(
            RECRUIT_DAILY_FREE_ROI,
            match=["每日免费1次", "每日免费"],
            name="recruit_daily_free",
        )
        for hit in hits:
            text = getattr(hit, "name", str(hit))
            if any(tok in text for tok in _FORBIDDEN_FREE_RECRUIT_TOKENS):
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

    def run(self) -> bool:
        self.log_info("开始执行：社交点招募")
        if not self.ensure_in_lobby():
            return False

        entered = self.enter_page(
            "recruit",
            lambda: self.click_feature_or_ocr(
                "lobby_recruit_icon",
                ["队员招募", "招募"],
                NikkeROI.LOBBY_BOTTOM_NAV,
                wait_after=0.3,
            ),
            target_check=lambda _fr: (
                self.has_ocr(RECRUIT_POINTS_SHOP_ROI, ["积分商店"], name="recruit_points_shop_check")
                or self.has_ocr(
                    NikkeROI.RECRUIT_PULL_AREA,
                    ["招募1次", "招募10次", "单次招募"],
                    name="recruit_page_check",
                )
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入队员招募",
            harmless=True,
        )
        if not entered:
            self.log_info("未定位到队员招募入口")
            self.back_to_lobby()
            return False

        if self.config.get("领取每日免费单抽", True):
            claimed_free = self._try_daily_free_recruit()
            if claimed_free and not self.config.get("每日免费单抽后仍抽社交点", False):
                return self.back_to_lobby()

        max_pages = int(self.config.get("切换卡池最大翻页次数", 6))
        found_social = False

        for _ in range(max_pages):
            self.watch_frame(self.capture_frame())
            if self._is_current_banner_social():
                found_social = True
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
            self.back_to_lobby()
            return False

        single_only = bool(self.config.get("仅执行单抽 (10 社交点)", True))
        # 抽卡按钮严禁补按，防止二次消耗社交点或意外落点到珠宝池
        if single_only:
            triggered = self.confirm_click_feature_or_ocr(
                "触发社交点招募",
                "teamrecruit_start",
                ["招募1次", "单次招募"],
                RECRUIT_SINGLE_BTN_ROI,
                harmless=False,
                wait_after=0.9,
            ) or self.confirm_click_ocr(
                "触发社交点招募",
                ["招募1次", "单次招募"],
                NikkeROI.RECRUIT_PULL_AREA,
                harmless=False,
                wait_after=0.9,
                name="social_pull",
            )
        else:
            triggered = self.confirm_click_ocr(
                "触发社交点招募",
                ["招募10次", "招募1次"],
                NikkeROI.RECRUIT_PULL_AREA,
                harmless=False,
                wait_after=0.9,
                name="social_pull",
            )

        if triggered:
            self.log_info("已触发社交点招募，跳过演出动画")
            self._finish_recruit_animation()

        return self.back_to_lobby()
