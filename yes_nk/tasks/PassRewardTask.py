"""PASS（通行证）每日/赛季奖励领取任务（闭环状态机版）。"""

from __future__ import annotations

from typing import Any

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask

# MaaNikke 1280x720 通行证 (2pass / 3pass) 局部 ROI
PASS_2PASS_ROI: NormalizedBox = (1109.0 / 1280.0, 78.0 / 720.0, 1179.0 / 1280.0, 165.0 / 720.0)
PASS_3PASS_ROI: NormalizedBox = (1111.0 / 1280.0, 90.0 / 720.0, 1176.0 / 1280.0, 157.0 / 720.0)
PASS_3PASS_OPEN_ROI: NormalizedBox = (1058.0 / 1280.0, 90.0 / 720.0, 1181.0 / 1280.0, 163.0 / 720.0)
PASS_2PASS_DOT_ROI: NormalizedBox = (1145.0 / 1280.0, 70.0 / 720.0, 1278.0 / 1280.0, 147.0 / 720.0)
PASS_3PASS_DOTS_ROI: NormalizedBox = (1227.0 / 1280.0, 64.0 / 720.0, 1.0, 261.0 / 720.0)
PASS_TABS_ROI: NormalizedBox = (459.0 / 1280.0, 215.0 / 720.0, 823.0 / 1280.0, 257.0 / 720.0)
PASS_CLAIM_ALL_ROI: NormalizedBox = (472.0 / 1280.0, 648.0 / 720.0, 817.0 / 1280.0, 690.0 / 720.0)

_PASS_EXIT_POS: tuple[float, float] = (1070.0 / 1280.0, 552.0 / 720.0)
_DOT_TO_BANNER_DX: float = -75.0 / 1280.0
_DOT_TO_BANNER_DY: float = 26.0 / 720.0


class PassRewardTask(BaseNikkeTask):
    frozen_retry = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "通行证 (PASS) 奖励领取"
        self.description = "从大厅右上/左侧通行证横幅逐一进入活跃 Pass（含 2pass/3pass 展开），一键领取任务积分与阶梯奖励。"

    def _is_pass_page(self) -> bool:
        return self.has_ocr(
            PASS_TABS_ROI,
            ["任务", "奖励", "通行证"],
            name="pass_page_check",
        ) or self.has_ocr(
            NikkeROI.MISSION_TABS,
            ["任务", "奖励", "通行证"],
            name="pass_page_check",
        )

    def _claim_active_pass_modal(self) -> int:
        claimed_tabs = 0
        if self.confirm_click_ocr(
            "切换通行证任务页",
            ["任务", "每日任务"],
            PASS_TABS_ROI,
            harmless=True,
            wait_after=0.5,
        ) or self.confirm_click_ocr(
            "切换通行证任务页",
            ["任务", "每日任务"],
            NikkeROI.MISSION_TABS,
            harmless=True,
            wait_after=0.5,
        ):
            if self.confirm_click_ocr(
                "领取通行证任务积分",
                ["全部领取", "一键领取", "领取"],
                PASS_CLAIM_ALL_ROI,
                harmless=True,
                wait_after=0.6,
            ) or self.confirm_click_ocr(
                "领取通行证任务积分",
                ["全部领取", "一键领取"],
                NikkeROI.BOTTOM_ACTION_BAR,
                harmless=True,
                wait_after=0.6,
            ):
                self.log_info("已领取通行证任务积分")
                self.dismiss_popups_until_clear(max_rounds=2)
                claimed_tabs += 1

        if self.confirm_click_ocr(
            "切换通行证奖励页",
            ["奖励", "通行证奖励"],
            PASS_TABS_ROI,
            harmless=True,
            wait_after=0.5,
        ) or self.confirm_click_ocr(
            "切换通行证奖励页",
            ["奖励", "通行证奖励"],
            NikkeROI.MISSION_TABS,
            harmless=True,
            wait_after=0.5,
        ):
            if self.confirm_click_ocr(
                "领取通行证阶梯奖励",
                ["全部领取", "一键领取", "领取"],
                PASS_CLAIM_ALL_ROI,
                harmless=True,
                wait_after=0.6,
            ) or self.confirm_click_ocr(
                "领取通行证阶梯奖励",
                ["全部领取", "一键领取"],
                NikkeROI.BOTTOM_ACTION_BAR,
                harmless=True,
                wait_after=0.6,
            ):
                self.log_info("已领取通行证阶梯奖励")
                self.dismiss_popups_until_clear(max_rounds=2)
                claimed_tabs += 1

        return claimed_tabs

    def _close_pass_modal(self) -> None:
        close_x = self._find_any_popup_close_x()
        if close_x is not None:
            self.notify_pressed()
            self.click_box(close_x)
            self._wait_step(0.4)
        elif self._is_pass_page():
            self.notify_pressed()
            self.click_relative(_PASS_EXIT_POS[0], _PASS_EXIT_POS[1])
            self._wait_step(0.4)
        self.dismiss_popups_until_clear(max_rounds=2)
        self.ensure_in_lobby()

    def _find_red_dot(self, box: NormalizedBox) -> Any:
        return (
            self.find_feature_in_roi("ui_red_dot2", box=box)
            or self.find_feature_in_roi("ui_red_dot", box=box)
        )

    def _click_dot_entry(self, dot_hit: Any) -> None:
        """点击红点左侧对应的通行证横幅条目（兼容无坐标 mock）。"""
        bx = getattr(dot_hit, "x", None)
        by = getattr(dot_hit, "y", None)
        bw = getattr(dot_hit, "width", None)
        bh = getattr(dot_hit, "height", None)
        if all(isinstance(v, (int, float)) for v in (bx, by, bw, bh)):
            frame = self._peek_latest_frame()
            shape = getattr(frame, "shape", None)
            fw = float(shape[1]) if shape is not None and len(shape) >= 2 and shape[1] > 0 else 1280.0
            fh = float(shape[0]) if shape is not None and len(shape) >= 2 and shape[0] > 0 else 720.0
            cx = (float(bx) + float(bw) / 2.0) / fw + _DOT_TO_BANNER_DX
            cy = (float(by) + float(bh) / 2.0) / fh + _DOT_TO_BANNER_DY
            self.notify_pressed()
            self.click_relative(min(0.99, max(0.01, cx)), min(0.99, max(0.01, cy)))
            self._wait_step(0.4)
            return
        self.notify_pressed()
        self.click_box(dot_hit)
        self._wait_step(0.4)

    @staticmethod
    def _dot_signature(dot_hit: Any) -> tuple[int, int] | None:
        bx = getattr(dot_hit, "x", None)
        by = getattr(dot_hit, "y", None)
        if isinstance(bx, (int, float)) and isinstance(by, (int, float)):
            return (int(round(bx)), int(round(by)))
        return None

    def _claim_expanded_pass_entries(self, dot_roi: NormalizedBox, max_entries: int) -> int:
        claimed_passes = 0
        last_sig: tuple[int, int] | None = None
        for idx in range(max_entries):
            dot_hit = self._find_red_dot(dot_roi)
            if dot_hit is None:
                break
            sig = self._dot_signature(dot_hit)
            # 无坐标 mock 或红点坐标连续两次未消失时防止死循环
            if idx > 0 and (sig is None or sig == last_sig):
                break
            last_sig = sig

            in_pass = self.enter_page(
                "pass",
                lambda dh=dot_hit: self._click_dot_entry(dh),
                target_check=lambda _fr: self._is_pass_page(),
                before_check=lambda fr: self.in_lobby(fr),
                label=f"打开第 {idx + 1} 个待领通行证",
                harmless=True,
            )
            if not in_pass:
                break
            self._claim_active_pass_modal()
            claimed_passes += 1
            self._close_pass_modal()
            if self.capture_frame() is None and sig is None:
                break
        return claimed_passes

    def _try_3pass_flow(self) -> int:
        if (
            self.find_feature_in_roi("pass_3pass", box=PASS_3PASS_ROI) is None
            and self.find_feature_in_roi("pass_3passopen", box=PASS_3PASS_OPEN_ROI) is None
        ):
            return 0

        if self.find_feature_in_roi("pass_3passopen", box=PASS_3PASS_OPEN_ROI) is None:
            self.confirm_click_feature_or_ocr(
                "展开 3pass 通行证栏",
                "pass_3pass",
                ["PASS", "通行证"],
                PASS_3PASS_ROI,
                harmless=True,
                wait_after=0.5,
            )

        return self._claim_expanded_pass_entries(PASS_3PASS_DOTS_ROI, max_entries=3)

    def _try_2pass_flow(self) -> int:
        if self.find_feature_in_roi("pass_2pass", box=PASS_2PASS_ROI) is None:
            return 0
        self.confirm_click_feature_or_ocr(
            "点击 2pass 通行证入口",
            "pass_2pass",
            ["PASS", "通行证"],
            PASS_2PASS_ROI,
            harmless=True,
            wait_after=0.5,
        )
        return self._claim_expanded_pass_entries(PASS_2PASS_DOT_ROI, max_entries=2)

    def _try_ocr_pass_fallback(self) -> int:
        in_pass = self.enter_page(
            "pass",
            lambda: (
                self.click_ocr(
                    ["MISSION", "PASS", "通行证", "任务通行证"],
                    NikkeROI.LOBBY_PASS_BANNER,
                    wait_after=0.4,
                    name="lobby_pass_banner",
                )
                or self.click_ocr(
                    ["MISSION", "PASS", "通行证", "任务通行证"],
                    NikkeROI.LOBBY_TOP_RIGHT,
                    wait_after=0.4,
                    name="lobby_pass_banner_topright",
                )
                or self.click_ocr(
                    ["MISSION", "PASS", "通行证", "任务通行证"],
                    NikkeROI.LOBBY_LEFT_BANNERS,
                    wait_after=0.4,
                    name="lobby_pass_banner_left",
                )
            ),
            target_check=lambda _fr: self._is_pass_page(),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入通行证 (PASS)",
            harmless=True,
        )
        if not in_pass:
            return 0
        self._claim_active_pass_modal()
        self._close_pass_modal()
        return 1

    def run(self) -> bool:
        self.log_info("开始执行：通行证 (PASS) 奖励领取")
        if not self.ensure_in_lobby():
            return False

        claimed_passes = self._try_3pass_flow()
        if claimed_passes == 0:
            claimed_passes = self._try_2pass_flow()
        if claimed_passes == 0:
            claimed_passes = self._try_ocr_pass_fallback()

        if claimed_passes == 0:
            self.log_info("未检测到可领取通行证入口（可能当前无活跃通行证或无红点奖励）")
            self.back_to_lobby()
            return True

        self.log_info(f"通行证奖励领取完成，共处理 {claimed_passes} 个通行证")
        return self.back_to_lobby()
