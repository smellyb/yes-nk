"""方舟竞技场任务（对齐 MaaNikke v2.4.2 特殊竞技场领奖/选战 + 新人竞技场防耗钻闭环）。"""

from __future__ import annotations

import re
from typing import Any, Callable, Sequence

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


def _norm_box(x: int, y: int, w: int, h: int) -> NormalizedBox:
    return (x / 1280.0, y / 720.0, (x + w) / 1280.0, (y + h) / 720.0)


# MaaNikke arena.json + 实机 1600x900 校准归一化区域常量
_ARENA_ROOKIE_ENTRY_ROI: NormalizedBox = (0.33, 0.45, 0.48, 0.62)
_ARENA_SPECIAL_ENTRY_ROI: NormalizedBox = (0.49, 0.45, 0.65, 0.62)
_ARENA_SPECIAL_TITLE_ROI: NormalizedBox = (0.40, 0.06, 0.60, 0.20)
_ARENA_SPECIAL_MODAL_HEADER_ROI: NormalizedBox = (0.35, 0.12, 0.65, 0.30)
# MaaNikke claimspecialarenareward target_offset [13, 54, -24, 7] -> [593, 128, 107, 70]
_ARENA_SPECIAL_REWARD_TRIGGER_BOX: NormalizedBox = _norm_box(593, 128, 107, 70)
_ARENA_SPECIAL_CLAIM_ROI: NormalizedBox = _norm_box(639, 603, 181, 101)
_ARENA_SPECIAL_CLAIM_BTN_BLUE_ROI: NormalizedBox = (0.507, 0.874, 0.600, 0.922)
_ARENA_SPECIAL_CANCEL_BTN_ROI: NormalizedBox = (0.38, 0.85, 0.50, 0.95)
_ARENA_SPECIAL_EXIT_MODAL_BOX: NormalizedBox = _norm_box(921, 490, 209, 127)
_ARENA_ROOKIE_TITLE_ROI: NormalizedBox = (0.38, 0.08, 0.62, 0.21)
_ARENA_ENTER_FIGHT_ROI: NormalizedBox = _norm_box(699, 555, 185, 132)
_ARENA_NOCHANCE_ROI: NormalizedBox = _norm_box(472, 237, 340, 174)
_ARENA_CANCEL_BTN_ROI: NormalizedBox = _norm_box(460, 393, 187, 103)
_ARENA_HAVECHANCE_ROI: NormalizedBox = _norm_box(420, 471, 266, 173)
_ARENA_FAST_TOGGLE_ROI: NormalizedBox = _norm_box(464, 560, 162, 82)
_ARENA_BOTTOM_FIGHT_ROI: NormalizedBox = _norm_box(620, 534, 205, 117)
_ARENA_TOP_LEFT_MODE_ROI: NormalizedBox = (0.0, 0.0, 0.10, 0.075)
_ARENA_HUB_KEYWORDS: tuple[str, ...] = (
    "新人竞技场",
    "特殊竞技场",
    "冠军竞技场",
    "ROOKIE",
    "SPECIAL",
    "CHAMPION",
)
_ARENA_SEASON_CLOSED_KEYWORDS: tuple[str, ...] = (
    "赛季已结束",
    "敬请期待",
    "下个赛季",
    "离下一赛季",
    "距离下一赛季",
)
_ARENA_OWN_CP_ROI: NormalizedBox = (0.50, 0.21, 0.62, 0.29)
_ARENA_OPP_CP_ROIS: tuple[NormalizedBox, ...] = (
    (0.49, 0.46, 0.60, 0.53),
    (0.49, 0.60, 0.60, 0.67),
    (0.49, 0.74, 0.60, 0.81),
)
_ARENA_REFRESH_LIST_ROI: NormalizedBox = (0.54, 0.41, 0.66, 0.47)


def is_red_dominant_hsv(roi_bgr: Any) -> bool:
    """判断冠军竞技场应援比分条 HSV 中暖红/橙像素是否占优（用于选择支持率更高一侧）。"""
    try:
        import numpy as np
    except Exception:
        return True
    if not isinstance(roi_bgr, np.ndarray) or roi_bgr.ndim < 3 or roi_bgr.size == 0:
        return True
    try:
        import cv2

        hsv = cv2.cvtColor(roi_bgr[:, :, :3], cv2.COLOR_BGR2HSV)
        h = hsv[:, :, 0]
        s = hsv[:, :, 1]
        v = hsv[:, :, 2]
        valid = (s >= 50) & (v >= 40)
        red_count = int((((h <= 26) | (h >= 165)) & valid).sum())
        blue_count = int(((h >= 95) & (h <= 135) & valid).sum())
        return red_count >= blue_count
    except Exception:
        bgr = roi_bgr[:, :, :3].astype(np.int16)
        b_ch, r_ch = bgr[:, :, 0], bgr[:, :, 2]
        red_px = int((r_ch - b_ch > 40).sum())
        blue_px = int((b_ch - r_ch > 40).sum())
        return red_px >= blue_px


def _parse_cp_digits(hits: Sequence[Any]) -> int | None:
    """从 OCR 命中列表解析战力整数（自动合并逗号/空格并修正 O->0）。"""
    for hit in hits:
        raw = str(getattr(hit, "name", hit) or "").strip()
        if not raw:
            continue
        cleaned = raw.replace(",", "").replace(" ", "").replace("O", "0").replace("o", "0")
        for num in re.findall(r"\d+", cleaned):
            val = int(num)
            if val >= 1000:
                return val
    return None


class ArenaTask(BaseNikkeTask):
    frozen_retry = False
    done_keys: dict[str, str] = {
        "arena_special": "day",
        "arena_rookie": "day",
        "arena_champion": "day",
        "ark_ranking": "day",
    }

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = "竞技场（新人 + 特殊 + 冠军）"
        self.description = (
            "自动领取方舟排名奖励、收取特殊竞技场累计点数、"
            "以零耗钻安全策略执行新人竞技场免费挑战，并支持冠军竞技场自动应援。"
        )
        self.default_config.update(
            {
                "收取特殊竞技场累积奖励": True,
                "特殊竞技场只领取奖励": True,
                "执行新人竞技场免费挑战": True,
                "新人竞技场优先对手位(1-3)": 3,
                "新人竞技场对手策略": "固定最后一名",
                "新人竞技场战力压制系数": 0.846,
                "新人竞技场最大刷新次数": 10,
                "新人竞技场最大免费次数": 5,
                "冠军竞技场自动应援": True,
                "领取方舟排名奖励": True,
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

    def _is_season_closed(self) -> bool:
        return (
            self._find_ocr_hit(
                NikkeROI.FULL_CENTER,
                ["赛季已结束", "敬请期待", "下个赛季"],
                name="arena_season_closed",
            )
            is not None
        )

    def _has_real_frame(self) -> bool:
        frame = self._peek_latest_frame()
        try:
            import numpy as np
        except Exception:
            return False
        if not isinstance(frame, np.ndarray) or frame.ndim < 3:
            return False
        fh, fw = int(frame.shape[0]), int(frame.shape[1])
        return fh >= 200 and fw >= 300 and float(frame.std()) >= 5.0

    def _is_special_claim_btn_lit(self, frame: Any = None) -> bool | None:
        """实帧检测特殊竞技场信息弹窗底部「领取」按钮是否蓝亮；非实帧安全返回 None。"""
        target = frame if frame is not None else self._peek_latest_frame()
        try:
            import numpy as np
        except Exception:
            return None
        if not isinstance(target, np.ndarray) or target.ndim < 3:
            return None
        fh, fw = int(target.shape[0]), int(target.shape[1])
        if fh < 200 or fw < 300 or float(target.std()) < 5.0:
            return None
        x1, y1, x2, y2 = _ARENA_SPECIAL_CLAIM_BTN_BLUE_ROI
        px1, py1 = max(0, int(x1 * fw)), max(0, int(y1 * fh))
        px2, py2 = min(fw, int(x2 * fw)), min(fh, int(y2 * fh))
        if px2 <= px1 + 4 or py2 <= py1 + 4:
            return None
        sub = target[py1:py2, px1:px2]
        b = sub[:, :, 0].astype(np.int16)
        r = sub[:, :, 2].astype(np.int16)
        ratio = float(((b > 170) & ((b - r) > 70)).mean())
        if ratio >= 0.20:
            return True
        if ratio < 0.05:
            return False
        return None

    def _is_arena_hub(self) -> bool:
        return self.has_ocr(
            NikkeROI.ARENA_MODE_SELECT,
            list(_ARENA_HUB_KEYWORDS),
            name="arena_select_check",
        )

    def _exit_sub_arena(self) -> None:
        """从新人/特殊竞技场返回竞技场大厅。"""
        if not self._has_real_frame():
            self.confirm_click_feature_or_ocr(
                "退出当前竞技场",
                "nav_back_btn",
                ["返回"],
                NikkeROI.TOP_LEFT_BACK,
                harmless=True,
                wait_after=0.6,
            )
            return

        start = self._now()
        deadline = start + 28.0
        hard_cap = start + 40.0
        while self._now() < deadline:
            frame = self.watch_frame(self.capture_frame())
            if frame is not None and self.is_loading_screen(frame):
                deadline = max(deadline, min(hard_cap, self._now() + 12.0))
                self._timed_sleep(min(0.6, max(0.0, deadline - self._now())))
                continue
            if self._is_arena_hub():
                return
            break
        else:
            self._log_warn("等待竞技场过场加载超时")
            return

        self.enter_page(
            "arena_hub",
            lambda: (
                self.click_feature_or_ocr(
                    "nav_back_btn",
                    ["返回"],
                    NikkeROI.BACK_HOME_BOTTOM_LEFT,
                    wait_after=0.5,
                )
                or self.click_feature_or_ocr(
                    "nav_back_btn",
                    ["返回"],
                    NikkeROI.TOP_LEFT_BACK,
                    wait_after=0.5,
                )
            ),
            target_check=lambda _fr: self._is_arena_hub(),
            label="返回竞技场大厅",
            harmless=True,
            timeout=10.0,
        )

    def _cancel_if_cost_diamonds(self) -> bool:
        """检测到币不足/通知/消耗资金弹窗时立即点取消并严禁耗钻。"""
        no_chance = self._find_ocr_hit(
            _ARENA_NOCHANCE_ROI,
            ["币不足", "通知", "消耗资金", "珠宝", "钻石", "免费次数已用尽"],
            name="arena_no_chance",
        ) or self._find_ocr_hit(
            NikkeROI.POPUP_CENTER_DIALOG,
            ["币不足", "消耗资金", "珠宝", "钻石", "免费次数已用尽"],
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

    def _wait_opponent_list_ready(self, slot_box: NormalizedBox, slot_idx: int) -> None:
        """上一场结算返回新人竞技场后，等待 LOADING 与对角转场结束且对手「进入战斗」按钮就绪。"""
        start = self._now()
        deadline = start + 28.0
        hard_cap = start + 45.0
        check_boxes: list[NormalizedBox] = [slot_box]
        if slot_idx == 2:
            check_boxes.append(_ARENA_ENTER_FIGHT_ROI)
        for extra_box in NikkeROI.ARENA_OPPONENT_SLOTS:
            if extra_box not in check_boxes:
                check_boxes.append(extra_box)

        while self._now() < min(deadline, hard_cap):
            frame = self.watch_frame(self.capture_frame())
            if frame is not None and self.is_loading_screen(frame):
                deadline = max(deadline, min(hard_cap, self._now() + 12.0))
                self._timed_sleep(0.6)
                continue
            if any(
                self.has_ocr(bx, ["进入战斗", "开始战斗"], name="arena_list_ready_check")
                for bx in check_boxes
            ):
                if self._has_real_frame():
                    self._timed_sleep(0.6)
                    self.watch_frame(self.capture_frame())
                return
            self.dismiss_transient_popups(max_rounds=1)
            self._timed_sleep(0.45)

    def _click_entry_race_closed(
        self,
        page_name: str,
        click_fn: Callable[[], Any],
        target_check: Callable[[Any], Any],
        label: str,
    ) -> tuple[bool, bool]:
        """进入子竞技场并零 settle 竞速检测赛季结束提示，返回 `(entered, season_closed)`。"""
        if not self._has_real_frame() and not getattr(self, "_force_entry_race", False):
            ok = bool(
                self.enter_page(
                    page_name,
                    click_fn,
                    target_check=target_check,
                    label=label,
                    harmless=True,
                )
            )
            return ok, False

        self._last_step_label = label
        clicked = bool(click_fn())
        if not clicked:
            if target_check(self._peek_latest_frame()):
                self.nikke_scene.mark(page_name)
                return True, False
            return False, False

        start = self._now()
        winner, _val = self.race_until(
            {
                "closed": lambda: self.has_ocr(
                    NikkeROI.ARENA_SEASON_END_BANNER_ROI,
                    list(_ARENA_SEASON_CLOSED_KEYWORDS),
                    name=f"{page_name}_season_end_race",
                ),
                "entered": lambda: (
                    (self._now() - start) >= 1.5 and bool(target_check(self._peek_latest_frame()))
                ),
            },
            timeout=10.0,
            reclick_fn=click_fn,
            reclick_at=5.0,
            poll_interval=0.15,
        )
        if winner == "closed":
            return False, True
        if winner == "entered":
            self.nikke_scene.mark(page_name)
            return True, False
        return False, False

    def _select_rookie_opponent_slot(self) -> int:
        """按配置策略选择新人竞技场对手位（0-based），支持固定末尾与战力压制刷新。"""
        default_slot = max(1, min(3, int(self.config.get("新人竞技场优先对手位(1-3)", 3)))) - 1
        strategy = str(self.config.get("新人竞技场对手策略", "固定最后一名") or "固定最后一名")
        if strategy != "战力压制优先":
            return default_slot

        own_hits = self.ocr_in_roi_upscaled(_ARENA_OWN_CP_ROI, name="arena_own_cp", scale_factor=2.5)
        own_cp = _parse_cp_digits(own_hits)
        if own_cp is None:
            self.log_info("未读取到己方新人竞技场战力，回退固定末尾对手位")
            return default_slot

        ratio = float(self.config.get("新人竞技场战力压制系数", 0.846))
        max_refresh = max(0, int(self.config.get("新人竞技场最大刷新次数", 10)))
        threshold_cp = own_cp * ratio
        last_valid: list[tuple[int, int]] = []

        for refresh_idx in range(max_refresh + 1):
            candidates: list[tuple[int, int]] = []
            valid: list[tuple[int, int]] = []
            for idx, cp_roi in enumerate(_ARENA_OPP_CP_ROIS):
                opp_hits = self.ocr_in_roi_upscaled(cp_roi, name=f"arena_opp_cp_{idx}", scale_factor=2.5)
                opp_cp = _parse_cp_digits(opp_hits)
                if opp_cp is not None:
                    valid.append((opp_cp, idx))
                    if opp_cp < threshold_cp:
                        candidates.append((opp_cp, idx))
            if candidates:
                candidates.sort(key=lambda item: item[0])
                chosen_cp, chosen_idx = candidates[0]
                self.log_info(
                    f"新人竞技场战力压制命中第 {chosen_idx + 1} 位对手 ({chosen_cp} < {int(threshold_cp)})"
                )
                return chosen_idx
            if valid:
                last_valid = valid
            if refresh_idx >= max_refresh:
                break
            if not self.click_ocr(
                ["更新目录", "刷新"],
                _ARENA_REFRESH_LIST_ROI,
                wait_after=0.5,
                name="arena_refresh_opponents",
            ):
                break
            if self._cancel_if_cost_diamonds():
                break

        if last_valid:
            last_valid.sort(key=lambda item: item[0])
            return last_valid[0][1]
        return default_slot

    def _fight_arena_round(self, arena_label: str, attempt: int, max_runs: int) -> bool:
        """执行单轮竞技场点战 -> 防耗钻拦截 -> 切快速战斗 ON -> 开战 -> 300s 等待结算。"""
        has_real = self._has_real_frame()
        if arena_label == "新人竞技场":
            if has_real and attempt > 0:
                default_idx = max(1, min(3, int(self.config.get("新人竞技场优先对手位(1-3)", 3)))) - 1
                self._wait_opponent_list_ready(NikkeROI.ARENA_OPPONENT_SLOTS[default_idx], default_idx)
            else:
                self.watch_frame(self.capture_frame())
            slot_idx = self._select_rookie_opponent_slot()
            slot_box = NikkeROI.ARENA_OPPONENT_SLOTS[slot_idx]
        else:
            slot_idx = max(1, min(3, int(self.config.get("新人竞技场优先对手位(1-3)", 3)))) - 1
            slot_box = NikkeROI.ARENA_OPPONENT_SLOTS[slot_idx]
            if has_real and attempt > 0:
                self._wait_opponent_list_ready(slot_box, slot_idx)
            else:
                self.watch_frame(self.capture_frame())

        # 保留“免费”安全标识读取作为辅助确认；绝不点击已出现耗钻词条的格子
        if self._find_ocr_hit(slot_box, ["消耗资金", "珠宝", "钻石"], name="arena_slot_guard"):
            self.log_info(f"{arena_label}对手位出现耗钻提示，中止挑战")
            return False
        if self.ocr_in_roi(slot_box, match=["免费"], name="arena_free_check"):
            self.log_info(f"{arena_label}检测到免费挑战标识")

        if slot_idx == 2:
            entered_fight = self.confirm_click_ocr(
                f"{arena_label}选择第 {slot_idx + 1} 位对手进入战斗",
                ["进入战斗", "开始战斗"],
                slot_box,
                harmless=False,
                wait_after=0.7,
                name="arena_enter_fight",
            ) or self.confirm_click_ocr(
                f"{arena_label}备选位进入战斗",
                ["进入战斗", "开始战斗"],
                _ARENA_ENTER_FIGHT_ROI,
                harmless=False,
                wait_after=0.7,
                name="arena_enter_fight_slot",
            )
        else:
            entered_fight = self.confirm_click_ocr(
                f"{arena_label}选择第 {slot_idx + 1} 位对手进入战斗",
                ["进入战斗", "开始战斗"],
                slot_box,
                harmless=False,
                wait_after=0.7,
                name="arena_enter_fight",
            )
        if not entered_fight:
            self.log_info(f"{arena_label}未检测到“进入战斗”按钮，结束挑战")
            return False

        entered_confirm = False
        poll_deadline = self._now() + (4.5 if has_real else 0.0)
        while True:
            if self._cancel_if_cost_diamonds():
                return False
            if self.has_ocr(
                _ARENA_HAVECHANCE_ROI,
                ["变更编队", "快速战斗"],
                name="arena_havechance_check",
            ) or (
                has_real
                and self.has_ocr(
                    (0.28, 0.55, 0.72, 0.92),
                    ["变更编队", "快速战斗"],
                    name="arena_havechance_wide",
                )
            ):
                entered_confirm = True
                break
            if not has_real or self._now() >= poll_deadline:
                break
            self._timed_sleep(0.35)
            self.watch_frame(self.capture_frame())

        if not entered_confirm:
            if self._cancel_if_cost_diamonds():
                return False
            self.log_info(f"{arena_label}未进入编队确认页，结束挑战")
            return False

        # 确保快速战斗开关处于 ON
        off_hit = self._find_ocr_hit(_ARENA_FAST_TOGGLE_ROI, ["OFF"], name="arena_fast_off")
        if off_hit is None and has_real:
            off_hit = self._find_ocr_hit((0.30, 0.72, 0.58, 0.92), ["OFF"], name="arena_fast_off_wide")
        if off_hit is not None:
            self.log_info(f"{arena_label}快速战斗为 OFF，切换为 ON")
            self.notify_pressed()
            self.click_box(off_hit)
            self._wait_step(0.4)

        if self._cancel_if_cost_diamonds():
            return False

        started_battle = self.confirm_click_ocr(
            f"{arena_label}第 {attempt + 1} 场确认开战",
            ["进入战斗", "开始战斗"],
            _ARENA_BOTTOM_FIGHT_ROI,
            harmless=False,
            wait_after=1.0,
            name="arena_bottom_fight",
        ) or (
            has_real
            and self.confirm_click_ocr(
                f"{arena_label}第 {attempt + 1} 场确认开战",
                ["进入战斗", "开始战斗"],
                (0.45, 0.72, 0.68, 0.94),
                harmless=False,
                wait_after=1.0,
                name="arena_bottom_fight_wide",
            )
        )
        if not started_battle:
            return False

        if self._cancel_if_cost_diamonds():
            return False

        self.wait_battle_result(
            f"{arena_label}第 {attempt + 1} 场结算",
            max_battle_seconds=300.0,
            result_keywords=(
                "点击任意处进行下一步",
                "点击进行下一步",
                "点击进行",
                "点击继续",
                "点击画面继续",
                "点击任意处",
                "点击空白处",
                "确认",
                "返回",
            ),
        )
        self.dismiss_transient_popups(max_rounds=2)
        self.log_info(f"{arena_label}第 {attempt + 1}/{max_runs} 场完成")
        return True

    def _special_modal_visible(self) -> bool:
        return self.has_ocr(
            _ARENA_SPECIAL_MODAL_HEADER_ROI,
            ["竞技场信息", "总累积奖励"],
            name="special_arena_modal_check",
        ) or self.has_ocr(
            (0.35, 0.31, 0.50, 0.52),
            ["当前段位", "累积记录"],
            name="special_arena_modal_check",
        )

    def _open_special_reward_modal(self) -> bool:
        if not self._has_real_frame():
            if self.has_ocr(_ARENA_SPECIAL_TITLE_ROI, ["特殊竞技场", "SPECIAL ARENA"], name="special_arena_title"):
                cx, cy = self._box_center(_ARENA_SPECIAL_REWARD_TRIGGER_BOX)
                self.notify_pressed()
                self.click_relative(cx, cy)
                self._wait_step(0.6)
            return True

        if self._special_modal_visible():
            return True

        for click_pos in ((0.50, 0.22), self._box_center(_ARENA_SPECIAL_REWARD_TRIGGER_BOX), (0.50, 0.26)):
            self.notify_pressed()
            self.click_relative(*click_pos)
            self.watch_frame(self.capture_frame())
            if self._special_modal_visible():
                return True
            self._timed_sleep(0.4)
            self.watch_frame(self.capture_frame())
            if self._special_modal_visible():
                return True
        return False

    def _run_special_arena(self) -> None:
        self._set_step("特殊竞技场收菜")
        in_special, season_closed = self._click_entry_race_closed(
            "special_arena",
            lambda: self.click_ocr(
                ["特殊竞技场", "SPECIAL"],
                _ARENA_SPECIAL_ENTRY_ROI,
                wait_after=0.5,
            )
            or self.click_ocr(["特殊竞技场", "SPECIAL"], NikkeROI.ARENA_MODE_SELECT, wait_after=0.5),
            lambda _fr: (
                self.has_ocr(
                    _ARENA_SPECIAL_TITLE_ROI,
                    ["特殊竞技场", "SPECIAL ARENA"],
                    name="special_arena_title",
                )
                or self.has_ocr(
                    _ARENA_TOP_LEFT_MODE_ROI,
                    ["特殊"],
                    name="special_arena_top_check",
                )
            ),
            "进入特殊竞技场",
        )
        if season_closed:
            self.log_info("特殊竞技场赛季已结束/敬请期待，跳过")
            self.mark_period_done("arena_special", "day")
            return
        if not in_special:
            return

        if self._is_season_closed():
            self.log_info("特殊竞技场赛季已结束/敬请期待，跳过")
            self.mark_period_done("arena_special", "day")
            self._exit_sub_arena()
            return

        has_real = self._has_real_frame()
        modal_opened = self._open_special_reward_modal()

        claimed = False
        for _ in range(3):
            if has_real and self._is_special_claim_btn_lit() is False:
                break
            if self.click_ocr(
                ["领取", "收取", "触碰领取"],
                _ARENA_SPECIAL_CLAIM_ROI,
                wait_after=0.6,
                name="special_arena_claim",
            ):
                claimed = True
                self._timed_sleep(0.5)
                if not self.click_ocr(
                    ["点击领取奖励", "点击领取"],
                    (0.24, 0.45, 0.76, 0.92),
                    wait_after=0.5,
                    name="special_arena_reward_confirm",
                ):
                    self.dismiss_transient_popups(max_rounds=2)
                if has_real:
                    break
            else:
                break

        if not has_real and not claimed and self.confirm_click_ocr(
            "领取特殊竞技场积分",
            ["领取", "收取", "触碰领取"],
            NikkeROI.FULL_CENTER,
            harmless=True,
            wait_after=0.6,
        ):
            claimed = True

        if claimed:
            self.log_info("已收取特殊竞技场累积积分奖励")
            self.dismiss_transient_popups(max_rounds=2)

        reward_checked = not has_real or claimed or modal_opened or self._special_modal_visible()
        if claimed or (has_real and reward_checked):
            # MaaNikke exitclaimspecialarenareward2：点弹窗右上角 X 或“取消”/外侧安全区收起“竞技场信息”窗
            close_x = self._find_any_popup_close_x()
            if close_x is not None:
                self.notify_pressed()
                self.click_box(close_x)
                self._wait_step(0.4)
            elif self.click_ocr(
                ["取消", "关闭"],
                _ARENA_SPECIAL_CANCEL_BTN_ROI,
                wait_after=0.4,
                name="special_arena_modal_cancel",
            ):
                pass
            else:
                ex, ey = self._box_center(_ARENA_SPECIAL_EXIT_MODAL_BOX)
                self.notify_pressed()
                self.click_relative(ex, ey)
                self._wait_step(0.4)

        if not self.config.get("特殊竞技场只领取奖励", True):
            for attempt in range(2):
                if not self._fight_arena_round("特殊竞技场", attempt, 2):
                    break

        if reward_checked:
            self.mark_period_done("arena_special", "day")
        else:
            self._log_warn("未能打开特殊竞技场累积奖励弹窗，暂不标记今日已完成")
        self._exit_sub_arena()

    def _run_rookie_arena(self) -> None:
        in_rookie, season_closed = self._click_entry_race_closed(
            "rookie_arena",
            lambda: self.click_ocr(
                ["新人竞技场", "ROOKIE"],
                _ARENA_ROOKIE_ENTRY_ROI,
                wait_after=0.5,
            )
            or self.click_ocr(["新人竞技场", "ROOKIE"], NikkeROI.ARENA_MODE_SELECT, wait_after=0.5),
            lambda _fr: (
                self.has_ocr(_ARENA_TOP_LEFT_MODE_ROI, ["新人"], name="rookie_arena_top_check")
                or self.has_ocr(
                    _ARENA_ROOKIE_TITLE_ROI,
                    ["ROOKIE ARENA", "新人竞技场"],
                    name="rookie_arena_title_check",
                )
            ),
            "进入新人竞技场",
        )
        if season_closed:
            self.log_info("新人竞技场赛季已结束/敬请期待，跳过")
            self.mark_period_done("arena_rookie", "day")
            return
        if not in_rookie:
            return

        if self._is_season_closed():
            self.log_info("新人竞技场赛季已结束/敬请期待，跳过")
            self.mark_period_done("arena_rookie", "day")
            self._exit_sub_arena()
            return

        max_free = int(self.config.get("新人竞技场最大免费次数", 5))
        completed_all = True
        for attempt in range(max_free):
            self._set_step(f"新人竞技场挑战 {attempt + 1}/{max_free}")
            if not self._fight_arena_round("新人竞技场", attempt, max_free):
                completed_all = False
                break

        if completed_all:
            self.mark_period_done("arena_rookie", "day")
        self._exit_sub_arena()

    def _run_champion_arena(self) -> bool:
        """进入冠军竞技场清理多页应援结果并对高支持率一侧进行零耗钻应援。"""
        if self.is_period_done("arena_champion", "day"):
            return False
        if not self._has_real_frame() and not getattr(self, "_allow_mock_champion_arena", False):
            return False

        entry_hits = self.ocr_in_roi(NikkeROI.CHAMPION_ARENA_ENTRY_ROI, name="champion_entry_peek")
        entry_text = " ".join(str(getattr(h, "name", h) or "") for h in entry_hits)
        if any(tok in entry_text for tok in _ARENA_SEASON_CLOSED_KEYWORDS):
            self.log_info("冠军竞技场处于休赛/倒计时状态，跳过并标记今日已完成")
            self.mark_period_done("arena_champion", "day")
            return False
        if not any(tok in entry_text.upper() for tok in ("冠军", "CHAMPION")):
            return False

        self._set_step("冠军竞技场自动应援")
        in_champ, season_closed = self._click_entry_race_closed(
            "champion_arena",
            lambda: self.click_ocr(
                ["冠军竞技场", "CHAMPION"],
                NikkeROI.CHAMPION_ARENA_ENTRY_ROI,
                wait_after=0.5,
                name="champion_entry_click",
            ),
            lambda _fr: self.has_ocr(
                _ARENA_TOP_LEFT_MODE_ROI,
                ["冠军"],
                name="champion_top_check",
            )
            or self.has_ocr(
                (0.32, 0.05, 0.68, 0.22),
                ["CHAMPION ARENA", "冠军竞技场"],
                name="champion_title_check",
            ),
            "进入冠军竞技场",
        )
        if season_closed:
            self.log_info("冠军竞技场休赛中，跳过")
            self.mark_period_done("arena_champion", "day")
            return False
        if not in_champ:
            return False

        for _ in range(4):
            if not self.click_ocr(
                ["CHEER RESULT", "应援结果", "点击进行下一步", "点击任意处"],
                NikkeROI.CHAMPION_RESULT_PROMPT_ROI,
                wait_after=0.5,
                name="champion_cheer_result",
            ):
                break

        cheered = False
        if self.is_box_colorful(NikkeROI.CHAMPION_CHEER_BTN_ROI, thresh=0.10) is not False and self.click_ocr(
            ["应援", "CHEER"],
            NikkeROI.CHAMPION_CHEER_BTN_ROI,
            wait_after=0.5,
            name="champion_cheer_btn",
        ):
            frame = self._peek_latest_frame()
            pick_left = True
            shape = getattr(frame, "shape", None)
            if shape is not None and len(shape) >= 3 and int(shape[0]) >= 200 and int(shape[1]) >= 300:
                fh, fw = int(shape[0]), int(shape[1])
                rx1, ry1, rx2, ry2 = NikkeROI.CHAMPION_CHEER_RATIO_ROI
                crop = frame[int(ry1 * fh) : int(ry2 * fh), int(rx1 * fw) : int(rx2 * fw)]
                pick_left = is_red_dominant_hsv(crop)
            self.notify_pressed()
            self.click_relative(0.42 if pick_left else 0.58, 0.62)
            self._wait_step(0.4)
            if not self._cancel_if_cost_diamonds():
                if self.confirm_click_ocr(
                    "确认冠军竞技场应援",
                    ["确认", "应援", "CHEER"],
                    NikkeROI.POPUP_CENTER_DIALOG,
                    harmless=False,
                    wait_after=0.5,
                    name="champion_cheer_confirm",
                ):
                    if not self._cancel_if_cost_diamonds():
                        cheered = True
            self.close_popup_by_blank(
                lambda: not self.has_ocr(
                    NikkeROI.POPUP_CENTER_DIALOG,
                    ["应援", "确认"],
                    name="champion_dialog_closed_check",
                ),
                attempts=2,
                wait_timeout=1.5,
            )

        self.mark_period_done("arena_champion", "day")
        self._exit_sub_arena()
        return cheered

    def _has_ark_ranking_red_dot(self, frame: Any = None) -> bool:
        target = frame if frame is not None else self._peek_latest_frame()
        if not self._has_real_frame():
            return bool(getattr(self, "_allow_mock_ark_ranking", False))
        try:
            import cv2
            import numpy as np
        except Exception:
            return False
        if not isinstance(target, np.ndarray) or target.ndim < 3:
            return False
        fh, fw = int(target.shape[0]), int(target.shape[1])
        rx1, ry1, rx2, ry2 = NikkeROI.ARK_RANKING_ICON_ROI
        x1, y1 = max(0, int(rx1 * fw)), max(0, int(ry1 * fh))
        x2, y2 = min(fw, int(rx2 * fw)), min(fh, int(ry2 * fh))
        if x2 <= x1 + 4 or y2 <= y1 + 4:
            return False
        sub = target[y1:y2, x1:x2]
        b = sub[:, :, 0].astype(np.int16)
        g = sub[:, :, 1].astype(np.int16)
        r = sub[:, :, 2].astype(np.int16)
        mask = ((r >= 195) & ((r - b) >= 115) & ((r - g) >= 85)).astype(np.uint8) * 255
        num, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for idx in range(1, int(num)):
            area = int(stats[idx][4])
            if 12 <= area <= 500:
                return True
        return False

    def _run_ark_ranking_reward(self) -> bool:
        """在方舟界面检测右上角「排名」红点并一键领取全服/区间进度排名奖励。"""
        if not self.config.get("领取方舟排名奖励", True) or self.is_period_done("ark_ranking", "day"):
            return False
        if not self._has_ark_ranking_red_dot():
            return False

        self._set_step("领取方舟排名奖励")
        def _click_ranking() -> bool:
            if self.click_ocr(["排名", "RANKING"], NikkeROI.ARK_RANKING_ICON_ROI, wait_after=0.5, name="ark_ranking_entry"):
                return True
            cx, cy = self._box_center(NikkeROI.ARK_RANKING_ICON_ROI)
            self.notify_pressed()
            self.click_relative(cx, cy)
            self._wait_step(0.5)
            return True

        entered = self.enter_page(
            "ark_ranking",
            _click_ranking,
            target_check=lambda _fr: self.has_ocr(
                NikkeROI.ARK_RANKING_CLAIM_ROI,
                ["全部领取", "领取"],
                name="ark_ranking_claim_peek",
            )
            or self.has_ocr((0.0, 0.0, 0.25, 0.12), ["排名", "RANKING"], name="ark_ranking_title"),
            label="进入方舟排名奖励",
            harmless=True,
        )
        if not entered:
            return False

        claimed = False
        if self.is_box_colorful(NikkeROI.ARK_RANKING_CLAIM_ROI, thresh=0.10) is not False and self.confirm_click_ocr(
            "领取方舟排名奖励",
            ["全部领取", "领取"],
            NikkeROI.ARK_RANKING_CLAIM_ROI,
            harmless=True,
            wait_after=0.6,
            name="ark_ranking_claim",
        ):
            claimed = True
            self.log_info("已领取方舟排名奖励")
            self.dismiss_transient_popups(max_rounds=2)
            self.mark_period_done("ark_ranking", "day")

        self.confirm_click_feature_or_ocr(
            "从方舟排名返回方舟",
            "nav_back_btn",
            ["返回"],
            NikkeROI.TOP_LEFT_BACK,
            harmless=True,
            wait_after=0.5,
        )
        return claimed

    def run(self) -> bool:
        self.log_info("开始执行：竞技场（新人 + 特殊 + 冠军）")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过竞技场", overwrite_why=False)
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
                self.find_feature_in_roi("ark_arena_entry", box=NikkeROI.ARK_MODE_GRID)
                is not None
                or self.has_ocr(
                    NikkeROI.ARK_MODE_GRID,
                    ["竞技场", "ARENA"],
                    name="ark_arena_check",
                )
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入方舟",
            harmless=True,
        )
        if not in_ark:
            self._preserve_failure_context("未能进入方舟界面")
            self.back_to_lobby()
            return False

        if self.config.get("领取方舟排名奖励", True):
            self._run_ark_ranking_reward()

        self._set_step("进入竞技场大厅")
        in_arena = self.enter_page(
            "arena",
            lambda: self.click_feature_or_ocr(
                "ark_arena_entry",
                ["竞技场", "ARENA"],
                NikkeROI.ARK_MODE_GRID,
                wait_after=0.4,
            ),
            target_check=lambda _fr: self._is_arena_hub(),
            label="进入竞技场大厅",
            harmless=True,
        )
        if not in_arena:
            self._preserve_failure_context("未能进入竞技场大厅")
            self.back_to_lobby()
            return False

        if self.config.get("收取特殊竞技场累积奖励", True) and not self.is_period_done("arena_special", "day"):
            self._run_special_arena()

        if self.config.get("执行新人竞技场免费挑战", True) and not self.is_period_done("arena_rookie", "day"):
            self._run_rookie_arena()

        if self.config.get("冠军竞技场自动应援", True) and not self.is_period_done("arena_champion", "day"):
            self._run_champion_arena()

        self._set_step("返回大厅")
        return self.back_to_lobby()
