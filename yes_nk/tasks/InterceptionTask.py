"""方舟拦截战自动挑战与快速战斗任务（对齐 MaaNikke v2.4.2 异常/特殊拦截战闭环）。"""

from __future__ import annotations

import datetime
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
_INTERCEPTION_QUICK_BTN_ROI: NormalizedBox = _norm_box(642, 582, 193, 55)
_INTERCEPTION_FIGHTING_ROI: NormalizedBox = _norm_box(0, 0, 93, 58)
_INTERCEPTION_AUTO_ROI: NormalizedBox = _norm_box(3, 4, 96, 67)
_INTERCEPTION_PAUSE_ROI: NormalizedBox = _norm_box(556, 30, 163, 88)

_VALID_ANOMALY_BOSSES = ("克拉肯", "镜像容器", "茵迪维利亚", "过激派", "死神")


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

    def _wait_battle_finish(self, max_battle_seconds: float = 180.0) -> bool:
        """等待拦截战战斗结束，期间持续识别 fighting_flag/AUTO 与暂停弹窗关闭。"""
        self._last_step_label = "等待拦截战战斗结束"
        waiter = ProgressWait(
            self._now(),
            stuck=STUCK_SECONDS,
            cap=max(STUCK_SECONDS, float(max_battle_seconds)),
            popups=False,
        )
        result_keywords = ("点击任意处", "点击画面继续", "点击继续", "返回", "确认")
        while True:
            frame = self.watch_frame(self.capture_frame())

            result_hits = self.ocr_in_roi(
                NikkeROI.FULL_CENTER,
                match=list(result_keywords),
                name="interception_battle_end",
            )
            if result_hits:
                self.notify_pressed()
                self.click_box(result_hits[0])
                self._timed_sleep(0.5)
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
        target_mode = str(self.config.get("目标拦截模式", "异常拦截战"))
        is_special = "特殊" in target_mode

        if not self.confirm_click_ocr(
            "选择拦截模式",
            [target_mode, "异常拦截战", "特殊拦截战"],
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

        if not self.ensure_in_lobby():
            return False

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
            self.back_to_lobby()
            return False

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
            self.back_to_lobby()
            return False

        self._select_mode_and_enter_boss()

        max_runs = int(self.config.get("每日最大挑战次数", 3))
        done = 0

        for _ in range(max_runs + 2):
            if done >= max_runs:
                break
            self.watch_frame(self.capture_frame())

            if self._find_ocr_hit(
                NikkeROI.FULL_CENTER,
                ["已超出进入次数", "已超出"],
                name="interception_no_chance",
            ):
                self.log_info("检测到“已超出进入次数”，结束拦截战")
                break

            need_manual_first = (
                self._find_ocr_hit(
                    NikkeROI.FULL_CENTER,
                    ["每日至少", "游玩1次后"],
                    name="interception_cannot_quick",
                )
                is not None
            )

            if (
                not need_manual_first
                and self.config.get("优先快速战斗", True)
                and (
                    self.confirm_click_ocr(
                        "拦截战快速战斗",
                        ["快速战斗"],
                        _INTERCEPTION_QUICK_BTN_ROI,
                        harmless=False,
                        wait_after=0.7,
                        name="interception_quick",
                    )
                    or self.confirm_click_ocr(
                        "拦截战快速战斗(通用区域)",
                        ["快速战斗"],
                        NikkeROI.BATTLE_START_BTN,
                        harmless=False,
                        wait_after=0.7,
                        name="interception_quick_fallback",
                    )
                )
            ):
                if self._find_ocr_hit(
                    NikkeROI.FULL_CENTER,
                    ["已超出进入次数", "已超出"],
                    name="interception_no_chance_after",
                ):
                    self.log_info("已超出进入次数，结束拦截战")
                    break

                if self._find_ocr_hit(
                    NikkeROI.FULL_CENTER,
                    ["每日至少", "游玩1次后"],
                    name="interception_cannot_quick_after",
                ):
                    self.log_info("今日需先完成 1 次常规战斗解锁快速战斗")
                    self.dismiss_popups_until_clear(max_rounds=1)
                    need_manual_first = True
                else:
                    self.confirm_click_ocr(
                        "确认拦截快速战斗结算",
                        ["点击任意处", "确认", "确定", "点击继续"],
                        NikkeROI.FULL_CENTER,
                        harmless=False,
                        wait_after=0.6,
                    )
                    self.dismiss_popups_until_clear(max_rounds=2)
                    done += 1
                    self.log_info(f"拦截战快速战斗完成 ({done}/{max_runs})")
                    continue

            if self.confirm_click_ocr(
                "进入拦截战斗",
                ["进入战斗", "开始战斗"],
                NikkeROI.BATTLE_START_BTN,
                harmless=False,
                wait_after=1.0,
                name="interception_battle",
            ):
                self._wait_battle_finish()
                self.dismiss_popups_until_clear(max_rounds=2)
                done += 1
                self.log_info(f"拦截战常规战斗完成 ({done}/{max_runs})")
            else:
                self.log_info("未检测到剩余拦截战次数或可开战按钮，结束挑战")
                break

        return self.back_to_lobby()
