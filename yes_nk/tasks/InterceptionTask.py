"""方舟拦截战自动挑战与快速战斗任务（对齐 MaaNikke v2.4.2 异常/特殊拦截战闭环）。"""

from __future__ import annotations

import datetime
import re
from typing import Any, Sequence

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
from yes_nk.utils.wait_limits import STUCK_SECONDS, ProgressWait


def _norm_box(x: int, y: int, w: int, h: int) -> NormalizedBox:
    return (x / 1280.0, y / 720.0, (x + w) / 1280.0, (y + h) / 720.0)


# MaaNikke interception.json 1280x720 归一化区域常量
_INTERCEPTION_ANOMALY_TAB_BOX: NormalizedBox = _norm_box(765, 628, 48, 51)
_INTERCEPTION_SPECIAL_TAB_BOX: NormalizedBox = _norm_box(684, 626, 53, 52)
_INTERCEPTION_CHANGE_BOSS_BOX: NormalizedBox = _norm_box(728, 259, 66, 69)
_INTERCEPTION_BOSS_NAME_ROI: NormalizedBox = _norm_box(562, 489, 155, 74)
_INTERCEPTION_ANOMALY_ENTER_BOX: NormalizedBox = _norm_box(575, 570, 128, 36)
_INTERCEPTION_BASIC_TARGET_BOX: NormalizedBox = _norm_box(571, 477, 232, 114)
# 实机 1600x900 上“▶▶ 每周快速战斗”位于 (0.506..0.650, 0.831..0.880)
_INTERCEPTION_QUICK_BTN_ROI: NormalizedBox = (0.48, 0.77, 0.68, 0.90)
_INTERCEPTION_FIGHTING_ROI: NormalizedBox = _norm_box(0, 0, 93, 58)
_INTERCEPTION_AUTO_ROI: NormalizedBox = _norm_box(3, 4, 96, 67)
_INTERCEPTION_PAUSE_ROI: NormalizedBox = _norm_box(556, 30, 163, 88)
_INTERCEPTION_RESULT_ROI: NormalizedBox = (0.10, 0.12, 0.90, 0.96)
_INTERCEPTION_CONFIRM_ROI: NormalizedBox = (0.35, 0.45, 0.65, 0.90)

_VALID_ANOMALY_BOSSES = ("克拉肯", "镜像容器", "茵迪维利亚", "过激派", "死神")
_QUICK_BATTLE_KEYWORDS = ("每周快速战斗", "本周快速战斗", "快速战斗")
_CANNOT_QUICK_KEYWORDS = ("每日至少", "每周至少", "本周至少", "游玩1次后", "达成1阶段", "达成阶段1")
_RESULT_DISMISS_KEYWORDS = (
    "点击任意处进行下一步",
    "点击任意处",
    "点击画面继续",
    "点击继续",
    "点击空白处",
    "返回",
    "确认",
)


class InterceptionTask(BaseNikkeTask):
    frozen_retry = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = "拦截战挑战与快速扫荡"
        self.description = (
            "进入方舟拦截战，按配置切换异常/特殊拦截战并轮换匹配目标 Boss，"
            "优先执行快速战斗，未解锁今日快速战斗时自动完成首战后再扫荡。"
        )
        self.default_config.update(
            {
                "目标拦截模式": "异常拦截战",
                "特殊拦截战Boss": "克拉肯",
                "是否周一手操boss战": False,
                "每日最大挑战次数": 3,
                "优先快速战斗": True,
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

    @staticmethod
    def _box_center(box: NormalizedBox) -> tuple[float, float]:
        return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)

    def _click_norm_box(self, box: NormalizedBox, wait_after: float = 0.5) -> None:
        cx, cy = self._box_center(box)
        self.notify_pressed()
        self.click_relative(cx, cy)
        if wait_after > 0:
            self._wait_step(wait_after)

    def _is_button_lit(self, hit: Any, frame: Any = None) -> bool:
        """判断拦截战按钮是否处于亮起可点击状态（橙/红高亮 vs 次数耗尽/未解锁灰暗）。"""
        target_frame = frame if frame is not None else self._peek_latest_frame()
        shape = getattr(target_frame, "shape", None)
        if target_frame is None or shape is None or len(shape) < 3:
            return True
        bx = getattr(hit, "x", None)
        by = getattr(hit, "y", None)
        bw = getattr(hit, "width", None)
        bh = getattr(hit, "height", None)
        if not all(isinstance(v, (int, float)) for v in (bx, by, bw, bh)):
            return True
        if int(bw) <= 0 or int(bh) <= 0:
            return True
        try:
            import numpy as np

            img_h, img_w = int(shape[0]), int(shape[1])
            pad_x = max(8, int(round(img_w * 0.015)))
            pad_y = max(6, int(round(img_h * 0.008)))
            x1 = max(0, int(round(float(bx))) - pad_x)
            y1 = max(0, int(round(float(by))) - pad_y)
            x2 = min(img_w, int(round(float(bx) + float(bw))) + pad_x)
            y2 = min(img_h, int(round(float(by) + float(bh))) + pad_y)
            patch = target_frame[y1:y2, x1:x2]
            if getattr(patch, "size", 0) <= 0:
                return True
            b = patch[:, :, 0].astype(np.int16)
            g = patch[:, :, 1].astype(np.int16)
            r = patch[:, :, 2].astype(np.int16)
            max_ch = np.maximum(np.maximum(b, g), r)
            min_ch = np.minimum(np.minimum(b, g), r)
            colorful = (max_ch - min_ch >= 45) & (max_ch >= 135)
            return float(colorful.mean()) >= 0.15 and float(max_ch.mean()) >= 115.0
        except Exception:
            return True

    def _is_quick_battle_lit(self, hit: Any, frame: Any = None) -> bool:
        """判断“每周快速战斗”按钮是否处于亮起可点击状态（橙色高亮 vs 未解锁灰暗）。"""
        return self._is_button_lit(hit, frame=frame)

    def _has_zero_remaining_chances(self) -> bool:
        """检测拦截战界面是否已显示“已超出进入次数”或“剩余拦截次数 0/3”。"""
        hits = self.ocr_in_roi(_INTERCEPTION_RESULT_ROI, name="interception_no_chance")
        if not hits:
            return False
        joined = " ".join(str(getattr(h, "name", h) or "") for h in hits)
        if any(kw in joined for kw in ("已超出进入次数", "已超出")):
            return True
        compact = re.sub(r"\s+", "", joined)
        return bool(re.search(r"(?:剩余拦截次数|剩余次数|拦截次数)0/\d+", compact))

    def _wait_back_to_interception_menu(self, max_wait_seconds: float = 25.0) -> None:
        """战斗或扫荡点击结算后，等 LOADING 过场彻底结束再检查剩余次数，避免加载帧误判退出。"""
        if self._peek_latest_frame() is None:
            return
        waiter = ProgressWait(
            self._now(),
            stuck=STUCK_SECONDS,
            cap=max(STUCK_SECONDS, float(max_wait_seconds)),
            popups=False,
        )
        while True:
            frame = self.watch_frame(self.capture_frame())
            if self._has_zero_remaining_chances():
                return
            if (
                self.ocr_in_roi(_INTERCEPTION_QUICK_BTN_ROI, match=list(_QUICK_BATTLE_KEYWORDS), name="interception_quick")
                or self.ocr_in_roi(NikkeROI.BATTLE_START_BTN, match=["进入战斗", "开始战斗"], name="interception_battle")
                or self.has_ocr(NikkeROI.INTERCEPTION_BOSS_AREA, ["挑战"], name="interception_boss_challenge_peek")
            ):
                self.notify_progress()
                return
            if waiter.over(frame, self._now(), loading=self.is_loading_screen(frame)):
                return
            self._timed_sleep(0.5)

    def _try_click_lit_quick_battle(self) -> tuple[bool, bool]:
        """检测并点击已亮起的“每周/本周快速战斗”按钮，返回 (是否命中快速战斗文本, 是否已亮起并点击)。"""
        hits = self.ocr_in_roi(
            _INTERCEPTION_QUICK_BTN_ROI,
            match=list(_QUICK_BATTLE_KEYWORDS),
            name="interception_quick",
        )
        if not hits:
            hits = self.ocr_in_roi(
                NikkeROI.BATTLE_START_BTN,
                match=list(_QUICK_BATTLE_KEYWORDS),
                name="interception_quick_fallback",
            )
        if not hits:
            return False, False
        hit = hits[0]
        if not self._is_quick_battle_lit(hit):
            self.log_info("检测到“每周快速战斗”按钮尚未亮起（本周首战未完成或灰暗不可点），转入常规战斗")
            return True, False
        self.notify_pressed()
        self.click_box(hit)
        self._wait_step(0.7)
        self.notify_progress()
        return True, True

    def _wait_battle_finish(self, max_battle_seconds: float = 480.0) -> bool:
        """等待拦截战战斗结束，期间持续识别 fighting_flag/AUTO 与暂停弹窗关闭。"""
        self._last_step_label = "等待拦截战战斗结束"
        self._set_step("等待拦截战战斗结算")
        waiter = ProgressWait(
            self._now(),
            stuck=STUCK_SECONDS,
            cap=max(STUCK_SECONDS, float(max_battle_seconds)),
            popups=False,
        )
        while True:
            frame = self.watch_frame(self.capture_frame())

            result_hits = self.ocr_in_roi(
                _INTERCEPTION_RESULT_ROI,
                match=list(_RESULT_DISMISS_KEYWORDS),
                name="interception_battle_end",
            )
            if result_hits:
                self.notify_pressed()
                self.click_box(result_hits[0])
                self._timed_sleep(0.8)
                if self.ocr_in_roi(
                    _INTERCEPTION_RESULT_ROI,
                    match=list(_RESULT_DISMISS_KEYWORDS),
                    name="interception_battle_end_extra",
                ):
                    self.click_relative(0.50, 0.88)
                    self._timed_sleep(0.6)
                self.dismiss_transient_popups(max_rounds=2)
                self.notify_progress()
                return True

            if self._find_ocr_hit(_INTERCEPTION_PAUSE_ROI, ["暂停"], name="interception_pause_check"):
                close_x = self._find_any_popup_close_x(frame=frame)
                if close_x is not None:
                    self.notify_pressed()
                    self.click_box(close_x)
                    self._timed_sleep(0.4)
                else:
                    self.click_ocr(["关闭", "继续"], NikkeROI.POPUP_TOP_RIGHT_CLOSE, wait_after=0.4)

            in_combat = (
                self.find_feature_in_roi("fighting_flag", box=_INTERCEPTION_FIGHTING_ROI) is not None
                or self._find_ocr_hit(_INTERCEPTION_AUTO_ROI, ["AUTO"], name="interception_auto_check")
                is not None
            )
            if in_combat:
                self.notify_progress()

            if waiter.over(frame, self._now(), loading=in_combat or self.is_loading_screen(frame)):
                self._why = "等待拦截战战斗结束超时"
                return False
            self._timed_sleep(0.5)

    def _select_mode_and_enter_boss(self) -> None:
        self._set_step("选择拦截模式与目标Boss")
        target_mode = str(self.config.get("目标拦截模式", "异常拦截战"))
        is_special = "特殊" in target_mode

        mode_keywords = (
            [target_mode, "特殊拦截战", "拦截战", "异常个体拦截战", "异常拦截战"]
            if is_special
            else [target_mode, "异常个体拦截战", "异常拦截战", "特殊拦截战"]
        )
        if not self.confirm_click_ocr(
            "选择拦截模式",
            mode_keywords,
            NikkeROI.INTERCEPTION_BOSS_AREA,
            harmless=True,
            wait_after=0.5,
        ):
            tab_box = _INTERCEPTION_SPECIAL_TAB_BOX if is_special else _INTERCEPTION_ANOMALY_TAB_BOX
            self._click_norm_box(tab_box, wait_after=0.8)

        if is_special:
            if not self.confirm_click_ocr(
                "进入特殊拦截 Boss 准备页",
                ["挑战", "进入"],
                NikkeROI.INTERCEPTION_BOSS_AREA,
                harmless=True,
                wait_after=0.6,
            ):
                self._click_norm_box(_INTERCEPTION_BASIC_TARGET_BOX, wait_after=0.6)
            return

        boss = str(
            self.config.get("特殊拦截战Boss")
            or self.config.get("特殊拦截战boss")
            or "克拉肯"
        ).strip()
        if boss not in _VALID_ANOMALY_BOSSES:
            boss = "克拉肯"

        for _ in range(6):
            if self.has_ocr(_INTERCEPTION_BOSS_NAME_ROI, [boss], name="interception_boss_check"):
                break
            self.log_info(f"当前异常拦截 Boss 非“{boss}”，点击切换")
            self._click_norm_box(_INTERCEPTION_CHANGE_BOSS_BOX, wait_after=0.7)

        self._click_norm_box(_INTERCEPTION_ANOMALY_ENTER_BOX, wait_after=0.6)
        self.confirm_click_ocr(
            "进入异常拦截 Boss 准备页",
            ["挑战", "进入"],
            NikkeROI.INTERCEPTION_BOSS_AREA,
            harmless=True,
            wait_after=0.5,
        )

    def run(self) -> bool:
        self.log_info("开始执行：拦截战挑战与快速扫荡")
        manual_monday = bool(
            self.config.get("是否周一手操boss战", False)
            or self.config.get("仅周一自动手打(其余日跳过)", False)
        )
        if manual_monday and datetime.date.today().weekday() == 0:
            self.log_info("今日为周一且已开启“是否周一手操boss战”，跳过拦截战")
            return True

        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过拦截战", overwrite_why=False)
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
                self.find_feature_in_roi("ark_interception_entry", box=NikkeROI.ARK_MODE_GRID)
                is not None
                or self.has_ocr(NikkeROI.ARK_MODE_GRID, ["拦截战", "模拟室"], name="ark_grid_check")
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入方舟",
            harmless=True,
        )
        if not in_ark:
            self._preserve_failure_context("未能进入方舟界面")
            self.back_to_lobby()
            return False

        self._set_step("进入拦截战")
        in_interception = self.enter_page(
            "interception",
            lambda: self.click_feature_or_ocr(
                "ark_interception_entry",
                ["拦截战"],
                NikkeROI.ARK_MODE_GRID,
                wait_after=0.4,
            ),
            target_check=lambda _fr: self.has_ocr(
                NikkeROI.FULL_CENTER,
                ["剩余拦截次数", "剩余拦截", "拦截次数", "异常拦截战", "特殊拦截战", "挑战", "进入"],
                name="interception_page_check",
            ),
            label="进入拦截战",
            harmless=True,
        )
        if not in_interception:
            self._preserve_failure_context("未能进入拦截战界面")
            self.back_to_lobby()
            return False

        self._select_mode_and_enter_boss()

        max_runs = int(self.config.get("每日最大挑战次数", 3))
        done = 0

        for loop_idx in range(max_runs + 2):
            if done >= max_runs:
                break
            if loop_idx > 0:
                self._wait_back_to_interception_menu()
            self.watch_frame(self.capture_frame())

            # 若单场结束后退回至 Boss 轮播列表页（可见“挑战”但无“进入战斗”），重新点开 Boss 挑战弹窗
            if (
                self.has_ocr(NikkeROI.INTERCEPTION_BOSS_AREA, ["挑战"], name="interception_boss_challenge_peek")
                and not self.has_ocr(NikkeROI.BATTLE_START_BTN, ["进入战斗", "开始战斗"], name="interception_battle_peek")
                and not self.has_ocr(_INTERCEPTION_QUICK_BTN_ROI, list(_QUICK_BATTLE_KEYWORDS), name="interception_quick_peek")
            ):
                if not self.confirm_click_ocr(
                    "重新打开拦截 Boss 准备页",
                    ["挑战"],
                    NikkeROI.INTERCEPTION_BOSS_AREA,
                    harmless=True,
                    wait_after=0.6,
                    name="interception_reenter_boss",
                ):
                    self._click_norm_box(_INTERCEPTION_ANOMALY_ENTER_BOX, wait_after=0.6)

            if self._has_zero_remaining_chances():
                self.log_info("检测到剩余拦截次数为 0 或已超出进入次数，结束拦截战")
                break

            need_manual_first = (
                self._find_ocr_hit(
                    _INTERCEPTION_RESULT_ROI,
                    _CANNOT_QUICK_KEYWORDS,
                    name="interception_cannot_quick",
                )
                is not None
            )

            quick_clicked = False
            if not need_manual_first and self.config.get("优先快速战斗", True):
                _seen_quick, quick_clicked = self._try_click_lit_quick_battle()

            if quick_clicked:
                if self._find_ocr_hit(
                    _INTERCEPTION_RESULT_ROI,
                    ["已超出进入次数", "已超出"],
                    name="interception_no_chance_after",
                ):
                    self.log_info("已超出进入次数，结束拦截战")
                    break

                if self._find_ocr_hit(
                    _INTERCEPTION_RESULT_ROI,
                    _CANNOT_QUICK_KEYWORDS,
                    name="interception_cannot_quick_after",
                ):
                    self.log_info("本周/今日需先完成 1 次常规战斗解锁快速战斗")
                    self.dismiss_transient_popups(max_rounds=1)
                    need_manual_first = True
                else:
                    self._set_step(f"拦截战快速扫荡 {done + 1}/{max_runs}")
                    self.confirm_click_ocr(
                        "确认拦截快速战斗弹窗",
                        ["确认", "确定"],
                        _INTERCEPTION_CONFIRM_ROI,
                        harmless=False,
                        wait_after=0.6,
                        name="interception_quick_confirm",
                    )
                    for _ in range(5):
                        if self.confirm_click_ocr(
                            "确认拦截快速战斗结算",
                            ["点击任意处进行下一步", "点击任意处", "点击领取奖励", "点击空白处", "确认", "确定", "点击继续", "返回"],
                            _INTERCEPTION_RESULT_ROI,
                            harmless=False,
                            wait_after=0.6,
                        ):
                            break
                        self._timed_sleep(0.4)
                    self.dismiss_transient_popups(max_rounds=2)
                    done += 1
                    self.log_info(f"拦截战快速战斗完成 ({done}/{max_runs})")
                    continue

            battle_hits = self.ocr_in_roi(
                NikkeROI.BATTLE_START_BTN,
                match=["进入战斗", "开始战斗"],
                name="interception_battle",
            )
            if battle_hits:
                battle_hit = battle_hits[0]
                if not self._is_button_lit(battle_hit):
                    self.log_info("检测到“进入战斗”按钮呈灰暗不可点击状态（今日次数已用尽），结束拦截战")
                    break
                if self.confirm_click_ocr(
                    "进入拦截战斗",
                    ["进入战斗", "开始战斗"],
                    NikkeROI.BATTLE_START_BTN,
                    harmless=False,
                    wait_after=1.0,
                    name="interception_battle",
                ):
                    self._set_step(f"拦截战常规挑战 {done + 1}/{max_runs}")
                    if not self._wait_battle_finish():
                        self.log_info("等待拦截战战斗结束超时，安全退出当前战斗并归位大厅")
                        self._preserve_failure_context("等待拦截战战斗结束超时", overwrite_why=False)
                        self.back_to_lobby()
                        return False
                    self.dismiss_transient_popups(max_rounds=2)
                    done += 1
                    self.log_info(f"拦截战常规战斗完成 ({done}/{max_runs})")
                    continue

            self.log_info("未检测到剩余拦截战次数或可开战按钮，结束挑战")
            break

        self._set_step("返回大厅")
        return self.back_to_lobby()
