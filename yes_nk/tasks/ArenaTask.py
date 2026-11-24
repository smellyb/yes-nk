"""方舟竞技场任务（对齐 MaaNikke v2.4.2 特殊竞技场领奖/选战 + 新人竞技场防耗钻闭环）。"""

from __future__ import annotations

from typing import Any, Sequence

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


def _norm_box(x: int, y: int, w: int, h: int) -> NormalizedBox:
    return (x / 1280.0, y / 720.0, (x + w) / 1280.0, (y + h) / 720.0)


# MaaNikke arena.json 1280x720 归一化区域常量
_ARENA_ROOKIE_ENTRY_ROI: NormalizedBox = _norm_box(424, 323, 146, 109)
_ARENA_SPECIAL_ENTRY_ROI: NormalizedBox = _norm_box(633, 328, 108, 96)
_ARENA_SPECIAL_TITLE_ROI: NormalizedBox = _norm_box(580, 74, 131, 63)
# MaaNikke claimspecialarenareward target_offset [13, 54, -24, 7] -> [593, 128, 107, 70]
_ARENA_SPECIAL_REWARD_TRIGGER_BOX: NormalizedBox = _norm_box(593, 128, 107, 70)
_ARENA_SPECIAL_CLAIM_ROI: NormalizedBox = _norm_box(639, 603, 181, 101)
_ARENA_SPECIAL_EXIT_MODAL_BOX: NormalizedBox = _norm_box(921, 490, 209, 127)
_ARENA_ENTER_FIGHT_ROI: NormalizedBox = _norm_box(699, 555, 185, 132)
_ARENA_NOCHANCE_ROI: NormalizedBox = _norm_box(472, 237, 340, 174)
_ARENA_CANCEL_BTN_ROI: NormalizedBox = _norm_box(460, 393, 187, 103)
_ARENA_HAVECHANCE_ROI: NormalizedBox = _norm_box(420, 471, 266, 173)
_ARENA_FAST_TOGGLE_ROI: NormalizedBox = _norm_box(464, 560, 162, 82)
_ARENA_BOTTOM_FIGHT_ROI: NormalizedBox = _norm_box(620, 534, 205, 117)
_ARENA_TOP_LEFT_MODE_ROI: NormalizedBox = _norm_box(8, 2, 95, 48)


class ArenaTask(BaseNikkeTask):
    frozen_retry = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = "竞技场（新人 + 特殊 + 冠军）"
        self.description = (
            "自动收取特殊竞技场累计点数（可选是否参战），"
            "并自动校验快速战斗开关、严格拦截“币不足/消耗资金”弹窗以零耗钻完成新人竞技场挑战。"
        )
        self.default_config.update(
            {
                "收取特殊竞技场累积奖励": True,
                "特殊竞技场只领取奖励": True,
                "执行新人竞技场免费挑战": True,
                "新人竞技场优先对手位(1-3)": 3,
                "新人竞技场最大免费次数": 5,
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

    def _is_season_closed(self) -> bool:
        return (
            self._find_ocr_hit(
                NikkeROI.FULL_CENTER,
                ["赛季已结束", "敬请期待", "下个赛季"],
                name="arena_season_closed",
            )
            is not None
        )

    def _exit_sub_arena(self) -> None:
        """从新人/特殊竞技场返回竞技场大厅。"""
        self.confirm_click_feature_or_ocr(
            "退出当前竞技场",
            "nav_back_btn",
            ["返回"],
            NikkeROI.TOP_LEFT_BACK,
            harmless=True,
            wait_after=0.6,
        )

    def _cancel_if_cost_diamonds(self) -> bool:
        """检测到币不足/通知/消耗资金弹窗时立即点取消并严禁耗钻。"""
        no_chance = self._find_ocr_hit(
            _ARENA_NOCHANCE_ROI,
            ["币不足", "通知", "消耗资金", "珠宝", "钻石"],
            name="arena_no_chance",
        ) or self._find_ocr_hit(
            NikkeROI.POPUP_CENTER_DIALOG,
            ["币不足", "消耗资金", "珠宝", "钻石"],
            name="arena_no_chance_center",
        )
        if no_chance is None:
            return False

        self.log_info("检测到竞技场挑战券不足或耗钻提示，点击取消安全退出")
        cancel_hit = self._find_ocr_hit(
            _ARENA_CANCEL_BTN_ROI,
            ["取消"],
            name="arena_cancel_btn",
        ) or self._find_ocr_hit(
            NikkeROI.POPUP_CENTER_DIALOG,
            ["取消"],
            name="arena_cancel_btn_center",
        )
        if cancel_hit is not None:
            self.notify_pressed()
            self.click_box(cancel_hit)
            self._wait_step(0.5)
        else:
            self.click_ocr(["取消"], _ARENA_CANCEL_BTN_ROI, wait_after=0.5, name="arena_cancel_fallback")
        return True

    def _fight_arena_round(self, arena_label: str, attempt: int, max_runs: int) -> bool:
        """执行单轮竞技场点战 -> 防耗钻拦截 -> 切快速战斗 ON -> 开战 -> 300s 等待结算。"""
        self.watch_frame(self.capture_frame())

        slot_idx = max(1, min(3, int(self.config.get("新人竞技场优先对手位(1-3)", 3)))) - 1
        slot_box = NikkeROI.ARENA_OPPONENT_SLOTS[slot_idx]
        # 保留“免费”安全标识读取作为辅助确认；绝不点击已出现耗钻词条的格子
        if self._find_ocr_hit(slot_box, ["消耗资金", "珠宝", "钻石"], name="arena_slot_guard"):
            self.log_info(f"{arena_label}对手位出现耗钻提示，中止挑战")
            return False
        if self.ocr_in_roi(slot_box, match=["免费"], name="arena_free_check"):
            self.log_info(f"{arena_label}检测到免费挑战标识")

        entered_fight = self.confirm_click_ocr(
            f"{arena_label}选择对手进入战斗",
            ["进入战斗", "开始战斗"],
            _ARENA_ENTER_FIGHT_ROI,
            harmless=False,
            wait_after=0.7,
            name="arena_enter_fight",
        )
        if not entered_fight:
            entered_fight = self.confirm_click_ocr(
                f"{arena_label}备选位进入战斗",
                ["进入战斗", "开始战斗"],
                slot_box,
                harmless=False,
                wait_after=0.7,
                name="arena_enter_fight_slot",
            )
        if not entered_fight:
            self.log_info(f"{arena_label}未检测到“进入战斗”按钮，结束挑战")
            return False

        if self._cancel_if_cost_diamonds():
            return False

        if not self.has_ocr(
            _ARENA_HAVECHANCE_ROI,
            ["变更编队", "快速战斗"],
            name="arena_havechance_check",
        ):
            # 再做一次耗钻弹窗兜底确认，未进入编队页则安全退出
            if self._cancel_if_cost_diamonds():
                return False
            self.log_info(f"{arena_label}未进入编队确认页，结束挑战")
            return False

        # 确保快速战斗开关处于 ON
        off_hit = self._find_ocr_hit(_ARENA_FAST_TOGGLE_ROI, ["OFF"], name="arena_fast_off")
        if off_hit is not None:
            self.log_info(f"{arena_label}快速战斗为 OFF，切换为 ON")
            self.notify_pressed()
            self.click_box(off_hit)
            self._wait_step(0.4)

        if not self.confirm_click_ocr(
            f"{arena_label}第 {attempt + 1} 场确认开战",
            ["进入战斗", "开始战斗"],
            _ARENA_BOTTOM_FIGHT_ROI,
            harmless=False,
            wait_after=1.0,
            name="arena_bottom_fight",
        ):
            return False

        self.wait_battle_result(
            f"{arena_label}第 {attempt + 1} 场结算",
            max_battle_seconds=300.0,
            result_keywords=("点击进行下一步", "点击进行", "点击继续", "点击画面继续", "确认", "返回"),
        )
        self.dismiss_popups_until_clear(max_rounds=2)
        self.log_info(f"{arena_label}第 {attempt + 1}/{max_runs} 场完成")
        return True

    def _run_special_arena(self) -> None:
        in_special = self.enter_page(
            "special_arena",
            lambda: self.click_ocr(
                ["特殊竞技场"],
                _ARENA_SPECIAL_ENTRY_ROI,
                wait_after=0.5,
            )
            or self.click_ocr(["特殊竞技场"], NikkeROI.ARENA_MODE_SELECT, wait_after=0.5),
            target_check=lambda _fr: (
                self.has_ocr(_ARENA_SPECIAL_TITLE_ROI, ["特殊竞技场"], name="special_arena_title")
                or self.has_ocr(
                    _ARENA_TOP_LEFT_MODE_ROI,
                    ["特殊"],
                    name="special_arena_top_check",
                )
                or self.has_ocr(
                    NikkeROI.TOP_LEFT_BACK,
                    ["返回", "特殊竞技场"],
                    name="special_arena_check",
                )
            ),
            label="进入特殊竞技场",
            harmless=True,
        )
        if not in_special:
            return

        if self._is_season_closed():
            self.log_info("特殊竞技场赛季已结束/敬请期待，跳过")
            self._exit_sub_arena()
            return

        # 点击顶部“特殊竞技场”区域打开奖励领取弹窗（对齐 MaaNikke target_offset）
        if self.has_ocr(_ARENA_SPECIAL_TITLE_ROI, ["特殊竞技场"], name="special_arena_title"):
            cx, cy = self._box_center(_ARENA_SPECIAL_REWARD_TRIGGER_BOX)
            self.notify_pressed()
            self.click_relative(cx, cy)
            self._wait_step(0.6)

        claimed = False
        for _ in range(4):
            if self.click_ocr(
                ["领取", "收取", "触碰领取"],
                _ARENA_SPECIAL_CLAIM_ROI,
                wait_after=0.5,
                name="special_arena_claim",
            ):
                claimed = True
                self._timed_sleep(0.3)
            else:
                break

        if not claimed and self.confirm_click_ocr(
            "领取特殊竞技场积分",
            ["领取", "收取", "触碰领取"],
            NikkeROI.FULL_CENTER,
            harmless=True,
            wait_after=0.6,
        ):
            claimed = True

        if claimed:
            self.log_info("已收取特殊竞技场累积积分奖励")
            self.dismiss_popups_until_clear(max_rounds=2)
            # MaaNikke exitclaimspecialarenareward2：点弹窗外安全区/关闭叉收起奖励页
            close_x = self._find_any_popup_close_x()
            if close_x is not None:
                self.notify_pressed()
                self.click_box(close_x)
                self._wait_step(0.4)
            else:
                ex, ey = self._box_center(_ARENA_SPECIAL_EXIT_MODAL_BOX)
                self.notify_pressed()
                self.click_relative(ex, ey)
                self._wait_step(0.4)

        if not self.config.get("特殊竞技场只领取奖励", True):
            for attempt in range(2):
                if not self._fight_arena_round("特殊竞技场", attempt, 2):
                    break

        self._exit_sub_arena()

    def _run_rookie_arena(self) -> None:
        in_rookie = self.enter_page(
            "rookie_arena",
            lambda: self.click_ocr(
                ["新人竞技场"],
                _ARENA_ROOKIE_ENTRY_ROI,
                wait_after=0.5,
            )
            or self.click_ocr(["新人竞技场"], NikkeROI.ARENA_MODE_SELECT, wait_after=0.5),
            target_check=lambda _fr: (
                self.has_ocr(_ARENA_TOP_LEFT_MODE_ROI, ["新人"], name="rookie_arena_top_check")
                or self.has_ocr(
                    NikkeROI.TOP_LEFT_BACK,
                    ["返回", "新人竞技场"],
                    name="rookie_arena_check",
                )
            ),
            label="进入新人竞技场",
            harmless=True,
        )
        if not in_rookie:
            return

        if self._is_season_closed():
            self.log_info("新人竞技场赛季已结束/敬请期待，跳过")
            self._exit_sub_arena()
            return

        max_free = int(self.config.get("新人竞技场最大免费次数", 5))
        for attempt in range(max_free):
            if not self._fight_arena_round("新人竞技场", attempt, max_free):
                break

        self._exit_sub_arena()

    def run(self) -> bool:
        self.log_info("开始执行：竞技场（新人 + 特殊）")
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
                self.find_feature_in_roi("ark_arena_entry", box=NikkeROI.ARK_MODE_GRID)
                is not None
                or self.has_ocr(NikkeROI.ARK_MODE_GRID, ["竞技场"], name="ark_arena_check")
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入方舟",
            harmless=True,
        )
        if not in_ark:
            self.back_to_lobby()
            return False

        in_arena = self.enter_page(
            "arena",
            lambda: self.click_feature_or_ocr(
                "ark_arena_entry",
                ["竞技场"],
                NikkeROI.ARK_MODE_GRID,
                wait_after=0.4,
            ),
            target_check=lambda _fr: self.has_ocr(
                NikkeROI.ARENA_MODE_SELECT,
                ["新人竞技场", "特殊竞技场", "冠军竞技场"],
                name="arena_select_check",
            ),
            label="进入竞技场大厅",
            harmless=True,
        )
        if not in_arena:
            self.back_to_lobby()
            return False

        if self.config.get("收取特殊竞技场累积奖励", True):
            self._run_special_arena()

        if self.config.get("执行新人竞技场免费挑战", True):
            self._run_rookie_arena()

        return self.back_to_lobby()
