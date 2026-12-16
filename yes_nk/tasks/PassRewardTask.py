"""PASS（通行证）每日/赛季奖励领取任务（闭环状态机版）。"""

from __future__ import annotations

from typing import Any

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask

# MaaNikke 1280x720 通行证 (2pass / 3pass) 局部 ROI（兼容国服 1/2 条系统事件横幅下移）
PASS_2PASS_ROI: NormalizedBox = (0.84, 0.10, 0.94, 0.28)
PASS_3PASS_ROI: NormalizedBox = (0.84, 0.10, 0.94, 0.28)
PASS_3PASS_OPEN_ROI: NormalizedBox = (0.82, 0.10, 0.94, 0.28)
PASS_2PASS_DOT_ROI: NormalizedBox = (0.85, 0.08, 1.00, 0.34)
PASS_3PASS_DOTS_ROI: NormalizedBox = (0.85, 0.08, 1.00, 0.46)
PASS_TABS_ROI: NormalizedBox = (459.0 / 1280.0, 215.0 / 720.0, 823.0 / 1280.0, 257.0 / 720.0)
PASS_CLAIM_ALL_ROI: NormalizedBox = (472.0 / 1280.0, 648.0 / 720.0, 817.0 / 1280.0, 690.0 / 720.0)
PASS_REWARD_TAB_COLOR_ROI: NormalizedBox = (0.381, 0.305, 0.481, 0.339)
PASS_TASK_TAB_COLOR_ROI: NormalizedBox = (0.519, 0.305, 0.619, 0.339)
PASS_CLAIM_BTN_COLOR_ROI: NormalizedBox = (0.438, 0.924, 0.562, 0.956)
_PASS_TOAST_ROI: NormalizedBox = (0.25, 0.44, 0.75, 0.56)

_PASS_EXIT_POS: tuple[float, float] = (1070.0 / 1280.0, 552.0 / 720.0)
_DOT_TO_BANNER_DX: float = -75.0 / 1280.0
_DOT_TO_BANNER_DY: float = 26.0 / 720.0


class PassRewardTask(BaseNikkeTask):
    frozen_retry = True
    done_keys: dict[str, str] = {"pass_reward": "day"}

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "通行证 (PASS) 奖励领取"
        self.description = "从大厅右上/左侧通行证横幅逐一进入活跃 Pass（含 2pass/3pass 展开），一键领取任务积分与阶梯奖励。"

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

    def _is_pass_page(self) -> bool:
        return self.has_ocr(
            PASS_TABS_ROI,
            ["任务", "奖励", "通行证"],
            name="pass_page_check",
        ) or self.has_ocr(
            NikkeROI.MISSION_TABS,
            ["任务", "奖励", "通行证"],
            name="pass_page_check",
        )

    @staticmethod
    def _pass_blue_ratio(
        frame: Any,
        box: NormalizedBox,
        *,
        min_b: int = 140,
        min_diff: int = 40,
    ) -> float | None:
        try:
            import numpy as np
        except Exception:
            return None
        if not isinstance(frame, np.ndarray) or frame.ndim < 3:
            return None
        fh, fw = int(frame.shape[0]), int(frame.shape[1])
        if fh < 200 or fw < 300 or float(frame.std()) < 3.0:
            return None
        x1 = max(0, int(box[0] * fw))
        y1 = max(0, int(box[1] * fh))
        x2 = min(fw, int(box[2] * fw))
        y2 = min(fh, int(box[3] * fh))
        if x2 <= x1 + 4 or y2 <= y1 + 4:
            return None
        sub = frame[y1:y2, x1:x2]
        b = sub[:, :, 0].astype(np.int16)
        r = sub[:, :, 2].astype(np.int16)
        return float(((b > min_b) & ((b - r) > min_diff)).mean())

    @staticmethod
    def _pass_luma(frame: Any, box: NormalizedBox) -> float | None:
        try:
            import numpy as np
        except Exception:
            return None
        if not isinstance(frame, np.ndarray) or frame.ndim < 3:
            return None
        fh, fw = int(frame.shape[0]), int(frame.shape[1])
        if fh < 200 or fw < 300 or float(frame.std()) < 3.0:
            return None
        x1 = max(0, int(box[0] * fw))
        y1 = max(0, int(box[1] * fh))
        x2 = min(fw, int(box[2] * fw))
        y2 = min(fh, int(box[3] * fh))
        if x2 <= x1 + 4 or y2 <= y1 + 4:
            return None
        sub = frame[y1:y2, x1:x2]
        return float(sub[:, :, :3].mean())

    @classmethod
    def _active_pass_tab(cls, frame: Any) -> str | None:
        rew = cls._pass_blue_ratio(frame, PASS_REWARD_TAB_COLOR_ROI)
        tsk = cls._pass_blue_ratio(frame, PASS_TASK_TAB_COLOR_ROI)
        if rew is None or tsk is None:
            return None
        if rew >= 0.35 and tsk < 0.20:
            return "reward"
        if tsk >= 0.35 and rew < 0.20:
            return "task"
        rew_luma = cls._pass_luma(frame, PASS_REWARD_TAB_COLOR_ROI)
        tsk_luma = cls._pass_luma(frame, PASS_TASK_TAB_COLOR_ROI)
        if rew_luma is not None and tsk_luma is not None:
            if rew_luma <= 85.0 and tsk_luma >= 175.0:
                return "reward"
            if tsk_luma <= 85.0 and rew_luma >= 175.0:
                return "task"
        return None

    @classmethod
    def _is_pass_claim_all_lit(cls, frame: Any) -> bool | None:
        """实机通行证页确认「全部领取」有色高亮（非灰色禁用态）才点；纯色测试帧安全返回 None。"""
        if cls._active_pass_tab(frame) is None:
            return None
        ratio = cls._pass_blue_ratio(frame, PASS_CLAIM_BTN_COLOR_ROI, min_b=170, min_diff=70)
        if ratio is None:
            return None
        if ratio >= 0.25:
            return True
        try:
            import numpy as np

            fh, fw = int(frame.shape[0]), int(frame.shape[1])
            x1 = max(0, int(PASS_CLAIM_BTN_COLOR_ROI[0] * fw))
            y1 = max(0, int(PASS_CLAIM_BTN_COLOR_ROI[1] * fh))
            x2 = min(fw, int(PASS_CLAIM_BTN_COLOR_ROI[2] * fw))
            y2 = min(fh, int(PASS_CLAIM_BTN_COLOR_ROI[3] * fh))
            sub = frame[y1:y2, x1:x2, :3]
            if sub.size > 0:
                chroma = float((sub.max(axis=2).astype(np.int16) - sub.min(axis=2).astype(np.int16)).mean())
                if chroma >= 25.0:
                    return True
                gray = sub.mean(axis=2)
                dark_ratio = float((gray <= 55.0).mean())
                return float(gray.mean()) <= 95.0 and float(gray.std()) >= 35.0 and dark_ratio >= 0.45
        except Exception:
            pass
        return False

    def _dismiss_pass_toast_if_present(self) -> bool:
        if self.has_ocr(_PASS_TOAST_ROI, ["已获得", "获得"], name="pass_points_toast"):
            self.notify_pressed()
            self.click_relative(0.50, 0.50)
            self._wait_step(0.5)
            return True
        return False

    def _dismiss_pass_claim_feedback(self) -> None:
        frame = self._peek_latest_frame()
        if self._active_pass_tab(frame) is None:
            if not self.click_ocr(
                ["点击领取奖励", "点击领取"],
                (0.24, 0.45, 0.76, 0.92),
                wait_after=0.6,
                name="pass_reward_claim_overlay",
            ):
                self.dismiss_transient_popups(max_rounds=2)
            return
        self._dismiss_pass_toast_if_present()

    def _switch_pass_tab(self, target_tab: str, label: str, keywords: list[str]) -> bool:
        tapped_toast = False
        for attempt in range(3):
            clicked = self.confirm_click_ocr(
                label,
                keywords,
                PASS_TABS_ROI,
                harmless=True,
                wait_after=0.5,
            ) or self.confirm_click_ocr(
                label,
                keywords,
                NikkeROI.MISSION_TABS,
                harmless=True,
                wait_after=0.5,
            )
            if not clicked:
                return False
            fresh = self.watch_frame(self.capture_frame())
            if fresh is None:
                fresh = self._peek_latest_frame()
            active = self._active_pass_tab(fresh)
            if active is None or active == target_tab:
                return True
            if not tapped_toast:
                tapped_toast = True
                if self._dismiss_pass_toast_if_present():
                    continue
            if attempt < 2:
                self._timed_sleep(0.4)
        return self._active_pass_tab(self._peek_latest_frame()) == target_tab

    def _claim_active_pass_modal(self) -> int:
        self._set_step("领取通行证积分与奖励")
        claimed_tabs = 0
        if self._switch_pass_tab("task", "切换通行证任务页", ["任务", "每日任务"]):
            if self._is_pass_claim_all_lit(self._peek_latest_frame()) is not False and (
                self.confirm_click_ocr(
                    "领取通行证任务积分",
                    ["全部领取", "一键领取", "领取"],
                    PASS_CLAIM_ALL_ROI,
                    harmless=True,
                    wait_after=0.6,
                )
                or self.confirm_click_ocr(
                    "领取通行证任务积分",
                    ["全部领取", "一键领取"],
                    NikkeROI.BOTTOM_ACTION_BAR,
                    harmless=True,
                    wait_after=0.6,
                )
            ):
                self.log_info("已领取通行证任务积分")
                self._dismiss_pass_claim_feedback()
                claimed_tabs += 1

        if self._switch_pass_tab("reward", "切换通行证奖励页", ["奖励", "通行证奖励"]):
            if self._is_pass_claim_all_lit(self._peek_latest_frame()) is not False and (
                self.confirm_click_ocr(
                    "领取通行证阶梯奖励",
                    ["全部领取", "一键领取", "领取"],
                    PASS_CLAIM_ALL_ROI,
                    harmless=True,
                    wait_after=0.6,
                )
                or self.confirm_click_ocr(
                    "领取通行证阶梯奖励",
                    ["全部领取", "一键领取"],
                    NikkeROI.BOTTOM_ACTION_BAR,
                    harmless=True,
                    wait_after=0.6,
                )
            ):
                self.log_info("已领取通行证阶梯奖励")
                self._dismiss_pass_claim_feedback()
                claimed_tabs += 1

        return claimed_tabs

    def _close_pass_modal(self) -> None:
        close_x = self._find_any_popup_close_x()
        if close_x is not None:
            self.notify_pressed()
            self.click_box(close_x)
            self._wait_step(0.4)
        elif self._is_pass_page():
            self.close_popup_by_blank(
                lambda: not self._is_pass_page(),
                x=_PASS_EXIT_POS[0],
                y=_PASS_EXIT_POS[1],
                attempts=2,
                wait_timeout=1.5,
            )
        self.dismiss_popups_until_clear(max_rounds=2)
        self.ensure_in_lobby()

    def _find_red_dots_by_color(self, box: NormalizedBox) -> list[Any]:
        """实帧下通过 BGR 高饱和红点像素检出通行证卡片右上角全部红点并按纵坐标排序。"""
        frame = self._peek_latest_frame()
        try:
            import cv2
            import numpy as np
        except Exception:
            return []
        if not isinstance(frame, np.ndarray) or frame.ndim < 3:
            return []
        fh, fw = int(frame.shape[0]), int(frame.shape[1])
        x1 = max(0, int(box[0] * fw))
        y1 = max(0, int(box[1] * fh))
        x2 = min(fw, int(box[2] * fw))
        y2 = min(fh, int(box[3] * fh))
        if x2 <= x1 + 4 or y2 <= y1 + 4:
            return []
        sub = frame[y1:y2, x1:x2]
        b = sub[:, :, 0].astype(np.int16)
        g = sub[:, :, 1].astype(np.int16)
        r = sub[:, :, 2].astype(np.int16)
        mask = ((r >= 195) & ((r - b) >= 115) & ((r - g) >= 85)).astype(np.uint8) * 255
        num, _labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, connectivity=8)
        from yes_nk.tasks.BaseNikkeTask import _SimpleBox

        dots: list[Any] = []
        for idx in range(1, int(num)):
            sx, sy, sw, sh, area = stats[idx]
            if not (16 <= area <= 450 and 4 <= sw <= 26 and 4 <= sh <= 26):
                continue
            gx = x1 + int(sx)
            gy = y1 + int(sy)
            dots.append(
                _SimpleBox(
                    gx,
                    gy,
                    int(sw),
                    int(sh),
                    confidence=0.85,
                    name="pass_red_dot_color",
                )
            )
        dots.sort(key=lambda d: (int(d.y), int(d.x)))
        return dots

    def _find_red_dot_by_color(self, box: NormalizedBox) -> Any:
        dots = self._find_red_dots_by_color(box)
        return dots[0] if dots else None

    def _find_all_red_dots(self, box: NormalizedBox) -> list[Any]:
        """合并颜色检出与模板匹配，返回去重并按纵坐标排序的通行证红点列表。"""
        dots: list[Any] = list(self._find_red_dots_by_color(box))
        for feat in ("ui_red_dot2", "ui_red_dot"):
            cand = self.find_feature_in_roi(feat, box=box, threshold=0.68)
            if cand is None:
                continue
            bx = getattr(cand, "x", None)
            by = getattr(cand, "y", None)
            if isinstance(bx, (int, float)) and isinstance(by, (int, float)):
                dup = any(
                    isinstance(getattr(ex, "x", None), (int, float))
                    and isinstance(getattr(ex, "y", None), (int, float))
                    and abs(float(ex.x) - float(bx)) <= 18.0
                    and abs(float(ex.y) - float(by)) <= 18.0
                    for ex in dots
                )
                if not dup:
                    dots.append(cand)
            elif not dots:
                dots.append(cand)
        dots.sort(key=lambda d: (int(getattr(d, "y", 0) or 0), int(getattr(d, "x", 0) or 0)))
        return dots

    def _find_red_dot(self, box: NormalizedBox) -> Any:
        dots = self._find_all_red_dots(box)
        return dots[0] if dots else None

    @staticmethod
    def _banner_signature(frame: Any, dot_hit: Any) -> Any:
        """裁取红点左侧通行证横幅主体并生成缩略指纹，用于重排后识别同一通行证。"""
        try:
            import cv2
            import numpy as np
        except Exception:
            return None
        if not isinstance(frame, np.ndarray) or frame.ndim < 3:
            return None
        fh, fw = int(frame.shape[0]), int(frame.shape[1])
        if fh < 200 or fw < 300:
            return None
        bx = getattr(dot_hit, "x", None)
        by = getattr(dot_hit, "y", None)
        if not (isinstance(bx, (int, float)) and isinstance(by, (int, float))):
            return None
        x1 = max(0, int(float(bx) - 0.105 * fw))
        x2 = max(x1 + 8, int(float(bx) - 0.004 * fw))
        y1 = max(0, int(float(by)))
        y2 = min(fh, int(float(by) + 0.068 * fh))
        if x2 <= x1 + 4 or y2 <= y1 + 4:
            return None
        crop = frame[y1:y2, x1:x2, :3]
        if float(crop.std()) < 3.0:
            return None
        return cv2.resize(crop, (36, 18), interpolation=cv2.INTER_AREA).astype(np.float32)

    @staticmethod
    def _banner_seen(sig_vec: Any, visited_banners: list[Any]) -> bool:
        try:
            import numpy as np
        except Exception:
            return False
        return any(
            float(np.abs(sig_vec - prev).mean()) < 14.0
            and float(np.abs(sig_vec[:, 20:] - prev[:, 20:]).mean()) < 17.0
            for prev in visited_banners
        )

    def _click_dot_entry(self, dot_hit: Any) -> None:
        """点击红点左侧对应的通行证横幅条目（兼容无坐标 mock）。"""
        bx = getattr(dot_hit, "x", None)
        by = getattr(dot_hit, "y", None)
        bw = getattr(dot_hit, "width", None)
        bh = getattr(dot_hit, "height", None)
        if all(isinstance(v, (int, float)) for v in (bx, by, bw, bh)):
            frame = self._peek_latest_frame()
            shape = getattr(frame, "shape", None)
            fw = float(shape[1]) if shape is not None and len(shape) >= 2 and shape[1] > 0 else 1280.0
            fh = float(shape[0]) if shape is not None and len(shape) >= 2 and shape[0] > 0 else 720.0
            cx = (float(bx) + float(bw) / 2.0) / fw + _DOT_TO_BANNER_DX
            cy = (float(by) + float(bh) / 2.0) / fh + _DOT_TO_BANNER_DY
            self.notify_pressed()
            self.click_relative(min(0.99, max(0.01, cx)), min(0.99, max(0.01, cy)))
            self._wait_step(0.4)
            return
        self.notify_pressed()
        self.click_box(dot_hit)
        self._wait_step(0.4)

    @staticmethod
    def _dot_signature(dot_hit: Any) -> tuple[int, int] | None:
        bx = getattr(dot_hit, "x", None)
        by = getattr(dot_hit, "y", None)
        if isinstance(bx, (int, float)) and isinstance(by, (int, float)):
            return (int(round(bx)), int(round(by)))
        return None

    def _claim_expanded_pass_entries(
        self,
        dot_roi: NormalizedBox,
        max_entries: int,
        *,
        ensure_expanded: Any = None,
    ) -> int:
        claimed_passes = 0
        last_sig: tuple[int, int] | None = None
        visited_slots: set[int] = set()
        visited_banners: list[Any] = []
        for idx in range(max_entries):
            if callable(ensure_expanded) and not ensure_expanded():
                break
            dots = self._find_all_red_dots(dot_roi)
            if not dots:
                break
            frame = self._peek_latest_frame()
            dot_hit = None
            sig: tuple[int, int] | None = None
            chosen_banner = None
            chosen_slot: int | None = None
            for cand in dots:
                cand_sig = self._dot_signature(cand)
                b_sig = self._banner_signature(frame, cand)
                if b_sig is not None:
                    if not self._banner_seen(b_sig, visited_banners):
                        dot_hit = cand
                        sig = cand_sig
                        chosen_banner = b_sig
                        break
                else:
                    # 无实帧/纯色测试帧下沿用坐标去重防止死循环
                    if idx > 0 and (cand_sig is None or cand_sig == last_sig):
                        continue
                    slot_bucket = int(round(cand_sig[1] / 60.0)) if cand_sig is not None else None
                    if idx > 0 and slot_bucket is not None and slot_bucket in visited_slots:
                        continue
                    dot_hit = cand
                    sig = cand_sig
                    chosen_slot = slot_bucket
                    break
            if dot_hit is None:
                break
            if chosen_banner is not None:
                visited_banners.append(chosen_banner)
            last_sig = sig
            if chosen_slot is not None:
                visited_slots.add(chosen_slot)

            self._set_step(f"打开第 {idx + 1} 个待领通行证")
            in_pass = self.enter_page(
                "pass",
                lambda dh=dot_hit: self._click_dot_entry(dh),
                target_check=lambda _fr: self._is_pass_page(),
                before_check=lambda fr: self.in_lobby(fr),
                label=f"打开第 {idx + 1} 个待领通行证",
                harmless=True,
                timeout=10.0,
            )
            if not in_pass:
                break
            self._claim_active_pass_modal()
            claimed_passes += 1
            self._close_pass_modal()
            if self.capture_frame() is None and sig is None:
                break
        return claimed_passes

    def _ensure_3pass_expanded(self) -> bool:
        if self.find_feature_in_roi("pass_3passopen", box=PASS_3PASS_OPEN_ROI) is not None:
            return True
        if self.find_feature_in_roi("pass_3pass", box=PASS_3PASS_ROI) is None:
            return False
        self.confirm_click_feature_or_ocr(
            "展开 3pass 通行证栏",
            "pass_3pass",
            ["PASS", "通行证"],
            PASS_3PASS_ROI,
            harmless=True,
            wait_after=0.5,
        )
        for _ in range(3):
            if self.find_feature_in_roi("pass_3passopen", box=PASS_3PASS_OPEN_ROI) is not None:
                return True
            self._timed_sleep(0.35)
        return False

    def _try_3pass_flow(self) -> int:
        if (
            self.find_feature_in_roi("pass_3pass", box=PASS_3PASS_ROI) is None
            and self.find_feature_in_roi("pass_3passopen", box=PASS_3PASS_OPEN_ROI) is None
        ):
            return 0

        return self._claim_expanded_pass_entries(
            PASS_3PASS_DOTS_ROI,
            max_entries=3,
            ensure_expanded=self._ensure_3pass_expanded,
        )

    def _try_2pass_flow(self) -> int:
        if self.find_feature_in_roi("pass_2pass", box=PASS_2PASS_ROI) is None:
            return 0
        self.confirm_click_feature_or_ocr(
            "点击 2pass 通行证入口",
            "pass_2pass",
            ["PASS", "通行证"],
            PASS_2PASS_ROI,
            harmless=True,
            wait_after=0.5,
        )
        return self._claim_expanded_pass_entries(PASS_2PASS_DOT_ROI, max_entries=2)

    def _try_ocr_pass_fallback(self) -> int:
        # 若前一流程点击后通行证弹窗已延迟弹出，先就地领取并关闭，绝不再点背景大厅入口把它关掉
        if self._is_pass_page():
            self._claim_active_pass_modal()
            self._close_pass_modal()
            return 1

        pass_keywords = ["MISSION", "PASS", "PSS", "SEASON", "SEAS0N", "通行证", "任务通行证"]
        pass_drawer = self.find_feature_in_roi("pass_3pass", box=PASS_3PASS_ROI)

        def _click_pass_entry() -> bool:
            if (
                self.click_ocr(
                    pass_keywords,
                    NikkeROI.LOBBY_PASS_BANNER,
                    wait_after=0.4,
                    name="lobby_pass_banner",
                )
                or self.click_ocr(
                    pass_keywords,
                    NikkeROI.LOBBY_TOP_RIGHT,
                    wait_after=0.4,
                    name="lobby_pass_banner_topright",
                )
                or self.click_ocr(
                    pass_keywords,
                    NikkeROI.LOBBY_LEFT_BANNERS,
                    wait_after=0.4,
                    name="lobby_pass_banner_left",
                )
            ):
                return True
            if pass_drawer is not None and self._find_red_dot(PASS_2PASS_DOT_ROI) is not None:
                bx = getattr(pass_drawer, "x", None)
                by = getattr(pass_drawer, "y", None)
                frame = self._peek_latest_frame()
                shape = getattr(frame, "shape", None)
                if isinstance(bx, (int, float)) and isinstance(by, (int, float)) and shape is not None and len(shape) >= 2 and shape[0] > 0 and shape[1] > 0:
                    cx = min(0.97, max(0.86, float(bx) / float(shape[1]) + 0.065))
                    cy = min(0.28, max(0.12, float(by) / float(shape[0]) + 0.01))
                    self.notify_pressed()
                    self.click_relative(cx, cy)
                    self._wait_step(0.4)
                    return True
            return False

        in_pass = self.enter_page(
            "pass",
            _click_pass_entry,
            target_check=lambda _fr: self._is_pass_page(),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入通行证 (PASS)",
            harmless=True,
            timeout=10.0,
        )
        if not in_pass:
            return 0
        self._claim_active_pass_modal()
        self._close_pass_modal()
        return 1

    def run(self) -> bool:
        self.log_info("开始执行：通行证 (PASS) 奖励领取")
        if self.is_period_done("pass_reward", "day"):
            self.log_info("今日通行证 (PASS) 奖励已领取，跳过")
            return True
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过通行证领取", overwrite_why=False)
            return False

        self._set_step("检查通行证入口")
        claimed_passes = self._try_3pass_flow()
        if claimed_passes == 0:
            claimed_passes = self._try_2pass_flow()
        if claimed_passes == 0:
            self._set_step("OCR 兜底查找通行证")
            claimed_passes = self._try_ocr_pass_fallback()

        if claimed_passes == 0:
            self.log_info("未检测到可领取通行证入口（可能当前无活跃通行证或无红点奖励）")
            self.mark_period_done("pass_reward", "day")
            self._set_step("返回大厅")
            self.back_to_lobby()
            return True

        self.log_info(f"通行证奖励领取完成，共处理 {claimed_passes} 个通行证")
        self.mark_period_done("pass_reward", "day")
        self._set_step("返回大厅")
        return self.back_to_lobby()
