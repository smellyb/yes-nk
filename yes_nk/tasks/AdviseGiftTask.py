"""妮姬每日咨询与送礼任务（闭环状态机版）。"""

from __future__ import annotations

import re
import time

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
from yes_nk.utils.advise_db import default_advise_db


def _box(x: int, y: int, w: int, h: int) -> NormalizedBox:
    return (x / 1280.0, y / 720.0, (x + w) / 1280.0, (y + h) / 720.0)


# MaaNikke v2.4.2 (1280x720) inquiryandgift.json 归一化 ROI
_FULL_SCREEN: NormalizedBox = (0.0, 0.0, 1.0, 1.0)
_BATCH_BTN_ROI: NormalizedBox = _box(1176, 650, 100, 57)
_BATCH_DIALOG_BTN_ROI: NormalizedBox = _box(726, 601, 114, 55)
_NO_TIMES_ROI: NormalizedBox = _box(547, 343, 209, 37)
_BATCH_CONFIRM_ROI: NormalizedBox = _box(623, 363, 225, 154)
_BATCH_CLOSE_ROI: NormalizedBox = _box(725, 654, 127, 58)
_TOP_FAVORITE_SLOTS: tuple[NormalizedBox, ...] = (
    _box(119, 217, 271, 51),
    _box(506, 217, 278, 51),
    _box(875, 220, 293, 49),
)
_QUICK_ADVISE_ROI: NormalizedBox = _box(636, 518, 173, 51)
_BASE_ADVISE_ROI: NormalizedBox = _box(637, 564, 173, 65)
_START_INQUIRY_ROI: NormalizedBox = _box(465, 189, 359, 228)
_CONFIRM_INQUIRY2_ROI: NormalizedBox = _box(650, 433, 151, 38)
_CHAT_CHOICE_REL: tuple[float, float] = (619.0 / 1280.0, 529.0 / 720.0)
_AFFINITY_RANKUP_ROI1: NormalizedBox = _box(867, 579, 136, 73)
_HIGHEST_AFFINITY_ROI: NormalizedBox = _box(510, 306, 235, 95)
_GIFT_HEADER_ROI: NormalizedBox = _box(575, 82, 141, 40)
_DEFAULT_GIFT_SLOT_ROI: NormalizedBox = _box(489, 349, 43, 45)
_AFFINITY_RANKUP_ROI2: NormalizedBox = _box(927, 566, 82, 52)
_ADVISE_DETAIL_NAME_ROI: NormalizedBox = (0.04, 0.08, 0.36, 0.19)
_ADVISE_OPTION_MARKS_ROI: NormalizedBox = (0.20, 0.54, 0.80, 0.88)
_ADVISE_HEART_FEATURE = "advise_option_heart"
_ADVISE_COUNT_PATTERN = re.compile(r"([0-9Oo]+)\s*/\s*1?[0Oo]")
_ADVISE_CONTROL_WORDS = frozenset({"自动", "记录", "隐藏", "跳过", "SKIP", "AUTO", "LOG"})
_GIFT_ITEM_FEATURES: tuple[str, ...] = (
    "advise_basicgift1",
    "advise_basicgift2",
    "advise_basicgift3",
)
_NO_TIMES_KEYWORDS: tuple[str, ...] = (
    "剩余咨询次数不足",
    "次数不足",
    "剩余咨询",
    "当前没有可咨询",
    "当前没有",
)
_INQUIRY_DONE_KEYWORDS: tuple[str, ...] = (
    "已完成今日咨询",
    "已完成",
    "已用完",
    "休息",
)


class AdviseGiftTask(BaseNikkeTask):
    frozen_retry = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "妮姬咨询与好感送礼"
        self.description = "优先对已解锁快速咨询的妮姬一键批量咨询，并支持顶部收藏前 3 名妮姬手动咨询与送礼。"
        self.default_config.update(
            {
                "优先使用批量咨询": True,
                "优先使用快速咨询": True,
                "每日咨询最大处理人数": 5,
                "顺带赠送 1 次好感礼物": False,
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

    def _handle_affinity_rankup(self, roi: NormalizedBox, max_clicks: int = 3) -> None:
        for _ in range(max_clicks):
            if not self.has_ocr(_FULL_SCREEN, ["追加能力值"], name="advise_rank_up_check"):
                break
            self.notify_pressed()
            self.click_box(self.roi(roi, name="advise_rank_up_tap"))
            self._wait_step(0.5)

    def _run_batch_advise(self) -> tuple[str, bool]:
        """执行 MaaNikke 1keytoinquiry 批量咨询，返回 (状态, 是否实际完成)。"""
        self._set_step("执行一键批量咨询")
        if not self.click_ocr(
            ["批量咨询"],
            _BATCH_BTN_ROI,
            wait_after=0.6,
            name="advise_batch_entry",
        ):
            return ("not_found", False)

        # 点击列表右下角「批量咨询」后，可能直接提示剩余次数不足或当前没有可咨询
        if self.has_ocr(_NO_TIMES_ROI, _NO_TIMES_KEYWORDS, name="advise_batch_no_times_pre") and not (
            self.has_ocr(_BATCH_DIALOG_BTN_ROI, ["批量咨询"], name="advise_batch_dialog_peek")
        ):
            self.click_ocr(["关闭"], _BATCH_CLOSE_ROI, wait_after=0.4, name="advise_batch_close_pre")
            return ("no_times", False)

        self.click_ocr(
            ["批量咨询"],
            _BATCH_DIALOG_BTN_ROI,
            wait_after=0.6,
            name="advise_batch_dialog_btn",
        )

        no_times_hits = self.ocr_in_roi(
            _NO_TIMES_ROI,
            match=list(_NO_TIMES_KEYWORDS),
            name="advise_batch_no_times",
        )
        if no_times_hits:
            matched_text = str(getattr(no_times_hits[0], "name", "") or "")
            if not self.click_ocr(["关闭"], _BATCH_CLOSE_ROI, wait_after=0.4, name="advise_batch_close"):
                self.click_ocr(
                    ["关闭", "确认"],
                    NikkeROI.POPUP_CENTER_DIALOG,
                    wait_after=0.4,
                    name="advise_batch_close_fallback",
                )
            self.dismiss_popups_until_clear(max_rounds=1)
            status = "none_available" if "当前没有" in matched_text else "no_times"
            return (status, False)

        confirmed = self.confirm_click_feature_or_ocr(
            "确认批量咨询",
            "advise_confirm_batch",
            ["确认", "确定"],
            _BATCH_CONFIRM_ROI,
            harmless=False,
            wait_after=1.0,
        )
        if not confirmed:
            confirmed = self.confirm_click_ocr(
                "确认批量咨询",
                ["确认", "确定"],
                NikkeROI.POPUP_CENTER_DIALOG,
                harmless=False,
                wait_after=1.0,
                name="advise_batch_confirm_fallback",
            )
        if not confirmed:
            return ("not_confirmed", False)

        self._quota_exhausted_today = False
        start_ts = self._now()
        deadline = start_ts + 16.0
        initial_rem: int | None = None
        zero_quota_since: float | None = None
        has_real_frame = self._peek_latest_frame() is not None
        while self._now() < deadline:
            frame_now = self.watch_frame(self.capture_frame())
            if frame_now is not None:
                has_real_frame = True
            if self.click_ocr(
                ["点击进行下一步", "点击进行", "进行下一步", "点击继续"],
                _FULL_SCREEN,
                wait_after=0.5,
                name="advise_batch_next",
            ):
                break
            if self.has_ocr(
                (0.25, 0.14, 0.75, 0.92),
                ["咨询结果", "已完成快速咨询", "点击进行下一步"],
                name="advise_batch_result_peek",
            ):
                self.notify_pressed()
                self.click_relative(0.50, 0.88)
                self._wait_step(0.5)
                break
            bar_hits = self.ocr_in_roi((0.34, 0.21, 0.52, 0.28), name="advise_quota_settled_peek")
            bar_text = " ".join(getattr(h, "name", str(h)) for h in bar_hits)
            now_ts = self._now()
            quota = re.search(r"(\d+)\s*/\s*(\d+)", bar_text.replace("O", "0").replace("o", "0"))
            cur_rem = None
            if quota:
                remaining, total = map(int, quota.groups())
                if total > 0 and remaining <= total:
                    cur_rem = remaining
                    if initial_rem is None:
                        initial_rem = cur_rem
            if cur_rem == 0:
                self._quota_exhausted_today = True
                if not has_real_frame:
                    break
                if zero_quota_since is None:
                    zero_quota_since = now_ts
                elif (now_ts - zero_quota_since) >= 5.0:
                    break
            elif (
                cur_rem is not None and initial_rem is not None and cur_rem < initial_rem
                and (not has_real_frame or now_ts - start_ts >= 3.0)
            ):
                break
            if now_ts >= deadline:
                break
            self._timed_sleep(0.4)

        self.dismiss_transient_popups(max_rounds=1)
        self.log_info("已完成一键批量咨询")
        return ("done", True)

    def _ocr_advise_count_hits(self, box: NormalizedBox, name: str) -> list:
        upscaled = getattr(self, "ocr_in_roi_upscaled", None)
        if callable(upscaled):
            return upscaled(box, name=name, scale_factor=3.0)
        return self.ocr_in_roi(box, name=name)

    @staticmethod
    def _is_zero_quota_text(joined: str) -> bool:
        matches = _ADVISE_COUNT_PATTERN.findall(joined)
        if matches:
            for raw_num in matches:
                cleaned = raw_num.replace("O", "0").replace("o", "0")
                if cleaned.isdigit() and int(cleaned) == 0:
                    return True
        return bool(re.search(r"(?:^|\D)0/\d+", joined))

    def _detail_has_zero_quota(self) -> bool:
        """检查角色咨询详情页按钮是否显示 0/N 次或灰暗不可用。"""
        hits = self._ocr_advise_count_hits((0.48, 0.70, 0.65, 0.90), name="advise_detail_quota_check")
        joined = " ".join(getattr(h, "name", str(h)) for h in hits)
        return self._is_zero_quota_text(joined)

    def _has_zero_quota_remaining(self) -> bool:
        """检查咨询列表上方“咨询次数 0/10”或剩余次数为 0。"""
        hits = self._ocr_advise_count_hits((0.34, 0.21, 0.52, 0.28), name="advise_quota_bar_check")
        joined = " ".join(getattr(h, "name", str(h)) for h in hits)
        return self._is_zero_quota_text(joined)

    def _read_detail_character_name(self) -> str:
        """在妮姬咨询详情页读取当前妮姬名称，供离线问答库查询使用。"""
        hits = self.ocr_in_roi(_ADVISE_DETAIL_NAME_ROI, name="advise_detail_char_name")
        for hit in hits:
            text = str(getattr(hit, "name", hit) or "").strip()
            if text and not any(tok in text for tok in ("好感", "咨询", "快速", "LV", "Lv")):
                return text
        return ""

    @staticmethod
    def _cluster_dialog_options(hits: list, frame_height: float) -> list[tuple[str, object]]:
        """将对话选项区 OCR 框按纵向距离聚类成候选回答选项，按自上而下排序。"""
        candidates: list[tuple[float, str, object]] = []
        for h in hits:
            text = str(getattr(h, "name", h) or "").strip()
            if not text or text.upper() in _ADVISE_CONTROL_WORDS:
                continue
            by = getattr(h, "y", None)
            bh = getattr(h, "height", None)
            cy = float(by) + float(bh or 0.0) * 0.5 if isinstance(by, (int, float)) else float(len(candidates) * 100)
            candidates.append((cy, text, h))
        if not candidates:
            return []
        candidates.sort(key=lambda item: item[0])
        merge_gap = max(12.0, 0.04 * float(frame_height or 720.0))
        groups: list[tuple[float, list[str], object]] = []
        for cy, text, box in candidates:
            if groups and abs(cy - groups[-1][0]) < merge_gap:
                groups[-1][1].append(text)
            else:
                groups.append((cy, [text], box))
        return [("".join(texts), box) for _cy, texts, box in groups]

    def _advise_single_character(self) -> bool:
        """在单个妮姬咨询详情页执行快速咨询或常规对话咨询。"""
        if self._detail_has_zero_quota():
            self._quota_exhausted_today = True
            self.log_info("检测到角色详情页咨询次数为 0/N，跳过本次咨询")
            return False
        if self.config.get("优先使用快速咨询", True):
            quick_clicked = self.confirm_click_ocr(
                "快速咨询",
                ["快速咨询"],
                _QUICK_ADVISE_ROI,
                harmless=False,
                wait_after=0.7,
                name="quick_advise",
            ) or self.confirm_click_ocr(
                "快速咨询",
                ["快速咨询"],
                NikkeROI.ADVISE_ACTION_BAR,
                harmless=False,
                wait_after=0.7,
                name="quick_advise_bar",
            )
            if quick_clicked:
                if self.has_ocr(
                    NikkeROI.POPUP_CENTER_DIALOG,
                    _INQUIRY_DONE_KEYWORDS,
                    name="quick_advise_already_done",
                ):
                    return False
                for _ in range(2):
                    if self.has_ocr(_FULL_SCREEN, ["好感度提升", "追加能力值"], name="quick_advise_up"):
                        break
                    if not self.confirm_click_ocr(
                        "确认快速咨询",
                        ["确认", "确定"],
                        NikkeROI.POPUP_CENTER_DIALOG,
                        harmless=False,
                        wait_after=0.7,
                        name="quick_advise_confirm",
                    ):
                        break
                self._handle_affinity_rankup(_AFFINITY_RANKUP_ROI1, max_clicks=3)
                self.dismiss_popups_until_clear(max_rounds=2)
                return True

        char_name = self._read_detail_character_name()
        normal_clicked = self.confirm_click_ocr(
            "常规咨询",
            ["咨询"],
            _BASE_ADVISE_ROI,
            harmless=False,
            wait_after=0.7,
            name="normal_advise",
        ) or self.confirm_click_ocr(
            "常规咨询",
            ["咨询"],
            NikkeROI.ADVISE_ACTION_BAR,
            harmless=False,
            wait_after=0.7,
            name="normal_advise_bar",
        )
        if not normal_clicked:
            return False

        if self.has_ocr(
            NikkeROI.POPUP_CENTER_DIALOG,
            _INQUIRY_DONE_KEYWORDS,
            name="normal_advise_already_done",
        ):
            return False

        if self.has_ocr(_START_INQUIRY_ROI, ["是否对", "进行咨询"], name="advise_start_prompt") or (
            self.has_ocr(_CONFIRM_INQUIRY2_ROI, ["确认", "确定"], name="advise_confirm2_peek")
        ):
            if not self.confirm_click_ocr(
                "确认进入咨询对话",
                ["确认", "确定"],
                _CONFIRM_INQUIRY2_ROI,
                harmless=False,
                wait_after=0.7,
                name="normal_advise_confirm2",
            ):
                self.confirm_click_ocr(
                    "确认进入咨询对话",
                    ["确认", "确定"],
                    NikkeROI.POPUP_CENTER_DIALOG,
                    harmless=False,
                    wait_after=0.7,
                    name="normal_advise_confirm",
                )
        else:
            self.confirm_click_ocr(
                "确认进入咨询对话",
                ["确认", "确定"],
                NikkeROI.POPUP_CENTER_DIALOG,
                harmless=False,
                wait_after=0.7,
                name="normal_advise_confirm",
            )

        single_since: float | None = None
        answered = False
        for _ in range(30):
            frame = self.watch_frame(self.capture_frame())
            if self.has_ocr(_FULL_SCREEN, ["好感度提升", "追加能力值"], name="advise_affinity_up"):
                self._handle_affinity_rankup(_AFFINITY_RANKUP_ROI1, max_clicks=3)
                break

            heart_box = self.find_feature_in_roi(_ADVISE_HEART_FEATURE, box=_ADVISE_OPTION_MARKS_ROI)
            if heart_box is not None:
                self.notify_pressed()
                self.click_box(heart_box)
                self._wait_step(0.6)
                answered = True
                single_since = None
                continue

            option_hits = self.ocr_in_roi(NikkeROI.ADVISE_DIALOG_CHOICES, name="advise_dialog_options")
            fh = float(getattr(frame, "shape", (720,))[0] or 720) if frame is not None else 720.0
            grouped_options = self._cluster_dialog_options(option_hits, fh) if not answered else []
            if len(grouped_options) >= 2:
                option_texts = [opt[0] for opt in grouped_options[:2]]
                choice_idx, reason = default_advise_db().choose_best_option(char_name, option_texts)
                picked_idx = choice_idx if choice_idx is not None else 0
                self.log_info(
                    f"咨询选项识别 [{char_name or '未知'}]: {option_texts} -> 选择第 {picked_idx + 1} 项 ({reason})"
                )
                self.notify_pressed()
                self.click_box(grouped_options[picked_idx][1])
                self._wait_step(0.6)
                answered = True
                single_since = None
                self.click_ocr(["SKIP", "跳过"], NikkeROI.POPUP_TOP_RIGHT_CLOSE, wait_after=0.5, name="advise_skip")
                continue
            if len(grouped_options) == 1:
                now = self._now() if callable(getattr(self, "_now", None)) else time.monotonic()
                if single_since is None:
                    single_since = now
                    self._wait_step(0.35)
                    continue
                if now - single_since >= 0.8:
                    self.notify_pressed()
                    self.click_box(grouped_options[0][1])
                    self._wait_step(0.6)
                    single_since = None
                    continue
            else:
                single_since = None

            if self.has_ocr(_FULL_SCREEN, ["自动", "记录"], name="advise_chat_active"):
                self.notify_pressed()
                self.click_relative(_CHAT_CHOICE_REL[0], _CHAT_CHOICE_REL[1])
                self._wait_step(0.5)
                continue
            if self.click_ocr(["SKIP", "跳过"], NikkeROI.POPUP_TOP_RIGHT_CLOSE, wait_after=0.5, name="advise_skip"):
                break
            break

        self.dismiss_popups_until_clear(max_rounds=2)
        return True

    def _exit_to_prev_page(self, label: str) -> None:
        if not self.confirm_click_feature_or_ocr(
            label,
            "nav_back_btn",
            ["返回"],
            NikkeROI.TOP_LEFT_BACK,
            harmless=True,
            wait_after=0.6,
        ):
            self.click_ocr(["关闭"], NikkeROI.POPUP_TOP_RIGHT_CLOSE, wait_after=0.5, name="advise_close_fallback")

    def _gift_single_character(self) -> bool:
        """向当前妮姬赠送 1 次基础好感礼物，若已达好感上限则安全退出。"""
        self._set_step("赠送好感礼物")
        opened = self.confirm_click_feature_or_ocr(
            "打开送礼面板",
            "advise_gift_btn",
            ["送礼", "赠送礼物"],
            NikkeROI.ADVISE_ACTION_BAR,
            harmless=True,
            wait_after=0.6,
        )
        if not opened:
            gift_btn = self.find_feature_in_roi("advise_gift_btn")
            if gift_btn is not None:
                self.notify_pressed()
                self.click_box(gift_btn)
                self._wait_step(0.6)
                opened = True
            else:
                opened = self.confirm_click_ocr(
                    "打开送礼面板",
                    ["送礼", "赠送礼物"],
                    NikkeROI.FULL_CENTER,
                    harmless=True,
                    wait_after=0.6,
                    name="advise_gift_ocr_full",
                )
        if not opened:
            return False

        if self.has_ocr(_HIGHEST_AFFINITY_ROI, ["最高等级", "彼此的唯一"], name="advise_highest_affinity"):
            self.log_info("当前妮姬好感度已达上限，跳过送礼")
            self._exit_to_prev_page("退出送礼界面")
            return False

        if not (
            self.has_ocr(_GIFT_HEADER_ROI, ["送礼"], name="advise_gift_header")
            or self.has_ocr(NikkeROI.MODAL_TOP_HEADER, ["送礼"], name="advise_gift_modal_header")
            or self.has_ocr(NikkeROI.POPUP_CENTER_DIALOG, ["赠送", "送礼"], name="advise_gift_dialog")
        ):
            self._exit_to_prev_page("退出送礼界面")
            return False

        selected = False
        for feat in _GIFT_ITEM_FEATURES:
            hit = self.find_feature_in_roi(feat)
            if hit is not None:
                self.notify_pressed()
                self.click_box(hit)
                self._wait_step(0.4)
                selected = True
                break
        if not selected:
            self.notify_pressed()
            self.click_box(self.roi(_DEFAULT_GIFT_SLOT_ROI, name="advise_default_gift_slot"))
            self._wait_step(0.4)

        sent = False
        send_hit = self.find_feature_in_roi("advise_gift_send")
        if send_hit is not None:
            self.notify_pressed()
            self.click_box(send_hit)
            self._wait_step(0.6)
            sent = True
        else:
            sent = self.confirm_click_ocr(
                "确认赠送礼物",
                ["赠送", "确认"],
                NikkeROI.POPUP_CENTER_DIALOG,
                harmless=False,
                wait_after=0.7,
                name="advise_gift_send_ocr",
            )

        if sent:
            self.confirm_click_ocr(
                "确认送礼完成",
                ["确认", "确定"],
                NikkeROI.POPUP_CENTER_DIALOG,
                harmless=False,
                wait_after=0.6,
                name="advise_gift_claim_confirm",
            )
            self._handle_affinity_rankup(_AFFINITY_RANKUP_ROI2, max_clicks=5)
            self.dismiss_popups_until_clear(max_rounds=2)
            self.log_info("已完成日常好感送礼")

        self._exit_to_prev_page("退出送礼界面")
        return sent

    def _run_direct_character_loop(self, max_count: int) -> int:
        """直连单角色咨询页兜底流程（兼容旧版直接进入咨询详情页的单测）。"""
        completed = 0
        for idx in range(max_count):
            self.watch_frame(self.capture_frame())
            if self._advise_single_character():
                completed += 1
                self.log_info(f"完成第 {completed} 位妮姬咨询")
            else:
                self.log_info(f"第 {idx + 1} 轮未检测到剩余可咨询次数，结束咨询流程")
                break
        if self.config.get("顺带赠送 1 次好感礼物", False):
            self._gift_single_character()
        return completed

    def _on_advise_list_page(self) -> bool:
        has_list_header = self.has_ocr(NikkeROI.MODAL_TOP_HEADER, ["咨询"], name="advise_list_header_check")
        has_batch_btn = self.has_ocr(_BATCH_BTN_ROI, ["批量咨询"], name="advise_batch_btn_check")
        has_char_bar = self.has_ocr(
            NikkeROI.ADVISE_ACTION_BAR,
            ["快速咨询", "赠送礼物", "送礼"],
            name="advise_char_bar_check",
        )
        return has_batch_btn or (has_list_header and not has_char_bar)

    def _in_character_advise_page(self) -> bool:
        return (
            self.has_ocr(_QUICK_ADVISE_ROI, ["快速咨询"], name="char_quick_check")
            or self.has_ocr(_BASE_ADVISE_ROI, ["咨询"], name="char_base_check")
            or self.has_ocr(
                NikkeROI.ADVISE_ACTION_BAR,
                ["快速咨询", "咨询", "赠送礼物", "送礼"],
                name="char_action_bar_check",
            )
            or self.find_feature_in_roi("advise_gift_btn") is not None
        )

    def run(self) -> bool:
        self.log_info("开始执行：妮姬咨询与好感送礼")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过妮姬咨询", overwrite_why=False)
            return False

        self._set_step("进入妮姬列表")
        in_nikke = self.enter_page(
            "nikke",
            lambda: self.click_feature_or_ocr(
                "lobby_nikke_nav",
                ["妮姬"],
                NikkeROI.LOBBY_BOTTOM_NAV,
                wait_after=0.3,
            ),
            target_check=lambda _fr: (
                self.has_ocr(
                    NikkeROI.NIKKE_LIST_TOP_BAR,
                    ["咨询", "全部", "重置"],
                    name="nikke_page_check",
                )
                or self.has_ocr(NikkeROI.LOBBY_TOP_RIGHT, ["咨询"], name="nikke_page_check")
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入妮姬列表",
            harmless=True,
        )
        if not in_nikke:
            self._preserve_failure_context("未能进入妮姬列表界面")
            self.back_to_lobby()
            return False

        self._set_step("进入妮姬咨询界面")
        # nikke_advise_entry 原模板误截了筛选栏 I/II/III，直接用“咨询”OCR 定位（优先上方功能栏，兜底全屏安全区域）
        def _click_advise_entry() -> bool:
            if self.click_ocr(
                ["咨询"],
                NikkeROI.NIKKE_LIST_TOP_BAR,
                wait_after=0.4,
                name="nikke_advise_entry",
            ):
                return True
            self._wait_step(0.4)
            return self.click_ocr(
                ["咨询"],
                (0.06, 0.04, 0.98, 0.90),
                wait_after=0.4,
                name="nikke_advise_entry",
            )

        in_advise = self.enter_page(
            "advise",
            _click_advise_entry,
            target_check=lambda _fr: (
                self.has_ocr(NikkeROI.MODAL_TOP_HEADER, ["咨询"], name="advise_list_header")
                or self.has_ocr(_BATCH_BTN_ROI, ["批量咨询"], name="advise_batch_btn")
                or self.has_ocr(
                    NikkeROI.ADVISE_ACTION_BAR,
                    ["快速咨询", "咨询", "赠送礼物", "送礼"],
                    name="advise_page_check",
                )
            ),
            before_check=lambda _fr: self.has_ocr(
                NikkeROI.NIKKE_LIST_TOP_BAR,
                ["咨询", "全部", "重置"],
                name="nikke_page_check",
            ),
            label="进入妮姬咨询界面",
            harmless=True,
            timeout=11.0,
        )
        if not in_advise:
            self.log_info("未定位到咨询入口")
            self._preserve_failure_context("未定位到妮姬咨询入口或未能进入咨询界面")
            self.back_to_lobby()
            return False

        max_count = max(1, int(self.config.get("每日咨询最大处理人数", 5)))
        want_gift = bool(self.config.get("顺带赠送 1 次好感礼物", False))
        completed = 0

        if not self._on_advise_list_page():
            self._set_step("单人咨询与送礼")
            self._run_direct_character_loop(max_count)
            self._set_step("返回大厅")
            return self.back_to_lobby()

        times_exhausted = bool(getattr(self, "_quota_exhausted_today", False))
        if self.config.get("优先使用批量咨询", True):
            batch_status, batch_done = self._run_batch_advise()
            if batch_done:
                completed += 1
                times_exhausted = times_exhausted or bool(getattr(self, "_quota_exhausted_today", False))
            elif batch_status == "no_times":
                times_exhausted = True

        if not times_exhausted:
            times_exhausted = self._has_zero_quota_remaining()
        if times_exhausted:
            self.log_info("批量咨询后今日咨询次数已用尽 (0/N)，跳过顶部收藏手动咨询")

        # 顶部收藏前 3 名无法批量咨询的妮姬（支持手动咨询 + 可选送礼）
        if not times_exhausted or want_gift:
            for idx, slot_box in enumerate(_TOP_FAVORITE_SLOTS):
                if completed >= max_count and not want_gift:
                    break
                if not times_exhausted and self._has_zero_quota_remaining():
                    times_exhausted = True
                    self.log_info("今日咨询次数已用尽 (0/N)，停止继续尝试收藏妮姬")
                    if not want_gift:
                        break
                self.watch_frame(self.capture_frame())
                self._set_step(f"咨询顶部收藏妮姬 {idx + 1}/{len(_TOP_FAVORITE_SLOTS)}")
                self.notify_pressed()
                self.click_box(self.roi(slot_box, name=f"advise_favorite_nikke_{idx + 1}"))
                self._wait_step(0.7)
                if not self._in_character_advise_page():
                    continue
                if not times_exhausted and completed < max_count and self._advise_single_character():
                    completed += 1
                    self.log_info(f"完成顶部收藏第 {idx + 1} 位妮姬咨询")
                if getattr(self, "_quota_exhausted_today", False):
                    times_exhausted = True
                if want_gift:
                    self._gift_single_character()
                self._exit_to_prev_page("返回咨询列表")
                if times_exhausted and not want_gift:
                    break

        self._set_step("返回大厅")
        return self.back_to_lobby()
