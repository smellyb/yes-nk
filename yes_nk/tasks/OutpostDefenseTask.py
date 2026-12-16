"""前哨基地防御收菜与每日免费/可选钻石一举歼灭任务（对齐 MaaNikke outpostdefense.json + 珠宝安全护栏）。"""

from __future__ import annotations

import re

from yes_nk.scene.NikkeScene import NikkeROI
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


_WIPE_DISCLAIMER_SNIPPETS: tuple[str, ...] = (
    "使用珠宝招募或购买道具时,优先扣除免费珠宝",
    "免费珠宝不足时,自动扣除付费珠宝",
    "免费珠宝不足时自动扣除付费珠宝",
    "优先扣除免费珠宝",
    "自动扣除付费珠宝",
)
_WIPE_STATIC_SUBTITLE = "每日首次免费,战斗经验值除外"
_WIPE_COST_BADGE_ROI = (0.4725, 0.749, 0.542, 0.782)
_WIPE_EXECUTE_LABELS = ("进行歼灭", "进行一举歼灭")
# 耗钻二次确认弹窗右下确认按钮安全区（避开左侧“取消”按钮）
_WIPE_DIAMOND_CONFIRM_FALLBACK_ROI = (0.48, 0.52, 0.76, 0.78)
_WIPE_DIAMOND_CONFIRM_DIALOG_HINTS = ("是否消耗珠宝", "今日不再显示", "进行一举歼灭")
_WIPE_DIAMOND_CONFIRM_STRONG_HINTS = ("是否消耗珠宝", "今日不再显示")
_WIPE_DIAMOND_CONFIRM_BUTTON_HINTS = ("确认", "确定")
_WIPE_DIAMOND_CANCEL_BUTTON_HINTS = ("取消", "关闭")
_WIPE_CLAIM_LABELS = ("点击领取奖励", "点击领取", "领取奖励")
_WIPE_DIAMOND_POLL_TIMEOUT = 2.5
_WIPE_DIAMOND_POLL_INTERVAL = 0.25


def _strip_wipe_disclaimer(text: str) -> str:
    cleaned = re.sub(r"\s+", "", text).replace("，", ",")
    for snippet in _WIPE_DISCLAIMER_SNIPPETS:
        cleaned = cleaned.replace(snippet, "")
    return cleaned


class OutpostDefenseTask(BaseNikkeTask):
    frozen_retry = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "前哨基地收菜与一举歼灭"
        self.description = (
            "收取前哨基地累积防御奖励（无奖励时快速跳过），并按配置执行每日免费一举歼灭及可选的钻石一举歼灭。"
        )
        self.default_config.update(
            {
                "执行每日免费一举歼灭": True,
                "使用钻石一举歼灭": False,
                "钻石一举歼灭次数": 0,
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

    def _has_diamond_insufficient_notice(self, name: str) -> bool:
        hits = self.ocr_in_roi(NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND, name=name)
        cleaned = _strip_wipe_disclaimer(" ".join(str(getattr(hit, "name", hit) or "") for hit in hits))
        if "珠宝不足" in cleaned:
            return True
        if hits:
            return False
        # 主 ROI 未读到任何文字（弹窗偏移）时，放宽到居中弹窗 ROI 再确认一次
        center_hits = self.ocr_in_roi(NikkeROI.POPUP_CENTER_DIALOG, name=f"{name}_center")
        center_cleaned = _strip_wipe_disclaimer(
            " ".join(str(getattr(hit, "name", hit) or "") for hit in center_hits)
        )
        return "珠宝不足" in center_cleaned

    def _has_diamond_confirm_button(self, box, *, name: str = "") -> bool:
        return self.has_ocr(
            box,
            list(_WIPE_DIAMOND_CONFIRM_BUTTON_HINTS),
            name=name or "outpost_diamond_confirm_button",
        )

    def _has_diamond_confirm_button_anywhere(self, name: str) -> bool:
        """确认按钮可能位于精确 ROI、主按钮 ROI 或右下安全区之一。"""
        for roi, suffix in (
            (NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND, "dialog"),
            (NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_OK, "ok"),
            (_WIPE_DIAMOND_CONFIRM_FALLBACK_ROI, "fallback"),
        ):
            if self._has_diamond_confirm_button(roi, name=f"{name}_{suffix}"):
                return True
        return False

    def _is_diamond_confirm_dialog_open(
        self,
        *,
        require_button: bool = False,
        name: str = "outpost_diamond_confirm_dialog",
    ) -> bool:
        """检测耗钻二次确认弹窗：先查精确 ROI，未命中时回退到居中弹窗 ROI。"""
        strong_hits = self.ocr_in_roi(
            NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND,
            match=list(_WIPE_DIAMOND_CONFIRM_STRONG_HINTS),
            name=name,
        )
        if strong_hits and (
            not require_button
            or self._has_diamond_confirm_button_anywhere(f"{name}_primary")
        ):
            return True
        # 仅凭“进行一举歼灭”软文案命中时，必须同时存在确认按钮，避免把主弹窗误判为二次确认框
        soft_hits = self.ocr_in_roi(
            NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND,
            match=["进行一举歼灭"],
            name=f"{name}_soft",
        )
        if soft_hits and self._has_diamond_confirm_button_anywhere(f"{name}_soft_primary"):
            return True
        if not self.has_ocr(
            NikkeROI.POPUP_CENTER_DIALOG,
            list(_WIPE_DIAMOND_CONFIRM_DIALOG_HINTS),
            name=f"{name}_center",
        ):
            return False
        # 回退区域较大，必须同时存在确认/取消按钮特征，避免把一举歼灭主弹窗误判为二次确认框
        return self._has_diamond_confirm_button(
            NikkeROI.POPUP_CENTER_DIALOG, name=f"{name}_center_btn"
        ) and self.has_ocr(
            NikkeROI.POPUP_CENTER_DIALOG,
            list(_WIPE_DIAMOND_CANCEL_BUTTON_HINTS),
            name=f"{name}_center_cancel",
        )

    def _has_wipe_claim_screen(self) -> bool:
        return self.has_ocr(
            (0.20, 0.20, 0.80, 0.88),
            list(_WIPE_CLAIM_LABELS),
            name="outpost_diamond_claim_screen",
        )

    def _diamond_confirm_click_confirmed(self) -> bool:
        """确认按钮点击后：确认弹窗及确认按钮均消失即视为已生效。"""
        if self._is_diamond_confirm_dialog_open(
            name="outpost_diamond_confirm_dismiss_check"
        ):
            return False
        if self._has_diamond_confirm_button(
            NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_OK,
            name="outpost_diamond_confirm_dismiss_btn",
        ):
            return False
        return True

    def _wait_after_diamond_wipe_execute(self) -> str:
        """点击“进行歼灭”后短时轮询，返回 insufficient / confirm / claim / aborted。"""
        deadline = self._now() + _WIPE_DIAMOND_POLL_TIMEOUT
        while True:
            self.watch_frame(self.capture_frame())
            if self._has_diamond_insufficient_notice("outpost_diamond_insufficient_after"):
                return "insufficient"
            if self._is_diamond_confirm_dialog_open(name="outpost_diamond_confirm_after_exec"):
                return "confirm"
            if self._has_wipe_claim_screen():
                return "claim"
            if self._now() >= deadline:
                return "aborted"
            self._timed_sleep(_WIPE_DIAMOND_POLL_INTERVAL)

    def _confirm_diamond_wipe_dialog(self) -> bool:
        """勾选“今日不再显示”并点击耗钻二次确认弹窗的确认按钮。"""
        if not self.click_ocr(
            ["今日不再显示", "今日不再"],
            NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND,
            wait_after=0.25,
            name="outpost_diamond_dont_show",
        ):
            self.click_ocr(
                ["今日不再显示", "今日不再"],
                NikkeROI.POPUP_CENTER_DIALOG,
                wait_after=0.25,
                name="outpost_diamond_dont_show_center",
            )

        clicked = self.confirm_click_ocr(
            "确认消耗钻石一举歼灭",
            ["确认", "确定"],
            NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_OK,
            confirmed=self._diamond_confirm_click_confirmed,
            harmless=False,
            wait_after=0.6,
            name="outpost_diamond_confirm_ok",
        )
        if clicked:
            return True
        if self._diamond_confirm_click_confirmed():
            return True
        # 若主 ROI 内仍存在确认按钮（说明已点击但未确认生效），禁止回退重复点击避免二次扣钻
        if self._has_diamond_confirm_button(
            NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_OK, name="outpost_diamond_confirm_ok_presence"
        ):
            return False
        # 主 ROI 未命中确认按钮（文案/位置偏移）时回退右下安全区，避开左侧“取消”
        return self.confirm_click_ocr(
            "确认消耗钻石一举歼灭",
            ["确认", "确定"],
            _WIPE_DIAMOND_CONFIRM_FALLBACK_ROI,
            confirmed=self._diamond_confirm_click_confirmed,
            harmless=False,
            wait_after=0.6,
            name="outpost_diamond_confirm_ok_fallback",
        )

    def _wipe_button_has_cost_badge(self, frame) -> bool:
        if frame is None or getattr(frame, "ndim", 0) != 3 or frame.shape[2] < 3:
            return False
        h, w = frame.shape[:2]
        x1, y1, x2, y2 = _WIPE_COST_BADGE_ROI
        badge = frame[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w), :3].astype("int16")
        if not badge.size:
            return False
        blue, green, red = badge.transpose(2, 0, 1)
        diamond = (blue >= 75) & (green <= 95) & (blue - red >= 45)
        silver = (badge.min(axis=2) > 180) & (badge.max(axis=2) - badge.min(axis=2) < 35)
        return float(diamond.mean()) >= 0.01 or float(silver.mean()) >= 0.25

    def _wipe_button_text(self) -> str:
        hits = self.ocr_in_roi(NikkeROI.OUTPOST_WIPE_OUT_SPENDZUAN, name="wipe_out_cost_button")
        return " ".join(str(getattr(hit, "name", hit) or "") for hit in hits)

    def _has_diamond_wipe_cost(self) -> bool:
        """检查执行按钮上的珠宝图标、费用及弹窗消费提示。"""
        if any(int(amount) >= 20 for amount in re.findall(r"\d+", self._wipe_button_text())):
            return True
        if self._wipe_button_has_cost_badge(self._peek_latest_frame()):
            return True
        if self.find_feature_in_roi("outpost_spendzuan", box=NikkeROI.OUTPOST_WIPE_OUT_SPENDZUAN) is not None:
            return True
        if self.find_feature_in_roi("outpost_wipe_out_btn", box=NikkeROI.OUTPOST_WIPE_OUT_SPENDZUAN) is not None:
            return True
        return self.has_ocr(
            NikkeROI.POPUP_CENTER_DIALOG,
            ["是否消耗珠宝", "优先扣除免费珠宝", "免费珠宝不足", "消耗珠宝"],
            name="wipe_out_diamond_cost_check",
        )

    def _has_free_wipe_label(self) -> bool:
        hits = self.ocr_in_roi(NikkeROI.POPUP_CENTER_DIALOG, name="wipe_out_free_check")
        cleaned = _strip_wipe_disclaimer(" ".join(str(getattr(hit, "name", hit) or "") for hit in hits))
        if self._peek_latest_frame() is None:
            # 无帧时保留旧式 OCR 模拟数据中的免费标识。
            return "免费" in cleaned.replace("免费珠宝", "") or "FREE" in cleaned
        cleaned = cleaned.replace(_WIPE_STATIC_SUBTITLE, "")
        if "珠宝不足" in cleaned:
            return False
        button_text = self._wipe_button_text()
        if not any(label in button_text for label in _WIPE_EXECUTE_LABELS):
            return False
        if any(int(amount) > 0 for amount in re.findall(r"\d+", button_text)):
            return False
        explicit_free = "免费" in cleaned.replace("免费珠宝", "") or "FREE" in cleaned
        return explicit_free or "今日剩余次数" in cleaned

    def _dismiss_no_reward_dialog(self) -> bool:
        """处理“无可获得”前哨奖励空弹窗并立即放行后续一举歼灭。"""
        if not self.has_ocr(
            NikkeROI.OUTPOST_NO_REWARD_DIALOG,
            ["无可获得"],
            name="outpost_no_reward_check",
        ):
            return False
        self.click_ocr(
            ["确认", "确定"],
            NikkeROI.OUTPOST_NO_REWARD_CONFIRM,
            wait_after=0.4,
            name="outpost_no_reward_confirm",
        )
        return True

    def _open_wipe_out_dialog(self) -> bool:
        return bool(
            self.enter_page(
                "wipe_out_dialog",
                lambda: self.click_ocr(
                    ["一举歼灭", "举歼灭", "歼灭"],
                    NikkeROI.OUTPOST_REWARD_ACTIONS,
                    wait_after=0.3,
                    name="outpost_wipe_out_ocr",
                ),
                target_check=lambda _fr: self.has_ocr(
                    NikkeROI.POPUP_CENTER_DIALOG,
                    ["进行歼灭", "进行一举歼灭", "确认", "免费", "珠宝"],
                    name="wipe_out_dialog_check",
                ),
                label="打开一举歼灭弹窗",
                harmless=True,
            )
        )

    def _claim_wipe_out_reward(self) -> None:
        deadline = self._now() + 2.0
        while True:
            self.watch_frame(self.capture_frame())
            if self.click_ocr(
                ["点击领取奖励", "点击领取", "领取奖励"],
                (0.20, 0.20, 0.80, 0.88),
                wait_after=0.6,
                name="outpost_wipe_claim",
            ):
                break
            if self.has_ocr(NikkeROI.OUTPOST_REWARD_ACTIONS, ["一举歼灭", "获得奖励"], name="outpost_wipe_back_check"):
                break
            if self._now() >= deadline:
                break
            self._timed_sleep(0.3)
        self.dismiss_transient_popups(max_rounds=2)

    def _run_diamond_wipe_out(self, count: int) -> None:
        """仅在配置显式开启“使用钻石一举歼灭”且次数 > 0 时执行钻石扫荡。"""
        for idx in range(count):
            self._set_step(f"执行钻石一举歼灭 {idx + 1}/{count}")
            # 先判断是否已停留在耗钻二次确认框（例如上轮残留），避免重复盲点“进行歼灭”
            dialog_ready = self._is_diamond_confirm_dialog_open(
                require_button=True,
                name="outpost_diamond_confirm_precheck",
            )
            if not dialog_ready:
                if not self._open_wipe_out_dialog():
                    break

                if self.has_ocr(
                    NikkeROI.OUTPOST_WIPE_OUT_LIMIT_PAGE,
                    ["关卡通关次数", "关卡通关", "通关次数", "已达上限"],
                    name="outpost_diamond_wipe_limit",
                ):
                    self.log_info("一举歼灭次数已达上限，停止钻石一举歼灭")
                    self.click_ocr(["取消", "关闭"], NikkeROI.POPUP_CENTER_DIALOG, wait_after=0.3)
                    break

                if self._has_diamond_insufficient_notice("outpost_diamond_insufficient"):
                    self.log_info("免费珠宝不足，中止钻石一举歼灭")
                    self.click_ocr(["取消", "关闭", "确认"], NikkeROI.POPUP_CENTER_DIALOG, wait_after=0.3)
                    break

                dialog_ready = self._is_diamond_confirm_dialog_open(
                    require_button=True,
                    name="outpost_diamond_confirm_precheck_after_open",
                )

            outcome = "confirm" if dialog_ready else ""
            if not dialog_ready:
                executed = self.confirm_click_ocr(
                    f"执行钻石一举歼灭 ({idx + 1}/{count})",
                    ["进行歼灭", "进行一举歼灭"],
                    NikkeROI.OUTPOST_WIPE_OUT_EXECUTE,
                    harmless=False,
                    wait_after=0.6,
                    name="outpost_diamond_wipe_exec",
                )
                if not executed:
                    executed = self.confirm_click_ocr(
                        f"执行钻石一举歼灭 ({idx + 1}/{count})",
                        ["进行歼灭", "进行一举歼灭", "确认"],
                        NikkeROI.POPUP_CENTER_DIALOG,
                        harmless=False,
                        wait_after=0.6,
                        name="outpost_diamond_wipe_exec_fallback",
                    )
                if not executed:
                    self._log_warn(
                        f"第 {idx + 1}/{count} 次钻石一举歼灭未找到“进行歼灭”按钮，已中止以免误报完成"
                    )
                    break
                outcome = self._wait_after_diamond_wipe_execute()

            if outcome == "insufficient":
                self.log_info("免费珠宝不足，中止钻石一举歼灭")
                self.click_ocr(["取消", "关闭", "确认"], NikkeROI.POPUP_CENTER_DIALOG, wait_after=0.3)
                break
            if outcome == "confirm":
                if not self._confirm_diamond_wipe_dialog():
                    self._log_warn(
                        f"第 {idx + 1}/{count} 次钻石一举歼灭二次确认按钮未能点击，已中止以免误报完成"
                    )
                    self.click_ocr(
                        _WIPE_DIAMOND_CANCEL_BUTTON_HINTS,
                        NikkeROI.POPUP_CENTER_DIALOG,
                        wait_after=0.3,
                        name="outpost_diamond_confirm_abort_cancel",
                    )
                    self.dismiss_transient_popups(max_rounds=2)
                    break
            elif outcome != "claim":
                self._log_warn(
                    f"第 {idx + 1}/{count} 次钻石一举歼灭点击后未检测到二次确认或领奖画面，已中止以免误报完成"
                )
                break

            self._claim_wipe_out_reward()
            self.log_info(f"已完成第 {idx + 1}/{count} 次钻石一举歼灭")

    def run(self) -> bool:
        self.log_info("开始执行：前哨基地收菜与一举歼灭")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self.log_error("无法回到大厅，跳过前哨基地收菜")
            self._preserve_failure_context("无法回到游戏大厅，跳过前哨基地收菜", overwrite_why=False)
            return False

        def _click_outpost_defense_entry() -> bool:
            hit = self.find_feature_in_roi(
                "lobby_outpost_defense_btn",
                box=NikkeROI.LOBBY_OUTPOST_DEFENSE,
                threshold=0.72,
            )
            if hit is not None:
                self.notify_pressed()
                self.click_box(hit)
                self._wait_step(0.4)
                return True
            if self.click_ocr(
                ["前哨防御", "前哨", "防御", "LV", "%"],
                NikkeROI.LOBBY_OUTPOST_DEFENSE,
                wait_after=0.4,
                name="lobby_outpost_defense_btn",
            ):
                return True
            return False

        self._set_step("进入前哨防御")
        entered = self.enter_page(
            "outpost_defense",
            _click_outpost_defense_entry,
            target_check=lambda _fr: (
                self.find_feature_in_roi("outpost_claim_reward_btn", box=NikkeROI.OUTPOST_REWARD_ACTIONS)
                is not None
                or self.has_ocr(
                    NikkeROI.OUTPOST_REWARD_ACTIONS,
                    ["领取奖励", "获得奖励", "领取", "一举歼灭"],
                    name="outpost_defense_check",
                )
                or self.has_ocr(
                    NikkeROI.OUTPOST_TITLE_ROI,
                    ["防御前哨基地", "前哨基地防御", "前哨防御"],
                    name="outpost_defense_title",
                )
            ),
            before_check=lambda fr: self.in_lobby(fr),
            fixed=lambda: self.click_relative(0.275, 0.840),
            label="进入前哨基地防御",
            harmless=True,
            timeout=4.0,
            handle_popups=True,
        )
        if not entered:
            self.log_info("未定位到前哨基地防御入口")
            self._preserve_failure_context("未定位到前哨基地防御入口")
            self.back_to_lobby()
            return False

        self._set_step("领取前哨防御累积奖励")
        # 快速路径：进入时已显示“目前没有获得”则跳过领取，直接走一举歼灭
        if self.has_ocr(
            NikkeROI.OUTPOST_NO_TIME_REWARD,
            ["目前没有获得", "目前没有", "没有获得"],
            name="outpost_no_time_reward",
        ):
            self.log_info("前哨基地当前暂无累积奖励（目前没有获得），直接进入一举歼灭")
        elif self.confirm_click_feature_or_ocr(
            "领取防御奖励",
            "outpost_claim_reward_btn",
            ["获得奖励", "领取奖励", "领取"],
            NikkeROI.OUTPOST_REWARD_ACTIONS,
            harmless=True,
            wait_after=0.5,
        ):
            if self._dismiss_no_reward_dialog():
                self.log_info("前哨基地无可获得奖励，已确认并直接进入一举歼灭")
            else:
                claim_deadline = self._now() + 5.5
                claimed_any = False
                while True:
                    self.watch_frame(self.capture_frame())
                    if self._dismiss_no_reward_dialog():
                        if not claimed_any:
                            self.log_info("前哨基地无可获得奖励，已确认并直接进入一举歼灭")
                        break
                    if self.click_ocr(
                        ["点击领取奖励", "领取奖励", "点击领取"],
                        (0.20, 0.20, 0.80, 0.88),
                        wait_after=0.6,
                        name="outpost_claim_reward_popup",
                    ):
                        claimed_any = True
                        # 连续升级弹窗（如“LEVEL UP 指挥官升级”）会紧随出现，继续轮询直至退回前哨动作栏
                        if self.capture_frame() is None:
                            break
                        continue
                    if claimed_any and self.has_ocr(
                        NikkeROI.OUTPOST_REWARD_ACTIONS,
                        ["一举歼灭", "获得奖励"],
                        name="outpost_dialog_still_open",
                    ):
                        break
                    if self._now() >= claim_deadline:
                        break
                    self._timed_sleep(0.35)
                if claimed_any:
                    self.log_info("已收取前哨基地防御奖励")
                # 若仍有级联升级/奖励蒙版残留且“一举歼灭”未露面，再清弹窗并短暂等待前哨按钮恢复
                if not self.has_ocr(
                    NikkeROI.OUTPOST_REWARD_ACTIONS,
                    ["一举歼灭", "获得奖励"],
                    name="outpost_dialog_still_open",
                ):
                    self.dismiss_transient_popups(max_rounds=3)
                    restore_deadline = self._now() + 2.5
                    while self._now() < restore_deadline:
                        if self.has_ocr(
                            NikkeROI.OUTPOST_REWARD_ACTIONS,
                            ["一举歼灭", "获得奖励"],
                            name="outpost_dialog_still_open",
                        ) or self.in_lobby():
                            break
                        self._timed_sleep(0.35)

        if self.config.get("执行每日免费一举歼灭", True):
            self._set_step("执行免费一举歼灭")
            # 若此前弹窗清理意外关闭了前哨防御页，则重新点开一次再执行一举歼灭
            if (
                not self.has_ocr(NikkeROI.OUTPOST_REWARD_ACTIONS, ["一举歼灭", "获得奖励"], name="outpost_wipe_precheck")
                and not self.has_ocr(NikkeROI.OUTPOST_TITLE_ROI, ["防御前哨基地", "前哨基地防御", "前哨防御"], name="outpost_title_precheck")
                and self.in_lobby()
            ):
                self.enter_page(
                    "outpost_defense",
                    _click_outpost_defense_entry,
                    target_check=lambda _fr: (
                        self.has_ocr(NikkeROI.OUTPOST_REWARD_ACTIONS, ["一举歼灭", "获得奖励"], name="outpost_defense_check")
                        or self.has_ocr(NikkeROI.OUTPOST_TITLE_ROI, ["防御前哨基地", "前哨基地防御"], name="outpost_defense_title")
                    ),
                    before_check=lambda fr: self.in_lobby(fr),
                    fixed=lambda: self.click_relative(0.275, 0.840),
                    label="重新进入前哨基地防御",
                    harmless=True,
                    timeout=4.0,
                    handle_popups=True,
                )
            # outpost_wipe_out_btn / outpost_spendzuan 为耗钻图标，仅用于反向拦截绝不误点
            opened_wipe = self._open_wipe_out_dialog()
            if opened_wipe:
                if not self._has_diamond_wipe_cost() and self._has_free_wipe_label():
                    # 绝不补按，防止免费额度刚消耗完毕时二次误花珠宝
                    has_frame = self._peek_latest_frame() is not None
                    executed = self.confirm_click_ocr(
                        "确认免费一举歼灭",
                        _WIPE_EXECUTE_LABELS if has_frame else (*_WIPE_EXECUTE_LABELS, "确认", "免费"),
                        NikkeROI.OUTPOST_WIPE_OUT_SPENDZUAN if has_frame else NikkeROI.OUTPOST_WIPE_OUT_EXECUTE,
                        harmless=False,
                        wait_after=0.8,
                        name="wipe_out_confirm",
                    )
                    if not executed and not has_frame:
                        executed = self.confirm_click_ocr(
                            "确认免费一举歼灭",
                            ["进行歼灭", "进行一举歼灭", "确认", "免费"],
                            NikkeROI.POPUP_CENTER_DIALOG,
                            harmless=False,
                            wait_after=0.8,
                            name="wipe_out_confirm_fallback",
                        )
                    if executed:
                        self.log_info("已完成每日免费一举歼灭")
                        self._claim_wipe_out_reward()
                else:
                    self.log_info("检测到耗钻标识或缺少免费标识，为防止误花珠宝已自动取消免费一举歼灭")
                    self.click_ocr(
                        ["取消", "关闭"],
                        NikkeROI.POPUP_CENTER_DIALOG,
                        wait_after=0.3,
                        name="wipe_out_cancel_non_free",
                    )
                    self.dismiss_popups_until_clear(max_rounds=1)

        use_diamond_wipe = bool(self.config.get("使用钻石一举歼灭", False))
        diamond_wipe_count = max(0, int(self.config.get("钻石一举歼灭次数", 0) or 0))
        if use_diamond_wipe and diamond_wipe_count > 0:
            self._run_diamond_wipe_out(diamond_wipe_count)

        # 退出前哨防御弹窗后归位大厅
        self._set_step("返回大厅")
        self.click_ocr(
            ["关闭", "返回"],
            NikkeROI.OUTPOST_EXIT_BTN,
            wait_after=0.3,
            name="outpost_exit_btn",
        )
        return self.back_to_lobby()
