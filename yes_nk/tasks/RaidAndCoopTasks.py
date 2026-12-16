"""限时团队与突击副本任务集合（协同作战 / 单人突击 / 联盟突袭 Beta 闭环版）。

对齐 MaaNikke v2.4.2 流水线：
- teambattle.json -> CoopOperationTask
- soloraid.json -> SoloRaidTask
- lianmengtuxi.json -> UnionRaidTask
"""

from __future__ import annotations

from typing import Sequence

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


def _norm_box(x: int, y: int, w: int, h: int) -> NormalizedBox:
    """将 1280x720 基准 [x, y, w, h] 转换为归一化 (x1, y1, x2, y2)。"""
    return (x / 1280.0, y / 720.0, (x + w) / 1280.0, (y + h) / 720.0)


def _box_center(box: NormalizedBox) -> tuple[float, float]:
    """返回归一化 ROI 的中心点 (cx, cy)。"""
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


# --- 协同作战 (teambattle.json, 1280x720 归一化) ---
COOP_LEFT_BANNER_ROI: NormalizedBox = _norm_box(6, 116, 181, 272)
COOP_MORE_EVENT_ROI: NormalizedBox = _norm_box(3, 112, 214, 278)
COOP_TOP_LEFT_ROI: NormalizedBox = _norm_box(0, 0, 84, 44)
COOP_LIMIT_POPUP_ROI: NormalizedBox = _norm_box(473, 239, 340, 171)
COOP_LIMIT_CANCEL_ROI: NormalizedBox = _norm_box(453, 395, 198, 108)
COOP_MATCH_BTN_ROI: NormalizedBox = _norm_box(1093, 526, 169, 77)
COOP_DIFF_DIALOG_ROI: NormalizedBox = _norm_box(391, 202, 514, 336)
COOP_DIFF_OPTIONS_ROI: NormalizedBox = _norm_box(399, 192, 525, 360)
COOP_DIFF_CONFIRM_ROI: NormalizedBox = _norm_box(395, 173, 520, 408)
COOP_MATCHING_DIALOG_ROI: NormalizedBox = _norm_box(530, 267, 198, 98)
COOP_MATCHING_CONFIRM_ROI: NormalizedBox = _norm_box(513, 397, 285, 125)
COOP_MATCH_FOUND_ROI: NormalizedBox = _norm_box(429, 236, 379, 203)
COOP_ACCEPT_ROI: NormalizedBox = _norm_box(659, 466, 128, 33)
COOP_ROOM_HEADER_ROI: NormalizedBox = _norm_box(550, 30, 201, 114)
COOP_ROOM_CHECK_ROI: NormalizedBox = _norm_box(521, 44, 222, 94)
COOP_NIKKE_SLOT1_ROI: NormalizedBox = _norm_box(43, 438, 35, 38)
COOP_READY_BTN_ROI: NormalizedBox = _norm_box(582, 664, 118, 29)
COOP_FIGHTING_ROI: NormalizedBox = _norm_box(0, 0, 93, 58)
COOP_EXIT_CLICK_ROI: NormalizedBox = _norm_box(551, 602, 168, 77)

# --- 单人突击 (soloraid.json, 1280x720 归一化) ---
SOLO_LEFT_BANNER_ROI: NormalizedBox = _norm_box(6, 116, 181, 272)
SOLO_MORE_EVENT_ROI: NormalizedBox = _norm_box(3, 112, 214, 278)
SOLO_TOP_LEFT_ROI: NormalizedBox = _norm_box(0, 0, 84, 44)
SOLO_RANKING_RESULT_ROI: NormalizedBox = _norm_box(344, 109, 620, 507)
SOLO_RESULT_DISMISS_ROI: NormalizedBox = _norm_box(1081, 288, 24, 130)
SOLO_QUICK_FIGHT_ROI: NormalizedBox = _norm_box(407, 419, 496, 216)
SOLO_NO_TIMES_ROI: NormalizedBox = _norm_box(447, 279, 389, 159)
SOLO_HAVE_TIMES_ROI: NormalizedBox = _norm_box(477, 285, 329, 241)
SOLO_MAX_BTN_ROI: NormalizedBox = _norm_box(721, 500, 20, 15)
SOLO_QUICK_CONFIRM_FIGHT_ROI: NormalizedBox = _norm_box(599, 458, 248, 152)
SOLO_CHALLENGE_BTN_ROI: NormalizedBox = _norm_box(436, 433, 410, 200)
SOLO_CHALLENGE_COST_ROI: NormalizedBox = _norm_box(495, 162, 273, 196)
SOLO_CHALLENGE_COST_CONFIRM_ROI: NormalizedBox = _norm_box(629, 357, 239, 149)
SOLO_FIGHTPAGE_ROI: NormalizedBox = _norm_box(409, 281, 462, 182)
SOLO_INTO_FIGHT_ROI: NormalizedBox = _norm_box(633, 564, 247, 111)
SOLO_NO_TEAMS_ROI: NormalizedBox = _norm_box(436, 303, 406, 109)
SOLO_TEAM_BAR_ROI: NormalizedBox = _norm_box(586, 440, 256, 75)
SOLO_DEFEATED_ROI: NormalizedBox = _norm_box(428, 163, 450, 184)
SOLO_DEFEATED_CONFIRM_ROI: NormalizedBox = _norm_box(496, 401, 335, 165)
SOLO_FIGHTING_ROI: NormalizedBox = _norm_box(0, 0, 165, 73)
SOLO_FINISH_CLICK_ROI: NormalizedBox = _norm_box(398, 426, 514, 290)
SOLO_FINISH_CONFIRM_ROI: NormalizedBox = _norm_box(317, 132, 672, 449)

# --- 联盟突袭 (lianmengtuxi.json, 1280x720 归一化) ---
UNION_LOBBY_ICON_ROI: NormalizedBox = _norm_box(1183, 149, 90, 244)
UNION_HEADER_ROI: NormalizedBox = _norm_box(3, 5, 85, 47)
UNION_RAID_ENTRY_ROI: NormalizedBox = _norm_box(592, 574, 91, 39)
UNION_ENDED_ROI: NormalizedBox = _norm_box(461, 319, 357, 90)
UNION_REWARDS_ROI: NormalizedBox = _norm_box(433, 114, 419, 466)
UNION_REWARDS_CLAIM_ROI: NormalizedBox = _norm_box(552, 644, 176, 51)
UNION_REWARDS_CONFIRM_ROI: NormalizedBox = _norm_box(437, 433, 425, 168)
UNION_BOSS_CLICK_ROI: NormalizedBox = _norm_box(561, 498, 157, 36)
UNION_BOSS_RECLICK_ROI: NormalizedBox = _norm_box(571, 495, 147, 40)
UNION_OTHER_BTN_ROI: NormalizedBox = _norm_box(748, 357, 114, 163)
UNION_FIGHT_BTN_ROI: NormalizedBox = _norm_box(651, 645, 197, 71)
UNION_CANT_FIGHT_ROI: NormalizedBox = _norm_box(516, 341, 248, 39)
UNION_CANT_FIGHT_LOWER_ROI: NormalizedBox = _norm_box(464, 541, 353, 28)
UNION_TEAM_BAR_ROI: NormalizedBox = _norm_box(597, 475, 223, 38)
UNION_FIGHT_FINISH_ROI: NormalizedBox = _norm_box(559, 609, 182, 69)

_TEAM_SLOTS: tuple[str, ...] = ("01", "02", "03", "04", "05")
_UNION_FALLBACK_TEAMS: tuple[str, ...] = ("02", "03", "04", "05")


def _click_left_banner_with_expand(
    task: BaseNikkeTask,
    feature_name: str,
    keywords: Sequence[str],
    banner_roi: NormalizedBox,
    more_roi: NormalizedBox,
) -> bool:
    """在左侧活动横幅区域点击指定入口；若折叠则先点开“更多”再重试。"""
    if task.click_feature_or_ocr(feature_name, keywords, banner_roi, wait_after=0.4):
        return True
    if task.click_feature_or_ocr(feature_name, keywords, NikkeROI.LOBBY_LEFT_BANNERS, wait_after=0.4):
        return True
    if task.click_ocr(["更多"], more_roi, wait_after=0.4, name=f"{feature_name}_more"):
        if task.click_feature_or_ocr(feature_name, keywords, banner_roi, wait_after=0.4):
            return True
        return task.click_feature_or_ocr(
            feature_name, keywords, NikkeROI.LOBBY_LEFT_BANNERS, wait_after=0.4
        )
    return False


class CoopOperationTask(BaseNikkeTask):
    """协同作战自动匹配与每日 3 次挂机（闭环状态机版）。"""

    frozen_retry = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "协同作战自动匹配"
        self.description = "检测限时协同作战开放状态，自动匹配普通/挑战模式并消耗每日 3 次挑战次数。"
        self.default_config.update(
            {
                "目标难度": "普通",
                "每日匹配次数": 3,
                "匹配等待超时(秒)": 60.0,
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

    def _check_daily_limit_reached(self) -> bool:
        """检测“已超出每日游戏奖励次数”弹窗，存在则点击“取消”并退出。"""
        if not self.has_ocr(
            COOP_LIMIT_POPUP_ROI,
            ["已超出每日游戏奖励次数", "已超出", "游戏奖励次数"],
            name="coop_limit_check",
        ):
            return False
        self.confirm_click_ocr(
            "关闭协同次数上限弹窗",
            ["取消"],
            COOP_LIMIT_CANCEL_ROI,
            harmless=True,
            wait_after=0.4,
            name="coop_limit_cancel",
        )
        self.log_info("协同作战已超出每日游戏奖励次数，返回大厅")
        return True

    def _wait_and_accept_match(self, timeout_seconds: float) -> bool:
        """等待“已完成匹配”出现并点击“接受”。"""
        deadline = self._now() + max(5.0, float(timeout_seconds))
        max_polls = 120
        for _ in range(max_polls):
            frame = self.watch_frame(self.capture_frame())
            if self.has_ocr(COOP_ROOM_HEADER_ROI, ["协同作战"], name="coop_room_early_check"):
                return True

            if self.has_ocr(
                COOP_MATCH_FOUND_ROI,
                ["已完成匹配", "协同作战"],
                name="coop_match_found_check",
            ) or self.find_feature_in_roi("teambattle_accept") is not None:
                if self.confirm_click_ocr(
                    "接受协同匹配",
                    ["接受"],
                    COOP_ACCEPT_ROI,
                    harmless=True,
                    wait_after=0.6,
                    name="coop_accept_ocr",
                ):
                    return True
                if self.confirm_click_feature_or_ocr(
                    "接受协同匹配(模板)",
                    "teambattle_accept",
                    ["接受"],
                    NikkeROI.FULL_CENTER,
                    harmless=True,
                    wait_after=0.6,
                ):
                    return True

            if frame is None or self._now() >= deadline:
                break
            self._timed_sleep(0.5)
        return False

    def _prepare_in_room(self) -> bool:
        """在协同作战房间内选择 1 号位妮姬并点击“准备”。"""
        sx, sy = _box_center(COOP_NIKKE_SLOT1_ROI)
        for _ in range(5):
            self.watch_frame(self.capture_frame())
            if self.has_ocr(
                COOP_ROOM_HEADER_ROI, ["协同作战"], name="coop_room_header"
            ) or self.has_ocr(COOP_ROOM_CHECK_ROI, ["协同作战"], name="coop_room_check"):
                self.notify_pressed()
                self.click_relative(sx, sy)
                self._wait_step(0.3)
            if self.confirm_click_ocr(
                "点击协同准备",
                ["准备", "准备完成"],
                COOP_READY_BTN_ROI,
                harmless=True,
                wait_after=0.8,
                name="coop_ready_btn",
            ):
                return True
        return self.confirm_click_ocr(
            "兜底点击协同准备",
            ["准备完成", "准备"],
            NikkeROI.BATTLE_START_BTN,
            harmless=True,
            wait_after=0.8,
            name="coop_ready_fallback",
        )

    def run(self) -> bool:
        self._done_already_note = ""
        self.log_info("开始执行：协同作战自动匹配")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过协同作战", overwrite_why=False)
            return False

        self._set_step("进入协同作战")
        entered = self.enter_page(
            "coop",
            lambda: _click_left_banner_with_expand(
                self,
                "lobby_coop_banner",
                ["协同作战", "协同", "作战"],
                COOP_LEFT_BANNER_ROI,
                COOP_MORE_EVENT_ROI,
            ),
            target_check=lambda _fr: (
                self.has_ocr(
                    COOP_TOP_LEFT_ROI,
                    ["协同作战", "协同", "作战"],
                    name="coop_top_check",
                )
                or self.has_ocr(
                    COOP_MATCH_BTN_ROI,
                    ["开始匹配", "匹配"],
                    name="coop_page_check",
                )
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入协同作战",
            harmless=True,
        )
        if not entered:
            self.log_info("当前未检测到开放中的协同作战活动，已自动跳过")
            self._done_already_note = "当前协同作战未开放，已跳过"
            self.back_to_lobby()
            return True

        runs = max(1, int(self.config.get("每日匹配次数", 3)))
        diff = str(self.config.get("目标难度", "普通"))
        match_timeout = float(self.config.get("匹配等待超时(秒)", 60.0))
        completed_runs = 0

        for idx in range(runs):
            self._set_step(f"协同作战匹配 {idx + 1}/{runs}")
            self.watch_frame(self.capture_frame())
            if self._check_daily_limit_reached():
                if completed_runs == 0:
                    self._done_already_note = "协同作战今日奖励次数已用尽，已跳过"
                break

            matched_start = self.confirm_click_ocr(
                "点击开始匹配",
                ["开始匹配", "配对", "匹配"],
                COOP_MATCH_BTN_ROI,
                harmless=False,
                wait_after=0.7,
                name="coop_start_match",
            )
            if not matched_start:
                matched_start = self.confirm_click_ocr(
                    "点击开始匹配(兜底区域)",
                    ["开始匹配", "配对", "匹配"],
                    NikkeROI.BATTLE_START_BTN,
                    harmless=False,
                    wait_after=0.7,
                    name="coop_start_match_fallback",
                )
            if not matched_start:
                break

            if self._check_daily_limit_reached():
                if completed_runs == 0:
                    self._done_already_note = "协同作战今日奖励次数已用尽，已跳过"
                break

            if self.has_ocr(
                COOP_DIFF_DIALOG_ROI,
                ["选择匹配难度", "匹配难度"],
                name="coop_diff_dialog",
            ):
                self.confirm_click_ocr(
                    f"选择协同难度 {diff}",
                    [diff, "普通"],
                    COOP_DIFF_OPTIONS_ROI,
                    harmless=True,
                    wait_after=0.4,
                    name="coop_diff_option",
                )
                self.confirm_click_ocr(
                    "确认协同匹配难度",
                    ["确认"],
                    COOP_DIFF_CONFIRM_ROI,
                    harmless=True,
                    wait_after=0.6,
                    name="coop_diff_confirm",
                )

            if self.has_ocr(
                COOP_MATCHING_DIALOG_ROI,
                ["正在配对中"],
                name="coop_matching_dialog",
            ):
                self.confirm_click_ocr(
                    "确认正在配对中提示",
                    ["确认"],
                    COOP_MATCHING_CONFIRM_ROI,
                    harmless=True,
                    wait_after=0.5,
                    name="coop_matching_confirm",
                )

            if self._check_daily_limit_reached():
                if completed_runs == 0:
                    self._done_already_note = "协同作战今日奖励次数已用尽，已跳过"
                break

            if not self._wait_and_accept_match(match_timeout):
                self.log_info("未接收到协同匹配确认弹窗，结束本次匹配")
                break

            if not self._prepare_in_room():
                self.log_info("协同作战房间未能完成准备，退出")
                break

            self._set_step(f"协同作战战斗 {idx + 1}/{runs}")
            self.wait_battle_result(
                f"协同作战第 {idx + 1} 场结算",
                max_battle_seconds=240.0,
                result_keywords=(
                    "点击任意处",
                    "任意处",
                    "点击画面继续",
                    "点击继续",
                    "确认",
                    "ESC",
                ),
            )
            self.confirm_click_ocr(
                "点击任意处退出协同结算",
                ["点击任意处", "任意处", "ESC"],
                COOP_EXIT_CLICK_ROI,
                harmless=True,
                wait_after=0.4,
                name="coop_exit_result",
            )
            self.dismiss_popups_until_clear(max_rounds=2)
            completed_runs += 1
            self.log_info(f"协同作战完成第 {idx + 1}/{runs} 场")

        self._set_step("返回大厅")
        return self.back_to_lobby()


class SoloRaidTask(BaseNikkeTask):
    """单人突击每日扫荡任务（闭环状态机版）。"""

    frozen_retry = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "单人突击每日快速战斗"
        self.description = "检测单人突击赛季入口，优先使用“快速战斗”耗尽每日 3 次挑战券；未解锁时自动手动通关并切换可用编队。"
        self.default_config.update({"每日最大扫荡次数": 3})
        self.config.setdefault("每日最大扫荡次数", 3)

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

    def _is_season_ended(self) -> bool:
        """检测单人突击结束横幅或最终排名结算弹窗，若出现则关闭并退出。"""
        if self.find_feature_in_roi("soloraid_event_end") is not None:
            self.log_info("检测到单人突击赛季结束标识，自动退出")
            return True
        if self.has_ocr(
            SOLO_RANKING_RESULT_ROI,
            ["单人突击最终排名", "最终排名", "RAID RESULT"],
            name="soloraid_ranking_result",
        ):
            dx, dy = _box_center(SOLO_RESULT_DISMISS_ROI)
            self.notify_pressed()
            self.click_relative(dx, dy)
            self._wait_step(0.5)
            self.log_info("已关闭单人突击最终排名结算弹窗，返回大厅")
            return True
        return False

    def _is_no_times_or_settling(self) -> bool:
        return self.has_ocr(
            SOLO_NO_TIMES_ROI,
            ["已超过进入次数", "已超过", "进入次数", "最终结算", "目前正在最终"],
            name="soloraid_notimes_check",
        )

    def _handle_enemy_defeated(self) -> bool:
        if not self.has_ocr(
            SOLO_DEFEATED_ROI,
            ["ENEMY", "DEFEATED", "已消灭"],
            name="soloraid_defeated_check",
        ):
            return False
        return self.confirm_click_ocr(
            "确认单人突击已消灭弹窗",
            ["确认"],
            SOLO_DEFEATED_CONFIRM_ROI,
            harmless=True,
            wait_after=0.5,
            name="soloraid_defeated_confirm",
        )

    def _enter_manual_fight_with_team_cycle(self) -> bool:
        """点击“进入战斗”，若提示部队中包含无法选择的妮姬则自动轮换 01..05 编队。"""
        entered = self.confirm_click_ocr(
            "单人突击进入战斗",
            ["进入战斗"],
            SOLO_INTO_FIGHT_ROI,
            harmless=False,
            wait_after=0.8,
            name="soloraid_intofight",
        )
        if not entered:
            entered = self.confirm_click_ocr(
                "单人突击进入战斗(兜底)",
                ["进入战斗"],
                NikkeROI.BATTLE_START_BTN,
                harmless=False,
                wait_after=0.8,
                name="soloraid_intofight_fallback",
            )
        if not entered:
            return False

        if self._is_no_times_or_settling():
            return False

        unavailable = self.has_ocr(
            SOLO_NO_TEAMS_ROI,
            ["部队中包含无法选择的妮姬", "包含无法选择", "编入其他妮姬", "无法选择"],
            name="soloraid_noteams_check",
        )
        if unavailable:
            switched_ok = False
            for team_code in _TEAM_SLOTS:
                if not self.confirm_click_ocr(
                    f"切换单人突击编队 {team_code}",
                    [team_code],
                    SOLO_TEAM_BAR_ROI,
                    harmless=True,
                    wait_after=0.4,
                    name=f"soloraid_team_{team_code}",
                ):
                    continue
                if self.confirm_click_ocr(
                    f"编队 {team_code} 进入战斗",
                    ["进入战斗"],
                    SOLO_INTO_FIGHT_ROI,
                    harmless=False,
                    wait_after=0.8,
                    name="soloraid_intofight_retry",
                ):
                    if not self.has_ocr(
                        SOLO_NO_TEAMS_ROI,
                        ["包含无法选择", "无法选择"],
                        name="soloraid_noteams_recheck",
                    ):
                        switched_ok = True
                        break
            if not switched_ok:
                self.log_info("单人突击暂无可用编队，停止手动挑战")
                return False
        return True

    def _run_manual_challenge(self, idx: int) -> bool:
        """未解锁快速战斗或已停留在挑战页时，手动完成一关以便后续使用快速战斗。"""
        if self.confirm_click_ocr(
            "点击单人突击挑战",
            ["挑战"],
            SOLO_CHALLENGE_BTN_ROI,
            harmless=False,
            wait_after=0.6,
            name="soloraid_challenge_btn",
        ):
            if self._is_no_times_or_settling():
                return False
            if self.has_ocr(
                SOLO_CHALLENGE_COST_ROI,
                ["消耗挑战次数"],
                name="soloraid_cost_times",
            ):
                self.confirm_click_ocr(
                    "确认消耗单人突击挑战次数",
                    ["确认"],
                    SOLO_CHALLENGE_COST_CONFIRM_ROI,
                    harmless=False,
                    wait_after=0.6,
                    name="soloraid_cost_confirm",
                )
        elif not self.has_ocr(
            SOLO_FIGHTPAGE_ROI,
            ["放弃战斗"],
            name="soloraid_fightpage_check",
        ):
            return False

        if not self._enter_manual_fight_with_team_cycle():
            return False

        self.wait_battle_result(
            f"单人突击第 {idx + 1} 场手动挑战结算",
            max_battle_seconds=240.0,
            result_keywords=("点击任意处", "进行下一步", "ESC", "点击画面继续", "确认"),
        )
        self.confirm_click_ocr(
            "确认单人突击结算弹窗",
            ["确认"],
            SOLO_FINISH_CONFIRM_ROI,
            harmless=True,
            wait_after=0.5,
            name="soloraid_finish_comfirm",
        )
        self._handle_enemy_defeated()
        self.dismiss_popups_until_clear(max_rounds=2)
        return True

    def run(self) -> bool:
        self._done_already_note = ""
        self.log_info("开始执行：单人突击每日快速战斗")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过单人突击", overwrite_why=False)
            return False

        self._set_step("进入单人突击")
        entered = self.enter_page(
            "solo_raid",
            lambda: _click_left_banner_with_expand(
                self,
                "lobby_solo_raid_banner",
                ["单人突击", "单人", "突击"],
                SOLO_LEFT_BANNER_ROI,
                SOLO_MORE_EVENT_ROI,
            ),
            target_check=lambda _fr: (
                self.has_ocr(
                    SOLO_TOP_LEFT_ROI,
                    ["单人突击", "突击", "单人"],
                    name="solo_raid_top_check",
                )
                or self.has_ocr(
                    SOLO_QUICK_FIGHT_ROI,
                    ["快速战斗"],
                    name="solo_raid_check",
                )
                or self.has_ocr(
                    SOLO_RANKING_RESULT_ROI,
                    ["单人突击最终排名", "最终排名", "RAID RESULT"],
                    name="solo_raid_end_check",
                )
                or self.find_feature_in_roi("soloraid_event_end") is not None
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入单人突击",
            harmless=True,
        )
        if not entered:
            self.log_info("当前非单人突击开放期，已跳过")
            self._done_already_note = "当前非单人突击开放期，已跳过"
            self.back_to_lobby()
            return True

        if self._is_season_ended():
            self._done_already_note = "单人突击赛季已结束或处于结算期，已跳过"
            return self.back_to_lobby()

        runs = max(1, int(self.config.get("每日最大扫荡次数", 3)))
        completed_runs = 0
        for idx in range(runs):
            self._set_step(f"单人突击扫荡 {idx + 1}/{runs}")
            self.watch_frame(self.capture_frame())
            if self._is_season_ended():
                if completed_runs == 0:
                    self._done_already_note = "单人突击赛季已结束或处于结算期，已跳过"
                break
            self._handle_enemy_defeated()

            if self.confirm_click_ocr(
                "单人突击快速战斗",
                ["快速战斗"],
                SOLO_QUICK_FIGHT_ROI,
                harmless=False,
                wait_after=0.7,
                name="soloraid_quickfight",
            ):
                if self._is_no_times_or_settling():
                    self.log_info("单人突击已超过进入次数或处于最终结算，结束")
                    if completed_runs == 0:
                        self._done_already_note = "单人突击今日次数已用尽或处于结算期，已跳过"
                    break

                if self.has_ocr(
                    SOLO_HAVE_TIMES_ROI,
                    ["剩余次数", "快速战斗"],
                    name="soloraid_havetimes",
                ):
                    mx, my = _box_center(SOLO_MAX_BTN_ROI)
                    for _ in range(2):
                        self.notify_pressed()
                        self.click_relative(mx, my)
                        self._wait_step(0.25)
                    if self.confirm_click_ocr(
                        "单人突击进行快速战斗",
                        ["进行战斗", "确认", "确定"],
                        SOLO_QUICK_CONFIRM_FIGHT_ROI,
                        harmless=False,
                        wait_after=0.8,
                        name="soloraid_intofight2",
                    ):
                        self._set_step(f"单人突击快速战斗 {idx + 1}/{runs}")
                        self.wait_battle_result(
                            f"单人突击快速战斗结算 ({idx + 1}/{runs})",
                            max_battle_seconds=120.0,
                            result_keywords=("点击任意处", "进行下一步", "ESC", "点击画面继续", "确认"),
                        )
                        self.confirm_click_ocr(
                            "确认单人突击快速战斗结算",
                            ["确认"],
                            SOLO_FINISH_CONFIRM_ROI,
                            harmless=True,
                            wait_after=0.5,
                            name="soloraid_finish_comfirm",
                        )
                        self.dismiss_popups_until_clear(max_rounds=2)
                        completed_runs += 1
                        self.log_info(f"单人突击快速战斗完成 ({idx + 1}/{runs})")
                        break
                    break

                if self.has_ocr(
                    NikkeROI.FULL_CENTER,
                    ["快速战斗在通关相应关卡后即可使用", "通关相应关卡", "快速战斗在通关", "即可使用"],
                    name="soloraid_quickfight_no",
                ):
                    self.dismiss_popups_until_clear(max_rounds=1)
                    if not self._run_manual_challenge(idx):
                        break
                    completed_runs += 1
                    continue
                break

            self._set_step(f"单人突击手动挑战 {idx + 1}/{runs}")
            if not self._run_manual_challenge(idx):
                break
            completed_runs += 1

        self._set_step("返回大厅")
        return self.back_to_lobby()


class UnionRaidTask(BaseNikkeTask):
    """联盟突袭 (Beta) 自动出刀任务（闭环状态机版）。"""

    frozen_retry = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "联盟突袭 (Beta)"
        self.description = "进入联盟 -> 联盟突袭，自动领取上轮结算奖励并轮换可用编队完成每日联盟突袭出刀。"
        self.default_config.update({"每日出刀次数": 3})
        self.config.setdefault("每日出刀次数", 3)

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

    def _check_union_unavailable(self) -> bool:
        """检测未开启 / 结算中 / 已结束 / 预计开始等无需出刀的状态。"""
        if self.find_feature_in_roi("lianmengzhannoopen") is not None:
            self.log_info("检测到联盟战未开启模板，跳过")
            return True
        if self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["未开启", "结算中", "最终结算", "结算完毕", "预计开始"],
            name="union_raid_status_check",
        ):
            self.log_info("当前联盟突袭处于未开启/结算期，已跳过")
            return True
        if self.has_ocr(
            UNION_ENDED_ROI,
            ["已结束", "敬请期待"],
            name="union_raid_ended_check",
        ):
            self.log_info("当前赛季联盟突袭已结束，已跳过")
            return True
        return False

    def _claim_union_rewards_if_present(self) -> None:
        if self.has_ocr(UNION_REWARDS_ROI, ["奖励"], name="union_tuxi_rewards"):
            rx, ry = _box_center(UNION_REWARDS_CLAIM_ROI)
            self.notify_pressed()
            self.click_relative(rx, ry)
            self._wait_step(0.5)
            self.confirm_click_ocr(
                "跳过或确认联盟突袭结算奖励",
                ["跳过结算画面", "跳过结算", "确认"],
                UNION_REWARDS_CONFIRM_ROI,
                harmless=True,
                wait_after=0.5,
                name="union_claim_tuxi_rewards",
            )

    def _check_boss_kill_rewards(self) -> bool:
        if self.confirm_click_ocr(
            "领取联盟 Boss 击杀奖励",
            ["确认", "确定", "点击领取", "点击任意", "点击关闭", "继续"],
            NikkeROI.POPUP_CENTER_DIALOG,
            harmless=True,
            wait_after=0.5,
            name="union_boss_claim_rewards",
        ):
            bx, by = _box_center(UNION_BOSS_RECLICK_ROI)
            self.notify_pressed()
            self.click_relative(bx, by)
            self._wait_step(0.6)
            return True
        return False

    def _team_unavailable(self) -> bool:
        return self.has_ocr(
            UNION_CANT_FIGHT_ROI,
            ["无法"],
            name="union_cantfight_upper",
        ) or self.has_ocr(
            UNION_CANT_FIGHT_LOWER_ROI,
            ["无法"],
            name="union_cantfight_lower",
        )

    def _cycle_available_team(self) -> bool:
        for team_code in _UNION_FALLBACK_TEAMS:
            if self.confirm_click_ocr(
                f"切换联盟突袭编队 {team_code}",
                [team_code],
                UNION_TEAM_BAR_ROI,
                harmless=True,
                wait_after=0.4,
                name=f"union_team_{team_code}",
            ):
                if not self._team_unavailable():
                    return True
        return False

    def run(self) -> bool:
        self._done_already_note = ""
        self.log_info("开始执行：联盟突袭 (Beta)")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过联盟突袭", overwrite_why=False)
            return False

        self._set_step("进入联盟界面")
        in_union = self.enter_page(
            "union",
            lambda: (
                self.click_feature_or_ocr(
                    "lobby_union_icon",
                    ["联盟"],
                    UNION_LOBBY_ICON_ROI,
                    wait_after=0.4,
                )
                or self.click_feature_or_ocr(
                    "lobby_union_icon",
                    ["联盟"],
                    NikkeROI.LOBBY_TOP_RIGHT,
                    wait_after=0.4,
                )
            ),
            target_check=lambda _fr: (
                self.has_ocr(UNION_HEADER_ROI, ["联盟"], name="union_header_check")
                or self.has_ocr(
                    NikkeROI.UNION_MENU_AREA,
                    ["联盟突袭", "联盟日志", "成员"],
                    name="union_menu_check",
                )
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入联盟界面",
            harmless=True,
        )
        if not in_union:
            self.log_info("未定位到联盟入口")
            self._preserve_failure_context("未定位到联盟入口或未能进入联盟界面")
            self.back_to_lobby()
            return False

        if self._check_union_unavailable():
            self._done_already_note = "当前联盟突袭未开启或处于结算期，已跳过"
            self._set_step("返回大厅")
            return self.back_to_lobby()

        self._set_step("进入联盟突袭")
        in_raid = self.enter_page(
            "union_raid",
            lambda: (
                self.click_ocr(
                    ["联盟突袭", "突袭"],
                    UNION_RAID_ENTRY_ROI,
                    wait_after=0.6,
                    name="union_raid_entry",
                )
                or self.click_ocr(
                    ["联盟突袭"],
                    NikkeROI.UNION_MENU_AREA,
                    wait_after=0.6,
                    name="union_raid_entry_fallback",
                )
            ),
            target_check=lambda _fr: (
                self.has_ocr(
                    UNION_ENDED_ROI,
                    ["已结束", "敬请期待"],
                    name="union_raid_end_target",
                )
                or self.has_ocr(
                    UNION_REWARDS_ROI,
                    ["奖励"],
                    name="union_raid_rewards_target",
                )
                or self.has_ocr(
                    UNION_FIGHT_BTN_ROI,
                    ["进入战斗", "开始战斗", "挑战"],
                    name="union_raid_fight_target",
                )
                or self.has_ocr(
                    NikkeROI.BATTLE_START_BTN,
                    ["进入战斗", "开始战斗", "挑战"],
                    name="union_raid_check",
                )
                or self.has_ocr(
                    NikkeROI.FULL_CENTER,
                    ["预计开始", "未开启", "结算中", "最终结算", "结算完毕"],
                    name="union_raid_status_target",
                )
            ),
            label="进入联盟突袭",
            harmless=True,
        )
        if not in_raid:
            self.log_info("当前未处于联盟突袭开放期，已跳过")
            self._done_already_note = "当前未处于联盟突袭开放期，已跳过"
            self.back_to_lobby()
            return True

        if self._check_union_unavailable():
            self._done_already_note = "当前联盟突袭未开启或处于结算期，已跳过"
            return self.back_to_lobby()

        self._set_step("领取联盟突袭结算奖励")
        self._claim_union_rewards_if_present()

        runs = max(1, int(self.config.get("每日出刀次数", 3)))
        completed_runs = 0
        boss_cx, boss_cy = _box_center(UNION_BOSS_CLICK_ROI)
        for idx in range(runs):
            self._set_step(f"联盟突袭出刀 {idx + 1}/{runs}")
            self.watch_frame(self.capture_frame())
            if self._check_union_unavailable():
                if completed_runs == 0:
                    self._done_already_note = "当前联盟突袭未开启或处于结算期，已跳过"
                break

            self.notify_pressed()
            self.click_relative(boss_cx, boss_cy)
            self._wait_step(0.6)

            self._check_boss_kill_rewards()
            if self.has_ocr(NikkeROI.FULL_CENTER, ["已超过", "预计开始"], name="union_limit_check"):
                self.log_info("联盟突袭今日出刀次数已用尽或尚未开始，退出")
                if completed_runs == 0:
                    self._done_already_note = "联盟突袭今日出刀次数已用尽或尚未开始，已跳过"
                break

            if self._team_unavailable() and not self._cycle_available_team():
                self.log_info("联盟突袭 02-05 编队均不可出战，结束")
                break

            clicked_fight = self.confirm_click_ocr(
                f"联盟突袭第 {idx + 1} 刀开战",
                ["进入战斗", "开始战斗", "挑战"],
                UNION_FIGHT_BTN_ROI,
                harmless=False,
                wait_after=1.0,
                name="union_fight_btn",
            )
            if not clicked_fight:
                clicked_fight = self.confirm_click_ocr(
                    f"联盟突袭第 {idx + 1} 刀开战(兜底)",
                    ["进入战斗", "开始战斗", "挑战"],
                    NikkeROI.BATTLE_START_BTN,
                    harmless=False,
                    wait_after=1.0,
                    name="union_fight_btn_fallback",
                )
            if not clicked_fight:
                break

            if self.has_ocr(NikkeROI.FULL_CENTER, ["已超过", "预计开始"], name="union_post_limit"):
                self.log_info("联盟突袭已超过挑战次数或未开启，返回大厅")
                if completed_runs == 0:
                    self._done_already_note = "联盟突袭已超过挑战次数或未开启，已跳过"
                break

            if self._team_unavailable():
                if not self._cycle_available_team():
                    break
                if not self.confirm_click_ocr(
                    f"联盟突袭切换编队后第 {idx + 1} 刀开战",
                    ["进入战斗"],
                    UNION_FIGHT_BTN_ROI,
                    harmless=False,
                    wait_after=1.0,
                    name="union_fight_retry",
                ):
                    break

            self._set_step(f"联盟突袭战斗 {idx + 1}/{runs}")
            self.wait_battle_result(
                f"联盟突袭第 {idx + 1} 刀结算",
                max_battle_seconds=200.0,
                result_keywords=("点击任意", "点击任意处", "点击画面继续", "点击继续", "确认"),
            )
            self.confirm_click_ocr(
                "点击任意退出联盟突袭结算",
                ["点击任意", "点击任意处"],
                UNION_FIGHT_FINISH_ROI,
                harmless=True,
                wait_after=0.4,
                name="union_fight_finish",
            )
            self.dismiss_popups_until_clear(max_rounds=2)
            completed_runs += 1
            self.log_info(f"联盟突袭出刀完成 ({idx + 1}/{runs})")

        self._set_step("返回大厅")
        return self.back_to_lobby()
