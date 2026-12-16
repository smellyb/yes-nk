"""方舟模拟室自动快速通关任务（对齐 MaaNikke v2.4.2 5-C 快速模拟闭环状态机）。"""

from __future__ import annotations

from typing import Any, Sequence

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


def _norm_box(x: int, y: int, w: int, h: int) -> NormalizedBox:
    return (x / 1280.0, y / 720.0, (x + w) / 1280.0, (y + h) / 720.0)


# MaaNikke simroom.json 1280x720 归一化区域常量
_SIM_TOP_RIGHT_END_ROI: NormalizedBox = _norm_box(1117, 27, 159, 88)
_SIM_CONFIRM_RESET_ROI: NormalizedBox = _norm_box(465, 193, 352, 220)
_SIM_CONFIRM_BTN_ROI: NormalizedBox = _norm_box(644, 427, 162, 50)
_SIM_START_BTN_ROI: NormalizedBox = _norm_box(561, 384, 159, 75)
_SIM_5C_ROI: NormalizedBox = _norm_box(678, 261, 181, 272)
_SIM_QUICK_BTN_ROI: NormalizedBox = _norm_box(636, 574, 201, 117)
_SIM_HAD_DONE_ROI: NormalizedBox = _norm_box(528, 341, 249, 121)
_SIM_NOT_5C_ROI: NormalizedBox = _norm_box(458, 280, 354, 149)
_SIM_SKIP_BUFF_ROI: NormalizedBox = _norm_box(471, 573, 358, 136)
_SIM_END_CENTER_ROI: NormalizedBox = _norm_box(298, 1, 715, 706)
_SIM_ALREADY_CLEARED_ROI: NormalizedBox = (0.35, 0.68, 0.65, 0.78)


class SimulationRoomTask(BaseNikkeTask):
    frozen_retry = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = "模拟室每日快速通关"
        self.description = (
            "进入方舟模拟室，处理残留模拟状态后选定 5-C 执行“快速模拟”，"
            "自动处理今日已通关、未选中 5-C 重试与跳过增益确认直至安全退出。"
        )
        self.default_config.update(
            {
                "目标难度": "难度 5",
                "目标区域": "C",
                "满战力直接跳过增益选择": True,
                "最大节点步数": 16,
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

    def _find_ocr_hit(
        self,
        box: NormalizedBox,
        keywords: Sequence[str],
        name: str = "",
    ) -> Any:
        hits = self.ocr_in_roi(box, name=name)
        for hit in hits:
            text = str(getattr(hit, "name", hit) or "")
            if any(kw in text for kw in keywords):
                return hit
        return None

    def _handle_residual_or_reset_confirm(self) -> bool:
        """处理顶角“模拟结束”及“模拟结束/重置/无法保存 -> 确认”弹窗。"""
        top_end = self._find_ocr_hit(
            _SIM_TOP_RIGHT_END_ROI,
            ["模拟结束", "结束"],
            name="sim_residual_end",
        )
        if top_end is not None:
            self.notify_pressed()
            self.click_box(top_end)
            self._wait_step(0.5)

        reset_hit = self._find_ocr_hit(
            _SIM_CONFIRM_RESET_ROI,
            ["模拟结束", "重置", "无法保存"],
            name="sim_reset_prompt",
        )
        if reset_hit is not None or top_end is not None:
            if self.confirm_click_ocr(
                "确认结束并重置模拟",
                ["确认"],
                _SIM_CONFIRM_BTN_ROI,
                harmless=True,
                wait_after=0.6,
                name="sim_reset_confirm",
            ):
                self.log_info("已确认结束/重置模拟室残留进度")
                return True
        return False

    def _select_5c(self) -> bool:
        """优先匹配 simroom_5c 模板，未命中时降级 OCR 选择难度 5 与 C 区。"""
        diff = str(self.config.get("目标难度", "难度 5"))
        sector = str(self.config.get("目标区域", "C"))
        hit_5c = self.find_feature_in_roi("simroom_5c", box=_SIM_5C_ROI, threshold=0.85)
        if hit_5c is not None:
            self.notify_pressed()
            self.click_box(hit_5c)
            self._wait_step(0.35)
            return True

        if self.click_ocr(
            ["5-C", "5C"],
            _SIM_5C_ROI,
            wait_after=0.35,
            name="sim_5c_ocr",
        ):
            return True

        clicked_diff = self.confirm_click_ocr(
            "选择模拟室难度",
            [diff, "5", "难度5"],
            NikkeROI.SIM_ROOM_DIFFICULTY,
            harmless=True,
            wait_after=0.3,
        )
        clicked_sector = self.confirm_click_ocr(
            "选择模拟室区域",
            [sector, f"{sector}区"],
            NikkeROI.SIM_ROOM_DIFFICULTY,
            harmless=True,
            wait_after=0.3,
        )
        return clicked_diff or clicked_sector

    def _exit_simroom_to_lobby(self) -> bool:
        """退出模拟室结算/主界面并返回大厅。"""
        self._set_step("退出模拟室返回大厅")
        if self.click_feature_or_ocr(
            "simroom_exit",
            ["退出", "返回"],
            NikkeROI.TOP_LEFT_BACK,
            wait_after=0.5,
        ):
            self._wait_step(0.3)
        self.click_feature_or_ocr(
            "nav_home_btn",
            ["大厅", "主界面"],
            NikkeROI.TOP_LEFT_BACK,
            wait_after=0.5,
        )
        return self.back_to_lobby()

    def _run_rapid_sim_flow(self) -> bool | None:
        """MaaNikke v2.4.2 5-C 快速模拟闭环；若页面无快速模拟按钮则返回 None 走传统节点兜底。"""
        self._set_step("模拟室 5-C 快速模拟")
        for _ in range(5):
            self._select_5c()
            if self.has_ocr(_SIM_QUICK_BTN_ROI, ["快速模拟"], name="sim_quick_check"):
                break
            self._timed_sleep(0.25)

        if not self.has_ocr(_SIM_QUICK_BTN_ROI, ["快速模拟"], name="sim_quick_check"):
            return None

        if self._find_ocr_hit(
            _SIM_ALREADY_CLEARED_ROI,
            ["该难度已通关", "重置模拟室后"],
            name="sim_already_cleared",
        ):
            self.log_info("检测到“该难度已通关”，今日模拟室已完成")
            close_x = self._find_any_popup_close_x()
            if close_x is not None:
                self.notify_pressed()
                self.click_box(close_x)
                self._wait_step(0.4)
            return self._exit_simroom_to_lobby()

        for attempt in range(3):
            if not self.confirm_click_ocr(
                "点击快速模拟",
                ["快速模拟"],
                _SIM_QUICK_BTN_ROI,
                harmless=False,
                wait_after=0.6,
                name="sim_quick_click",
            ):
                return None

            # 轮询快速模拟 4 种分支结果：今日已清、非 5-C、跳过增益确认、模拟结束
            for _poll in range(30):
                self.watch_frame(self.capture_frame())

                if self._find_ocr_hit(_SIM_HAD_DONE_ROI, ["不再显示"], name="sim_had_done"):
                    self.log_info("检测到“不再显示”，今日模拟室已完成")
                    close_x = self._find_any_popup_close_x()
                    if close_x is not None:
                        self.notify_pressed()
                        self.click_box(close_x)
                        self._wait_step(0.4)
                    else:
                        self.dismiss_popups_until_clear(max_rounds=2)
                    return self._exit_simroom_to_lobby()

                if self._find_ocr_hit(
                    _SIM_NOT_5C_ROI,
                    ["无法进行快速", "仅限5-C可以"],
                    name="sim_not_5c",
                ):
                    self.log_info(f"检测到未选中 5-C 提示，重新点选 5-C ({attempt + 1}/3)")
                    self.dismiss_popups_until_clear(max_rounds=1)
                    self._select_5c()
                    break

                skip_hit = self._find_ocr_hit(
                    _SIM_SKIP_BUFF_ROI,
                    ["跳过增益效果选择", "跳过增益", "效果选择"],
                    name="sim_skip_buffs",
                )
                if skip_hit is not None:
                    self.notify_pressed()
                    self.click_box(skip_hit)
                    self._wait_step(0.5)
                    self._handle_residual_or_reset_confirm()
                    return self._exit_simroom_to_lobby()

                if self.confirm_click_ocr(
                    "确认快速模拟结束",
                    ["模拟结束"],
                    _SIM_END_CENTER_ROI,
                    harmless=False,
                    wait_after=0.6,
                    name="sim_end_center",
                ):
                    self.dismiss_popups_until_clear(max_rounds=2)
                    self.log_info("模拟室 5-C 快速模拟已完成")
                    return self._exit_simroom_to_lobby()

                self._timed_sleep(0.5)

        return self._exit_simroom_to_lobby()

    def _run_legacy_node_fallback(self) -> bool:
        """兼容无快速模拟界面或旧版节点流测试桩的传统逐节点推进兜底。"""
        self.confirm_click_ocr(
            "正式进入模拟路线",
            ["开始模拟", "进入", "确认"],
            NikkeROI.BATTLE_START_BTN,
            harmless=False,
            wait_after=0.7,
        )

        max_steps = int(self.config.get("最大节点步数", 16))
        for step in range(max_steps):
            self._set_step(f"模拟室常规节点推进 {step + 1}/{max_steps}")
            self.watch_frame(self.capture_frame())
            state_hits = self.ocr_in_roi(NikkeROI.SIM_ROOM_STAGES, name="sim_room_state")
            state_text = " ".join(getattr(h, "name", str(h)) for h in state_hits)

            if "领取奖励" in state_text or "结束模拟" in state_text or "模拟结束" in state_text:
                if self.confirm_click_ocr(
                    "结束模拟领奖",
                    ["领取奖励", "结束模拟", "模拟结束"],
                    NikkeROI.BOTTOM_ACTION_BAR,
                    harmless=False,
                    wait_after=0.6,
                ):
                    self.confirm_click_ocr(
                        "确认模拟结算",
                        ["确认", "不选择", "完成"],
                        NikkeROI.POPUP_CENTER_DIALOG,
                        harmless=False,
                        wait_after=0.6,
                    )
                    self.dismiss_popups_until_clear(max_rounds=2)
                    self.log_info("模拟室本轮已通关并领取奖励")
                    break

            if self.config.get("满战力直接跳过增益选择", True) and (
                "不选择" in state_text or "跳过增益" in state_text or not state_hits
            ):
                if self.confirm_click_ocr(
                    "跳过模拟增益选择",
                    ["不选择", "跳过增益效果选择", "跳过增益", "跳过"],
                    NikkeROI.BOTTOM_ACTION_BAR,
                    harmless=True,
                    wait_after=0.5,
                ):
                    self.confirm_click_ocr(
                        "确认跳过增益",
                        ["确认"],
                        NikkeROI.POPUP_CENTER_DIALOG,
                        harmless=True,
                        wait_after=0.4,
                    )
                    continue

            if self.confirm_click_ocr(
                "选择模拟节点",
                ["快速战斗", "普通", "困难", "BOSS", "强化"],
                NikkeROI.SIM_ROOM_STAGES,
                harmless=True,
                wait_after=0.6,
                name="sim_node_pick",
            ):
                if self.confirm_click_ocr(
                    "模拟室快速战斗",
                    ["快速战斗"],
                    NikkeROI.BATTLE_START_BTN,
                    harmless=False,
                    wait_after=0.8,
                ):
                    self.dismiss_popups_until_clear(max_rounds=2)
                elif self.confirm_click_ocr(
                    "进入模拟战斗",
                    ["进入战斗", "开始战斗"],
                    NikkeROI.BATTLE_START_BTN,
                    harmless=False,
                    wait_after=1.0,
                ):
                    self.wait_battle_result("模拟室战斗结算", max_battle_seconds=120.0)
                    self.dismiss_popups_until_clear(max_rounds=2)
                continue

            if self.confirm_click_ocr(
                "检查模拟室领奖按钮",
                ["领取奖励", "结束模拟", "模拟结束"],
                NikkeROI.BOTTOM_ACTION_BAR,
                harmless=False,
                wait_after=0.6,
            ):
                self.confirm_click_ocr(
                    "确认模拟结算",
                    ["确认", "不选择", "完成"],
                    NikkeROI.POPUP_CENTER_DIALOG,
                    harmless=False,
                    wait_after=0.6,
                )
                self.dismiss_popups_until_clear(max_rounds=2)
                self.log_info("模拟室本轮已通关并领取奖励")
                break

            self.log_info(f"模拟室状态推进中 ({step + 1}/{max_steps})")
            self.dismiss_popups_until_clear(max_rounds=1)

        return self._exit_simroom_to_lobby()

    def _dismiss_cmos_or_season_reset(self) -> bool:
        """处理进入模拟室时偶发的“> CMOS RESET / 超频新赛季已开始”阻塞弹窗。"""
        if not self.has_ocr(
            NikkeROI.POPUP_CENTER_DIALOG,
            ["CMOS RESET", "CMOS", "INITIALIZE BIOS", "超频新赛季", "超频选项已变更"],
            name="sim_cmos_reset_check",
        ):
            return False
        if self.click_ocr(
            ["确认", "确定"],
            NikkeROI.POPUP_CENTER_DIALOG,
            wait_after=0.6,
            name="sim_cmos_reset_confirm",
        ):
            self.log_info("已确认关闭模拟室超频新赛季/CMOS RESET 提示弹窗")
            self.notify_progress()
            return True
        close_x = self._find_any_popup_close_x()
        if close_x is not None:
            self.notify_pressed()
            self.click_box(close_x)
            self._wait_step(0.6)
            self.notify_progress()
            return True
        return False

    def _has_sim_main_entry_controls(self) -> bool:
        return (
            self.has_ocr(_SIM_START_BTN_ROI, ["开始模拟"], name="sim_room_entry_check")
            or self.has_ocr(
                NikkeROI.BATTLE_START_BTN,
                ["开始模拟", "继续模拟"],
                name="sim_room_entry_fallback",
            )
            or self._find_ocr_hit(
                _SIM_TOP_RIGHT_END_ROI,
                ["模拟结束"],
                name="sim_residual_check",
            )
            is not None
        )

    def run(self) -> bool:
        self.log_info("开始执行：模拟室每日快速通关")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过模拟室", overwrite_why=False)
            return False

        self._set_step("进入方舟")
        in_ark = self.enter_page(
            "ark",
            lambda: self.click_feature_or_ocr(
                "lobby_ark_icon",
                ["方舟"],
                NikkeROI.LOBBY_RIGHT_SHORTCUTS,
                wait_after=0.4,
            ),
            target_check=lambda _fr: (
                self.find_feature_in_roi("ark_sim_room_entry", box=NikkeROI.ARK_MODE_GRID)
                is not None
                or self.has_ocr(NikkeROI.ARK_MODE_GRID, ["模拟室"], name="ark_sim_check")
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入方舟",
            harmless=True,
        )
        if not in_ark:
            self._preserve_failure_context("未能进入方舟界面")
            self.back_to_lobby()
            return False

        self._set_step("进入模拟室")
        in_sim = self.enter_page(
            "simulation_room",
            lambda: self.click_feature_or_ocr(
                "ark_sim_room_entry",
                ["模拟室"],
                NikkeROI.ARK_MODE_GRID,
                wait_after=0.4,
            ),
            target_check=lambda _fr: (
                self._has_sim_main_entry_controls()
                or self.has_ocr(
                    NikkeROI.POPUP_CENTER_DIALOG,
                    ["CMOS RESET", "CMOS", "超频新赛季", "开始超频", "REMAINING REWARDS"],
                    name="sim_cmos_reset_check",
                )
            ),
            label="进入模拟室",
            harmless=True,
        )
        if not in_sim:
            self._preserve_failure_context("未能进入模拟室界面")
            self.back_to_lobby()
            return False

        self._set_step("清理模拟室残留与赛季弹窗")

        for _ in range(5):
            if self._dismiss_cmos_or_season_reset():
                self._wait_step(0.4)
                continue
            if self._has_sim_main_entry_controls():
                break
            self._timed_sleep(0.4)

        # 处理残留未结算模拟 (simbug)
        if self._find_ocr_hit(_SIM_TOP_RIGHT_END_ROI, ["模拟结束"], name="sim_residual_check"):
            self._handle_residual_or_reset_confirm()

        if not self.confirm_click_ocr(
            "点击开始模拟",
            ["开始模拟"],
            _SIM_START_BTN_ROI,
            harmless=True,
            wait_after=0.6,
            name="sim_start_btn",
        ):
            self.confirm_click_ocr(
                "进入难度区域选择",
                ["开始模拟", "继续模拟"],
                NikkeROI.BATTLE_START_BTN,
                harmless=True,
                wait_after=0.5,
            )

        rapid_res = self._run_rapid_sim_flow()
        if rapid_res is not None:
            return rapid_res

        return self._run_legacy_node_fallback()
