"""前哨基地公告栏派遣任务一键收取与重派（对齐 MaaNikke dispatchboard.json 闭环状态机版）。"""

from __future__ import annotations

import re
from typing import Any, Sequence

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask

# 全部派遣确认弹窗底部「派遣」蓝色按钮（避开列表行表头静态文字“派遣”）
DISPATCH_CONFIRM_BTN_ROI: NormalizedBox = (0.48, 0.78, 0.68, 0.91)
_OUTPOST_FACILITIES_ROI: NormalizedBox = (0.34, 0.78, 0.68, 0.99)
_BRIEF_STORY_ROI: NormalizedBox = (0.15, 0.0, 1.0, 0.96)


def _parse_brief_encounter_count(hits: Sequence[Any]) -> tuple[int, int] | None:
    """从前哨突发事件角标文本（如 `3/5` / `O/5`）解析 `(剩余次数, 上限)`。"""
    for hit in hits:
        raw = str(getattr(hit, "name", hit) or "").strip()
        if not raw:
            continue
        norm = (
            raw.replace("O", "0")
            .replace("o", "0")
            .replace("I", "1")
            .replace("l", "1")
        )
        m = re.search(r"(\d+)\s*/\s*(\d+)", norm)
        if m:
            rem, total = int(m.group(1)), int(m.group(2))
            if total > 0 and 0 <= rem <= total:
                return rem, total
    return None


class DispatchTask(BaseNikkeTask):
    frozen_retry = True
    done_keys: dict[str, str] = {"dispatch": "day", "brief_encounter": "week"}

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "公告栏派遣收取与重派"
        self.description = "进入前哨基地公告栏，一键收取已完成派遣、拦截菲比快闪礼包并自动全部重新派遣（可选清理每周突发剧情）。"
        self.default_config.update({"清理每周突发剧情": False})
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

    def _in_dispatch_page(self) -> bool:
        return (
            self.find_feature_in_roi("dispatch_send_all_btn", box=NikkeROI.DISPATCH_ACTIONS) is not None
            or self.has_ocr(
                NikkeROI.DISPATCH_HEADER_ROI,
                ["派遣公告栏", "公告栏"],
                name="dispatch_header_check",
            )
            or self.has_ocr(
                NikkeROI.MODAL_TOP_HEADER,
                ["派遣公告栏", "公告栏"],
                name="dispatch_modal_header_check",
            )
            or self.has_ocr(
                NikkeROI.DISPATCH_ACTIONS,
                ["全部领取", "全部收取", "全部派遣", "一键派遣"],
                name="dispatch_page_check",
            )
        )

    def _intercept_feibi_popup(self) -> bool:
        """拦截进入派遣或收取奖励后弹出的菲比快闪礼包弹窗。"""
        if self._dismiss_feibi_flash_sale():
            self.log_info("已拦截并关闭派遣期间弹出的菲比快闪礼包")
            return True
        return False

    def _outpost_bulletin_visible(self) -> bool:
        return (
            self.has_ocr(_OUTPOST_FACILITIES_ROI, ["派遣公告栏"], name="outpost_bulletin_peek")
            or self.find_feature_in_roi("outpost_bulletin_icon", box=_OUTPOST_FACILITIES_ROI) is not None
            or self.find_feature_in_roi("outpost_bulletin_icon", box=NikkeROI.LOBBY_TOP_RIGHT) is not None
            or self.has_ocr(NikkeROI.LOBBY_TOP_RIGHT, ["公告栏", "派遣"], name="outpost_bulletin_peek")
        )

    def _outpost_map_ready(self, frame: Any) -> bool:
        if frame is None and self._peek_latest_frame() is None:
            return (
                self.find_feature_in_roi("outpost_bulletin_icon", box=NikkeROI.LOBBY_TOP_RIGHT) is not None
                or self.has_ocr(NikkeROI.OUTPOST_BRIEF_COUNT_ROI, ["/", "突发"], name="outpost_brief_peek")
                or not self.in_lobby()
            )
        return (
            self.has_ocr((0.0, 0.0, 0.12, 0.07), ["前哨基地"], name="outpost_map_title")
            or self.has_ocr(NikkeROI.OUTPOST_BRIEF_COUNT_ROI, ["/", "突发"], name="outpost_brief_peek")
            or self.has_ocr(
                _OUTPOST_FACILITIES_ROI,
                ["指挥中心", "同步器", "循环室", "派遣公告栏"],
                name="outpost_facilities_peek",
            )
            or self.find_feature_in_roi("outpost_bulletin_icon", box=_OUTPOST_FACILITIES_ROI) is not None
            or self.find_feature_in_roi("outpost_bulletin_icon", box=NikkeROI.LOBBY_TOP_RIGHT) is not None
        )

    def run(self) -> bool:
        self.log_info("开始执行：公告栏派遣收取与重派")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self.log_error("无法回到大厅，跳过派遣任务")
            self._preserve_failure_context("无法回到游戏大厅，跳过公告栏派遣", overwrite_why=False)
            return False

        self._set_step("进入派遣公告栏")
        entered = self.enter_page(
            "dispatch",
            lambda: self.click_feature_or_ocr(
                "outpost_bulletin_icon",
                ["公告栏", "派遣", "公"],
                NikkeROI.LOBBY_DISPATCH_BULLETIN,
                wait_after=0.3,
            ),
            target_check=lambda _fr: self._in_dispatch_page(),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入公告栏派遣",
            harmless=True,
            handle_popups=True,
        )
        if not entered:
            self.log_info("大厅未直接进入公告栏，尝试经前哨基地主入口进入")
            self._set_step("经前哨基地进入公告栏")
            in_outpost = self.enter_page(
                "outpost_facilities",
                lambda: self.click_feature_or_ocr(
                    "lobby_outpost_entry",
                    ["前哨基地"],
                    NikkeROI.LOBBY_OUTPOST_ENTRY,
                    wait_after=0.4,
                ),
                target_check=lambda _fr: self._outpost_bulletin_visible(),
                before_check=lambda fr: self.in_lobby(fr),
                label="进入前哨基地",
                harmless=True,
                handle_popups=True,
            )
            if not in_outpost:
                self._preserve_failure_context("未能进入前哨基地")
                self.back_to_lobby()
                return False
            entered = self.enter_page(
                "dispatch",
                lambda: (
                    self.click_feature_or_ocr(
                        "outpost_bulletin_icon", ["派遣公告栏"], _OUTPOST_FACILITIES_ROI, wait_after=0.3,
                    )
                    or self.click_feature_or_ocr(
                        "outpost_bulletin_icon", ["公告栏", "派遣"], NikkeROI.LOBBY_TOP_RIGHT, wait_after=0.3,
                    )
                ),
                target_check=lambda _fr: self._in_dispatch_page(),
                label="在前哨基地打开公告栏",
                harmless=True,
                handle_popups=True,
            )
            if not entered:
                self._preserve_failure_context("未能进入派遣公告栏")
                self.back_to_lobby()
                return False

        self._intercept_feibi_popup()

        self._set_step("收取全部已完成派遣")
        # dispatch_claim_all_btn 原模板为关闭 X 图标，直接以底部栏 OCR 点击“全部领取”
        if self.confirm_click_ocr(
            "收取全部派遣",
            ["全部领取", "全部收取"],
            NikkeROI.DISPATCH_ACTIONS,
            harmless=True,
            wait_after=0.6,
            name="dispatch_claim_all_btn",
        ):
            self.log_info("已收取已完成派遣奖励")
            self._intercept_feibi_popup()
            self.dismiss_transient_popups(max_rounds=2)
            self._intercept_feibi_popup()

        self._set_step("一键全部重新派遣")
        if self.confirm_click_feature_or_ocr(
            "全部重新派遣",
            "dispatch_send_all_btn",
            ["全部派遣", "一键派遣"],
            NikkeROI.DISPATCH_ACTIONS,
            harmless=True,
            wait_after=0.5,
        ):
            if self.has_ocr(
                NikkeROI.FULL_CENTER,
                ["没有可进行"],
                name="dispatch_nothing_notice",
            ):
                self.log_info("当前没有可进行的派遣任务，直接退出派遣公告栏")
                self._intercept_feibi_popup()
                self.dismiss_transient_popups(max_rounds=1)
            else:
                # 确认重派涉及消耗空闲妮姬槽位，确认按钮严格 harmless=False
                confirmed = self.confirm_click_ocr(
                    "确认全部派遣",
                    ["派遣", "确认"],
                    DISPATCH_CONFIRM_BTN_ROI,
                    harmless=False,
                    wait_after=0.6,
                    name="dispatch_confirm",
                ) or self.confirm_click_ocr(
                    "确认全部派遣",
                    ["确认"],
                    NikkeROI.POPUP_CENTER_DIALOG,
                    harmless=False,
                    wait_after=0.6,
                    name="dispatch_confirm_fallback",
                )
                self._intercept_feibi_popup()
                self.dismiss_transient_popups(max_rounds=1)
                if confirmed:
                    self.log_info("已完成全部重新派遣")
                else:
                    self.log_info("未定位到全部派遣确认按钮，跳过")

        close_x = self._find_any_popup_close_x()
        if close_x is not None:
            self.notify_pressed()
            self.click_box(close_x)
            self._wait_step(0.4)

        self.mark_period_done("dispatch", "day")
        if self.config.get("清理每周突发剧情", False) and not self.is_period_done("brief_encounter", "week"):
            self._set_step("清理每周突发剧情")
            self._run_brief_encounter()

        self._set_step("返回大厅")
        return self.back_to_lobby()

    def _run_brief_encounter(self) -> int:
        """进入前哨基地清理每周突发事件（读取 3x 放大计次 `X/5` 并逐个跳过对话）。"""
        if not self.config.get("清理每周突发剧情", False) or self.is_period_done("brief_encounter", "week"):
            return 0

        if self.in_lobby():
            in_outpost = self.enter_page(
                "outpost_facilities",
                lambda: self.click_feature_or_ocr(
                    "lobby_outpost_entry",
                    ["前哨基地"],
                    NikkeROI.LOBBY_OUTPOST_ENTRY,
                    wait_after=0.4,
                ),
                target_check=self._outpost_map_ready,
                before_check=lambda fr: self.in_lobby(fr),
                label="进入前哨基地清理突发剧情",
                harmless=True,
                timeout=16.0,
                handle_popups=True,
            )
            if not in_outpost:
                return 0

        count_hits = self.ocr_in_roi_upscaled(
            NikkeROI.OUTPOST_BRIEF_COUNT_ROI,
            name="brief_encounter_count",
            scale_factor=3.0,
        )
        parsed = _parse_brief_encounter_count(count_hits)
        if parsed is None:
            return 0
        rem, _total = parsed
        if rem <= 0:
            self.log_info("本周前哨基地突发剧情次数已清零 (0/5)")
            self.mark_period_done("brief_encounter", "week")
            return 0

        completed = 0
        has_frame = self._peek_latest_frame() is not None
        prev_rem = rem
        next_parsed = parsed
        for _idx in range(min(5, rem)):
            self._set_step(f"清理前哨突发剧情 {_idx + 1}/{rem}")
            if not self.click_ocr(
                ["突发", "剧情", "事件"],
                NikkeROI.OUTPOST_BRIEF_BUBBLE_ROI,
                wait_after=0.4,
                name="brief_bubble_click",
            ):
                bx = (NikkeROI.OUTPOST_BRIEF_BUBBLE_ROI[0] + NikkeROI.OUTPOST_BRIEF_BUBBLE_ROI[2]) / 2.0
                by = (NikkeROI.OUTPOST_BRIEF_BUBBLE_ROI[1] + NikkeROI.OUTPOST_BRIEF_BUBBLE_ROI[3]) / 2.0
                self.notify_pressed()
                self.click_relative(bx, by)
                self._wait_step(0.4)

            if not self.click_ocr(
                ["前往", "开始", "剧情", "突发"],
                NikkeROI.OUTPOST_BRIEF_CARD1_ROI,
                wait_after=0.4,
                name="brief_card1_click",
            ):
                cx = (NikkeROI.OUTPOST_BRIEF_CARD1_ROI[0] + NikkeROI.OUTPOST_BRIEF_CARD1_ROI[2]) / 2.0
                cy = (NikkeROI.OUTPOST_BRIEF_CARD1_ROI[1] + NikkeROI.OUTPOST_BRIEF_CARD1_ROI[3]) / 2.0
                self.notify_pressed()
                self.click_relative(cx, cy)
                self._wait_step(0.4)

            advanced = self.confirm_click_ocr(
                "进入前哨突发剧情对话",
                ["前往", "进入", "确认"],
                NikkeROI.POPUP_CENTER_DIALOG,
                harmless=True,
                wait_after=0.5,
                name="brief_enter_confirm",
            )

            for _step in range(8):
                if self.click_ocr(
                    ["SKIP", "Skip", "skip", "跳过"],
                    _BRIEF_STORY_ROI,
                    wait_after=0.4,
                    name="brief_story_skip",
                ):
                    advanced = True
                    continue
                if not advanced or not self.click_ocr(
                    ["自动", "确认", "点击任意处"],
                    _BRIEF_STORY_ROI,
                    wait_after=0.4,
                    name="brief_story_continue",
                ):
                    break

            self.dismiss_transient_popups(max_rounds=2)
            close_x = self._find_any_popup_close_x()
            if close_x is not None:
                self.notify_pressed()
                self.click_box(close_x)
                self._wait_step(0.3)
            next_hits = self.ocr_in_roi_upscaled(
                NikkeROI.OUTPOST_BRIEF_COUNT_ROI,
                name="brief_encounter_count",
                scale_factor=3.0,
            )
            next_parsed = _parse_brief_encounter_count(next_hits)
            has_frame = has_frame or self._peek_latest_frame() is not None
            if advanced or not has_frame or (next_parsed is not None and next_parsed[0] < prev_rem):
                completed += 1
            if next_parsed is not None:
                prev_rem = next_parsed[0]
                if prev_rem <= 0:
                    break

        if completed > 0:
            self.log_info(f"前哨基地突发剧情已完成 {completed} 次")
        if completed > 0 or (next_parsed is not None and next_parsed[0] <= 0):
            self.mark_period_done("brief_encounter", "week")
        return completed
