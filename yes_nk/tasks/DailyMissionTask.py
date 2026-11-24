"""日常收尾：每日任务、每周任务与反叛之路奖励一键领取（闭环状态机版）。"""

from __future__ import annotations

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask

# MaaNikke 1280x720 任务与反叛之路局部 ROI
MISSION_HEADER_ROI: NormalizedBox = (550.0 / 1280.0, 44.0 / 720.0, 712.0 / 1280.0, 109.0 / 720.0)
REBELROAD_BANNER_ROI: NormalizedBox = (0.0, 115.0 / 720.0, 214.0 / 1280.0, 390.0 / 720.0)
REBELROAD_TOP_TABS_ROI: NormalizedBox = (456.0 / 1280.0, 237.0 / 720.0, 827.0 / 1280.0, 285.0 / 720.0)
REBELROAD_SUB_TABS_ROI: NormalizedBox = (457.0 / 1280.0, 269.0 / 720.0, 825.0 / 1280.0, 333.0 / 720.0)
REBELROAD_CLAIM_ALL_ROI: NormalizedBox = (458.0 / 1280.0, 630.0 / 720.0, 824.0 / 1280.0, 686.0 / 720.0)


class DailyMissionTask(BaseNikkeTask):
    frozen_retry = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "每日任务与活跃奖励领取"
        self.description = "在基础日常收尾阶段进入任务面板，一键领取每日/每周活跃度与反叛之路奖励。"
        self.default_config.update(
            {
                "同时领取每周任务奖励": True,
                "顺带领取反叛之路奖励": True,
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def _claim_reward_popup_and_clear(self) -> None:
        self.click_ocr(
            ["点击领取奖励", "点击领取"],
            NikkeROI.FULL_CENTER,
            wait_after=0.4,
            name="mission_claim_popup",
        )
        self.dismiss_popups_until_clear(max_rounds=2)

    def _open_rebelroad_from_lobby(self) -> bool:
        """在大厅左侧活动横幅中查找并进入反叛之路（必要时点开“更多”）。"""
        def _find_and_click_banner() -> bool:
            return self.click_feature_or_ocr(
                "rebelroad_banner",
                ["反叛之路"],
                REBELROAD_BANNER_ROI,
                wait_after=0.4,
            ) or self.click_feature_or_ocr(
                "rebelroad_banner",
                ["反叛之路"],
                NikkeROI.LOBBY_LEFT_BANNERS,
                wait_after=0.4,
            )

        def _click_banner_with_more() -> bool:
            if _find_and_click_banner():
                return True
            if self.click_ocr(["更多"], REBELROAD_BANNER_ROI, wait_after=0.4, name="lobby_more_events"):
                return _find_and_click_banner()
            return False

        return bool(
            self.enter_page(
                "rebelroad",
                _click_banner_with_more,
                target_check=lambda _fr: self.has_ocr(
                    REBELROAD_TOP_TABS_ROI,
                    ["任务", "奖励"],
                    name="rebelroad_tabs_check",
                ),
                before_check=lambda fr: self.in_lobby(fr),
                label="进入反叛之路",
                harmless=True,
            )
        )

    def _claim_rebelroad(self) -> None:
        if not self.ensure_in_lobby():
            return
        if not self._open_rebelroad_from_lobby():
            self.log_info("未检测到反叛之路活动横幅，跳过")
            return

        if self.confirm_click_ocr(
            "打开反叛之路任务页",
            ["任务"],
            REBELROAD_TOP_TABS_ROI,
            harmless=True,
            wait_after=0.4,
            name="rebelroad_mission_tab",
        ):
            for sub_tab in ("每日任务", "每周任务", "成就"):
                if self.confirm_click_ocr(
                    f"切换反叛之路[{sub_tab}]",
                    [sub_tab],
                    REBELROAD_SUB_TABS_ROI,
                    harmless=True,
                    wait_after=0.4,
                    name=f"rebelroad_{sub_tab}",
                ):
                    if self.confirm_click_ocr(
                        f"领取反叛之路[{sub_tab}]",
                        ["全部领取", "一键领取"],
                        REBELROAD_CLAIM_ALL_ROI,
                        harmless=True,
                        wait_after=0.5,
                        name="rebelroad_claim_all",
                    ):
                        self.log_info(f"已领取反叛之路[{sub_tab}]奖励")
                        self._claim_reward_popup_and_clear()

        if self.confirm_click_ocr(
            "打开反叛之路奖励页",
            ["奖励"],
            REBELROAD_TOP_TABS_ROI,
            harmless=True,
            wait_after=0.4,
            name="rebelroad_rewards_tab",
        ):
            if self.confirm_click_ocr(
                "领取反叛之路阶梯奖励",
                ["全部领取", "一键领取"],
                REBELROAD_CLAIM_ALL_ROI,
                harmless=True,
                wait_after=0.5,
                name="rebelroad_claim_rewards",
            ):
                self.log_info("已领取反叛之路阶梯奖励")
                self._claim_reward_popup_and_clear()

    def run(self) -> bool:
        self.log_info("开始执行：每日任务与活跃奖励领取")
        if not self.ensure_in_lobby():
            self.log_error("无法回到大厅，跳过任务奖励领取")
            return False

        in_mission = self.enter_page(
            "mission",
            lambda: self.click_feature_or_ocr(
                "lobby_mission_icon",
                ["任务"],
                NikkeROI.LOBBY_RIGHT_SHORTCUTS,
                wait_after=0.4,
            ),
            target_check=lambda _fr: (
                self.find_feature_in_roi("mission_claim_all_btn", box=NikkeROI.MISSION_CLAIM_ALL)
                is not None
                or self.has_ocr(MISSION_HEADER_ROI, ["任务"], name="mission_header_check")
                or self.has_ocr(
                    NikkeROI.MISSION_TABS,
                    ["每日任务", "每日", "每周任务", "每周"],
                    name="mission_tabs_check",
                )
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入任务面板",
            harmless=True,
        )
        if not in_mission:
            self.log_info("未定位到大厅任务图标")
            self.back_to_lobby()
            return False

        if self.confirm_click_feature_or_ocr(
            "领取每日任务奖励",
            "mission_claim_all_btn",
            ["全部领取", "一键领取"],
            NikkeROI.MISSION_CLAIM_ALL,
            harmless=True,
            wait_after=0.6,
        ):
            self.log_info("已领取每日任务奖励")
            self._claim_reward_popup_and_clear()

        if self.config.get("同时领取每周任务奖励", True):
            if self.confirm_click_ocr(
                "切换每周任务页签",
                ["每周任务", "每周"],
                NikkeROI.MISSION_TABS,
                harmless=True,
                wait_after=0.5,
            ):
                if self.confirm_click_feature_or_ocr(
                    "领取每周任务奖励",
                    "mission_claim_all_btn",
                    ["全部领取", "一键领取"],
                    NikkeROI.MISSION_CLAIM_ALL,
                    harmless=True,
                    wait_after=0.6,
                ):
                    self.log_info("已领取每周任务奖励")
                    self._claim_reward_popup_and_clear()

        close_x = self._find_any_popup_close_x()
        if close_x is not None:
            self.notify_pressed()
            self.click_box(close_x)
            self._wait_step(0.4)
        self.dismiss_popups_until_clear(max_rounds=2)
        if not self.back_to_lobby():
            return False

        if self.config.get("顺带领取反叛之路奖励", True):
            self._claim_rebelroad()

        return self.back_to_lobby()
