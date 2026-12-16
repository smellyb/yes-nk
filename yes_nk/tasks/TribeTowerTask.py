"""方舟无限之塔（主塔与四大企业塔）每日推进任务（对齐 MaaNikke v2.4.2 闭环版）。"""

from __future__ import annotations

from typing import Any, Sequence

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
from yes_nk.utils.wait_limits import STUCK_SECONDS, ProgressWait


def _norm_box(x: int, y: int, w: int, h: int) -> NormalizedBox:
    return (x / 1280.0, y / 720.0, (x + w) / 1280.0, (y + h) / 720.0)


# MaaNikke climbtower.json 1280x720 归一化区域常量
_TOWER_OPEN_STATUS_ROI: NormalizedBox = _norm_box(455, 341, 371, 97)
_TOWER_UNLIMIT_ENTRY_ROI: NormalizedBox = _norm_box(699, 219, 121, 130)
_TOWER_UNLIMIT_VERIFY_ROI: NormalizedBox = _norm_box(534, 572, 209, 95)
_TOWER_UNLIMIT_NODE_BOX: NormalizedBox = _norm_box(604, 263, 71, 76)
_TOWER_COP_CARDS: dict[str, tuple[tuple[str, ...], NormalizedBox]] = {
    "朝圣者": (("朝圣者", "超标准"), _norm_box(745, 441, 76, 176)),
    "超标准": (("朝圣者", "超标准"), _norm_box(745, 441, 76, 176)),
    "泰特拉": (("泰特拉",), _norm_box(653, 460, 68, 142)),
    "米西利斯": (("米西利斯",), _norm_box(558, 445, 73, 157)),
    "极乐净土": (("极乐净土",), _norm_box(463, 420, 70, 195)),
}
_TOWER_CLEAR_LINEUP_ROI: NormalizedBox = _norm_box(698, 309, 125, 33)
_TOWER_CLOSE_STAGE_MODAL_BOX: NormalizedBox = _norm_box(940, 242, 121, 103)
_TOWER_REMAINING_ROI: NormalizedBox = _norm_box(483, 488, 319, 211)
_TOWER_CLOSE_COP_PAGE_BOX: NormalizedBox = _norm_box(883, 212, 133, 84)
_TOWER_INTO_FIGHT_ROI: NormalizedBox = _norm_box(661, 632, 193, 74)
_TOWER_FIGHTING_ROI: NormalizedBox = _norm_box(0, 0, 93, 58)
_TOWER_DEFEAT_ROI: NormalizedBox = _norm_box(461, 198, 358, 122)
_TOWER_FAILED_BACK_ROI: NormalizedBox = _norm_box(8, 605, 159, 109)
_TOWER_NO_CHANCE_ROI: NormalizedBox = _norm_box(484, 324, 311, 71)
_TOWER_FLASHSALE_ROI: NormalizedBox = _norm_box(328, 22, 584, 682)
_TOWER_SELECT_PAGE_ROI: NormalizedBox = (0.34, 0.14, 0.66, 0.89)
_TOWER_COP_COLUMN_XS: dict[str, tuple[float, float]] = {
    "极乐净土": (0.355, 0.427),
    "米西利斯": (0.427, 0.499),
    "泰特拉": (0.499, 0.571),
    "朝圣者": (0.571, 0.644),
    "超标准": (0.571, 0.644),
}


class TribeTowerTask(BaseNikkeTask):
    frozen_retry = False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = "无限之塔（企业塔每日推进）"
        self.description = (
            "支持分别开关无限之塔与四大企业塔（优先级：朝圣者/超标准 > 泰特拉 > 米西利斯 > 极乐净土），"
            "自动跳过未开放企业塔、处理战败/次数限制及菲比限时礼包弹窗。"
        )
        self.default_config.update(
            {
                "挑战无限之塔": True,
                "无限之塔爬塔次数": 1,
                "挑战企业塔": True,
                "打满企业塔(每日3次)": False,
                "目标企业塔顺序": "朝圣者,泰特拉,米西利斯,极乐净土",
                "单塔最大尝试次数": 3,
                "战败 1 次即切换下一座塔": True,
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

    def _has_real_frame(self) -> bool:
        frame = self._peek_latest_frame()
        try:
            import numpy as _np

            return (
                isinstance(frame, _np.ndarray)
                and frame.ndim >= 3
                and frame.shape[0] >= 200
                and frame.shape[1] >= 300
                and float(frame.std()) >= 5.0
            )
        except Exception:
            return False

    def _is_tower_select_screen(self) -> bool:
        return self.has_ocr(
            _TOWER_SELECT_PAGE_ROI,
            ["可选择任意一座塔进入", "正常开启", "目前无法进入"],
            name="tower_select_screen_check",
        )

    def _is_corporate_column_closed(self, tower_name: str) -> bool:
        if not self._has_real_frame():
            return False
        col = _TOWER_COP_COLUMN_XS.get(tower_name)
        if col is None:
            return False
        x1, x2 = col
        closed_tokens = ("关闭", "目前无法进入", "未开启", "0/3")
        if self._find_ocr_hit((x1, 0.51, x2, 0.58), closed_tokens, name="tower_col_header_closed"):
            return True
        if self._find_ocr_hit((x1, 0.81, x2, 0.89), closed_tokens, name="tower_col_footer_closed"):
            return True
        return False

    def _click_norm_box(self, box: NormalizedBox, wait_after: float = 0.5) -> None:
        cx, cy = self._box_center(box)
        self.notify_pressed()
        self.click_relative(cx, cy)
        if wait_after > 0:
            self._wait_step(wait_after)

    def _dismiss_flash_sale(self) -> bool:
        """处理爬塔过程中弹出的菲比限时礼包 (feibifalshsale)。"""
        if (
            self._find_ocr_hit(
                _TOWER_FLASHSALE_ROI,
                ["同时出现的礼包", "SALE", "选择一个购买"],
                name="tower_flashsale",
            )
            is None
        ):
            return False

        self.log_info("检测到爬塔限时礼包弹窗，自动关闭")
        close_hit = self._find_ocr_hit(
            _TOWER_FLASHSALE_ROI,
            ["点击关闭", "关闭画面", "关闭"],
            name="tower_flashsale_close",
        )
        if close_hit is not None:
            self.notify_pressed()
            self.click_box(close_hit)
            self._wait_step(0.5)
        else:
            self.dismiss_popups_until_clear(max_rounds=1)

        confirm_hit = self._find_ocr_hit(
            NikkeROI.POPUP_CENTER_DIALOG,
            ["确认", "确定"],
            name="tower_flashsale_confirm",
        )
        if confirm_hit is not None:
            self.notify_pressed()
            self.click_box(confirm_hit)
            self._wait_step(0.5)
        return True

    def _wait_tower_battle(self, label: str, max_battle_seconds: float = 300.0) -> tuple[bool, bool]:
        """闭环等待爬塔战斗结束 (timeout=300s)，处理 fighting_flag、继续游戏、战败返回与点击任意处。"""
        self._last_step_label = label
        waiter = ProgressWait(
            self._now(),
            stuck=STUCK_SECONDS,
            cap=max(STUCK_SECONDS, float(max_battle_seconds)),
            popups=False,
        )
        result_keywords = ("点击任意处", "下一关", "点击继续", "点击画面继续")
        defeat_keywords = ("战斗失败", "战败", "逾时", "OPERATIONFAILED", "FAILED", "DEFEAT")

        while True:
            frame = self.watch_frame(self.capture_frame())

            defeat_hit = self._find_ocr_hit(
                _TOWER_DEFEAT_ROI,
                defeat_keywords,
                name="tower_defeat_check",
            )
            if defeat_hit is None:
                defeat_matches = self.ocr_in_roi(
                    NikkeROI.BATTLE_RESULT_AREA,
                    match=list(defeat_keywords),
                    name="battle_defeat_check",
                )
                if defeat_matches:
                    defeat_hit = defeat_matches[0]

            if defeat_hit is not None:
                self.log_info(f"{label} 检测到战败/超时")
                if not self.click_ocr(
                    ["ESC", "返回"],
                    _TOWER_FAILED_BACK_ROI,
                    wait_after=0.6,
                    name="tower_failed_back",
                ):
                    self.click_feature_or_ocr(
                        "nav_back_btn",
                        ["返回", "ESC"],
                        NikkeROI.TOP_LEFT_BACK,
                        wait_after=0.6,
                    )
                self.notify_progress()
                return True, True

            result_hits = self.ocr_in_roi(
                NikkeROI.FULL_CENTER,
                match=list(result_keywords),
                name="tower_battle_result",
            )
            if result_hits:
                self.notify_pressed()
                self.click_box(result_hits[0])
                self._timed_sleep(0.5)
                self.notify_progress()
                return True, False

            cont_hit = self._find_ocr_hit(
                NikkeROI.FULL_CENTER,
                ["继续游戏"],
                name="tower_continue_game",
            )
            if cont_hit is not None:
                self.notify_pressed()
                self.click_box(cont_hit)
                self._timed_sleep(0.4)
                self.notify_progress()

            in_combat = self.find_feature_in_roi("fighting_flag", box=_TOWER_FIGHTING_ROI) is not None
            if in_combat:
                self.notify_progress()

            if waiter.over(frame, self._now(), loading=in_combat or self.is_loading_screen(frame)):
                self._why = f"{label}：等待爬塔战斗超时"
                return False, False
            self._timed_sleep(0.5)

    def _exit_to_tower_select(self) -> None:
        """关闭关卡/剩余次数弹窗并退回无限之塔/企业塔选择页。"""
        self._dismiss_flash_sale()
        if self._find_ocr_hit(_TOWER_CLEAR_LINEUP_ROI, ["通关阵容"], name="tower_lineup_open"):
            self._click_norm_box(_TOWER_CLOSE_STAGE_MODAL_BOX, wait_after=0.5)
        if self._find_ocr_hit(_TOWER_REMAINING_ROI, ["剩余次数"], name="tower_remaining_open"):
            self._click_norm_box(_TOWER_CLOSE_COP_PAGE_BOX, wait_after=0.5)

        self.confirm_click_feature_or_ocr(
            "退出当前塔层界面",
            "nav_back_btn",
            ["返回"],
            NikkeROI.TOP_LEFT_BACK,
            harmless=True,
            wait_after=0.6,
        )

    def _run_tower_battles(self, tower_label: str, max_runs: int) -> str:
        """在当前塔内执行最多 max_runs 次战斗；返回 'done' / 'closed' / 'limit' / 'defeat'。"""
        if self._find_ocr_hit(
            NikkeROI.POPUP_CENTER_DIALOG,
            ["仅在指定期间开放", "仅在指定", "指定期间", "期间开放"],
            name="tower_closed_check",
        ):
            self.log_info(f"{tower_label} 当前未开放，跳过")
            self.dismiss_popups_until_clear(max_rounds=1)
            return "closed"

        for idx in range(max(1, max_runs)):
            self._set_step(f"{tower_label} 战斗 {idx + 1}/{max_runs}")
            self.watch_frame(self.capture_frame())
            self._dismiss_flash_sale()

            if self._find_ocr_hit(
                _TOWER_NO_CHANCE_ROI,
                ["次数限制", "超出", "限制"],
                name="tower_no_chance",
            ):
                self.log_info(f"{tower_label} 已达今日挑战次数上限")
                return "limit"

            # 若已在塔图页但尚未点开关卡弹窗，先重试点塔层节点展开“进入战斗”
            for _open_try in range(3):
                if (
                    self.has_ocr(_TOWER_INTO_FIGHT_ROI, ["进入战斗"], name="tower_fight_btn_check")
                    or self.has_ocr(
                        NikkeROI.BATTLE_START_BTN,
                        ["进入战斗", "开始战斗"],
                        name="tower_stage_check",
                    )
                ):
                    break
                if not self.click_ocr(
                    ["层"],
                    (0.34, 0.28, 0.62, 0.60),
                    wait_after=0.8,
                    name="tower_floor_node_click",
                ):
                    self._click_norm_box(_TOWER_UNLIMIT_NODE_BOX, wait_after=0.8)
                self.watch_frame(self.capture_frame())
                if (
                    self.has_ocr(_TOWER_INTO_FIGHT_ROI, ["进入战斗"], name="tower_fight_btn_check")
                    or self.has_ocr(
                        NikkeROI.BATTLE_START_BTN,
                        ["进入战斗", "开始战斗"],
                        name="tower_stage_check",
                    )
                    or self.has_ocr(_TOWER_CLEAR_LINEUP_ROI, ["通关阵容"], name="tower_lineup_open")
                ):
                    break

            if not (
                self.confirm_click_ocr(
                    f"{tower_label} 进入战斗",
                    ["进入战斗", "开始战斗"],
                    _TOWER_INTO_FIGHT_ROI,
                    harmless=False,
                    wait_after=1.0,
                )
                or self.confirm_click_ocr(
                    f"{tower_label} 进入战斗(通用区域)",
                    ["进入战斗", "开始战斗"],
                    NikkeROI.BATTLE_START_BTN,
                    harmless=False,
                    wait_after=1.0,
                )
            ):
                break

            _done, defeat = self._wait_tower_battle(
                f"{tower_label} 第 {idx + 1} 场结算",
                max_battle_seconds=300.0,
            )
            self._dismiss_flash_sale()
            self.dismiss_popups_until_clear(max_rounds=2)

            if self._find_ocr_hit(
                _TOWER_NO_CHANCE_ROI,
                ["次数限制", "超出", "限制"],
                name="tower_no_chance_after",
            ):
                self.log_info(f"{tower_label} 次数已用尽")
                return "limit"

            if defeat:
                if self.config.get("战败 1 次即切换下一座塔", True):
                    self.log_info(f"{tower_label} 战败，停止当前塔")
                    return "defeat"

            self.log_info(f"{tower_label} 完成第 {idx + 1} 次挑战")

        return "done"

    def _run_unlimited_tower(self) -> None:
        self._set_step("推进无限之塔")
        runs = max(1, int(self.config.get("无限之塔爬塔次数", 1)))
        entered = self.enter_page(
            "tower_unlimited",
            lambda: (
                self.click_ocr(["无限之塔", "无限"], _TOWER_UNLIMIT_ENTRY_ROI, wait_after=0.5)
                or self.click_ocr(["无限之塔", "无限"], NikkeROI.TOWER_LIST_AREA, wait_after=0.5)
            ),
            target_check=lambda _fr: (
                self.has_ocr(
                    _TOWER_UNLIMIT_VERIFY_ROI,
                    ["无限之塔", "无限"],
                    name="tower_unlimit_verify",
                )
                or self.has_ocr(_TOWER_CLEAR_LINEUP_ROI, ["通关阵容"], name="tower_lineup_check")
                or self.has_ocr(
                    NikkeROI.BATTLE_START_BTN,
                    ["进入战斗", "开始战斗"],
                    name="tower_stage_check",
                )
            ),
            label="进入无限之塔",
            harmless=True,
        )
        if not entered:
            return

        if self._has_real_frame():
            self._timed_sleep(1.0)
            self.watch_frame(self.capture_frame())

        if not self.has_ocr(
            NikkeROI.BATTLE_START_BTN,
            ["进入战斗", "开始战斗"],
            name="tower_unlimit_fight_precheck",
        ):
            self._click_norm_box(_TOWER_UNLIMIT_NODE_BOX, wait_after=0.5)

        self._run_tower_battles("无限之塔", runs)
        self._exit_to_tower_select()

    def _run_corporate_towers(self) -> None:
        raw_order = str(self.config.get("目标企业塔顺序", "朝圣者,泰特拉,米西利斯,极乐净土"))
        towers = [t.strip() for t in raw_order.split(",") if t.strip()]
        full_clear = bool(self.config.get("打满企业塔(每日3次)", False))
        max_runs = int(self.config.get("单塔最大尝试次数", 3)) if full_clear else 1

        for tower_name in towers:
            self._set_step(f"推进企业塔：{tower_name}")
            if self._is_corporate_column_closed(tower_name):
                self.log_info(f"企业塔[{tower_name}] 当前关闭或次数为0，跳过")
                continue

            keywords, card_box = _TOWER_COP_CARDS.get(
                tower_name,
                ((tower_name,), NikkeROI.TOWER_LIST_AREA),
            )
            clicked = self.click_ocr(list(keywords), NikkeROI.TOWER_LIST_AREA, wait_after=0.5)
            if not clicked:
                self._click_norm_box(card_box, wait_after=0.6)

            if self._find_ocr_hit(
                NikkeROI.POPUP_CENTER_DIALOG,
                ["仅在指定期间开放", "仅在指定", "指定期间", "期间开放"],
                name="tower_closed_check",
            ):
                self.log_info(f"企业塔[{tower_name}] 当前未开放，切换下一座")
                self.dismiss_popups_until_clear(max_rounds=1)
                continue

            # 若仍在塔选择页（未进入关卡），说明此塔未开放或点击未生效
            if self._find_ocr_hit(_TOWER_OPEN_STATUS_ROI, ["未开启"], name="tower_not_open_check"):
                self.log_info(f"企业塔[{tower_name}] 显示未开启，跳过")
                continue

            if self._has_real_frame():
                entered_cop = False
                deadline = self._now() + 2.5
                while True:
                    if not self._is_tower_select_screen():
                        entered_cop = True
                        break
                    if self._now() >= deadline:
                        break
                    self._timed_sleep(0.35)
                    self.watch_frame(self.capture_frame())
                if not entered_cop:
                    self.log_info(f"企业塔[{tower_name}] 点击后仍停留在选塔界面，跳过")
                    continue

            self.log_info(f"已进入企业塔：{tower_name}")
            status = self._run_tower_battles(tower_name, max_runs)
            self._exit_to_tower_select()

            if status == "closed":
                continue
            if not full_clear:
                self.log_info(f"未开启“打满企业塔(每日3次)”，完成首座开放企业塔[{tower_name}]后结束")
                break

    def run(self) -> bool:
        self.log_info("开始执行：无限之塔（主塔与企业塔每日推进）")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过无限之塔", overwrite_why=False)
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
                self.find_feature_in_roi("ark_tribe_tower_entry", box=NikkeROI.ARK_MODE_GRID)
                is not None
                or self.has_ocr(NikkeROI.ARK_MODE_GRID, ["无限之塔"], name="ark_tower_check")
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入方舟",
            harmless=True,
        )
        if not in_ark:
            self._preserve_failure_context("未能进入方舟界面")
            self.back_to_lobby()
            return False

        self._set_step("进入无限之塔选择页")
        in_tower_list = self.enter_page(
            "tribe_tower",
            lambda: self.click_feature_or_ocr(
                "ark_tribe_tower_entry",
                ["无限之塔"],
                NikkeROI.ARK_MODE_GRID,
                wait_after=0.4,
            ),
            target_check=lambda _fr: (
                self.has_ocr(
                    _TOWER_OPEN_STATUS_ROI,
                    ["开启", "未开启"],
                    name="tower_open_check",
                )
                or self.has_ocr(
                    NikkeROI.TOWER_LIST_AREA,
                    ["朝圣者", "超标准", "泰特拉", "米西利斯", "极乐净土", "无限之塔"],
                    name="tower_list_check",
                )
            ),
            label="进入无限之塔选择页",
            harmless=True,
        )
        if not in_tower_list:
            self._preserve_failure_context("未能进入无限之塔选择页")
            self.back_to_lobby()
            return False

        if self.config.get("挑战无限之塔", True):
            self._run_unlimited_tower()

        if self.config.get("挑战企业塔", True):
            self._run_corporate_towers()

        self._set_step("返回大厅")
        return self.back_to_lobby()
