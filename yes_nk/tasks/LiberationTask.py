"""更生馆（解放任务）每日点数收取任务（闭环状态机版）。"""

from __future__ import annotations

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


def _box(x: int, y: int, w: int, h: int) -> NormalizedBox:
    return (x / 1280.0, y / 720.0, (x + w) / 1280.0, (y + h) / 720.0)


# MaaNikke v2.4.2 (1280x720) gengshengguan.json 归一化 ROI
_FULL_SCREEN: NormalizedBox = (0.0, 0.0, 1.0, 1.0)
_LIBERATION_ENTRY_ROI: NormalizedBox = _box(1, 52, 147, 68)
_NEW_GS_CHAR_ROI: NormalizedBox = _box(366, 495, 530, 217)
_LIBERATION_HELP_ROI: NormalizedBox = (0.35, 0.20, 0.66, 0.78)
_LIBERATION_ELEVATOR_ROI: NormalizedBox = (0.34, 0.30, 0.66, 0.68)
_LIBERATION_FINISH_FEATURES: tuple[str, ...] = (
    "liberation_yes_purple",
    "liberation_yes_yellow",
    "liberation_yes_blue",
)
_UNSAFE_CONFIRM_KEYWORDS: tuple[str, ...] = ("珠宝", "钻石", "刷新", "更换")


class LiberationTask(BaseNikkeTask):
    frozen_retry = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "更生馆每日进度领取"
        self.description = "通过妮姬界面左上角进入更生馆，收取已完成的解放任务点数，严禁消耗珠宝刷新任务。"

    def _is_liberation_page(self, _fr=None) -> bool:
        if self.has_ocr(
            NikkeROI.LIBERATION_TASKS_AREA,
            ["完成", "领取", "更换任务", "任务"],
            name="liberation_page_check",
        ):
            return True
        if self.has_ocr(NikkeROI.MODAL_TOP_HEADER, ["更生", "更生馆"], name="liberation_header_check"):
            return True
        return any(self.find_feature_in_roi(feat) is not None for feat in _LIBERATION_FINISH_FEATURES)

    def _dismiss_help_or_ride_elevator(self) -> bool:
        """处理更生馆“关于【更生】”帮助弹窗与电梯中转屏。"""
        if self.has_ocr(
            _LIBERATION_HELP_ROI,
            ["关于【更生】", "进入探索的方法", "进入探索的必要条件"],
            name="liberation_help_check",
        ):
            self.log_info("检测到「关于【更生】」帮助弹窗，关闭后继续进入更生馆")
            close_x = self._find_any_popup_close_x()
            self.notify_pressed()
            if close_x is not None:
                self.click_box(close_x)
            else:
                self.click_relative(0.62, 0.25)
            self._wait_step(0.6)
            return True

        if not self._is_liberation_page() and self.has_ocr(
            _LIBERATION_ELEVATOR_ROI,
            ["REHAB", "ARRIVING", "E.L.V.T", "更生"],
            name="liberation_elevator_check",
        ):
            self.log_info("处于更生馆电梯中转界面，点击中央转盘进入探索界面")
            self.notify_pressed()
            self.click_relative(0.50, 0.50)
            self._wait_step(1.2)
            return True

        return False

    def _liberation_or_transition_visible(self, _fr=None) -> bool:
        return (
            self._is_liberation_page(_fr)
            or self.has_ocr(
                _LIBERATION_HELP_ROI,
                ["关于【更生】", "进入探索的方法", "进入探索的必要条件"],
                name="liberation_help_check",
            )
            or self.has_ocr(
                _LIBERATION_ELEVATOR_ROI,
                ["REHAB", "ARRIVING", "E.L.V.T"],
                name="liberation_elevator_check",
            )
        )

    def _enter_liberation(self) -> bool:
        in_nikke = self.enter_page(
            "nikke",
            lambda: self.click_feature_or_ocr(
                "lobby_nikke_nav",
                ["妮姬"],
                NikkeROI.LOBBY_BOTTOM_NAV,
                wait_after=0.4,
            ),
            target_check=lambda _fr: (
                self.has_ocr(
                    NikkeROI.NIKKE_LIST_TOP_BAR,
                    ["咨询", "全部", "重置"],
                    name="nikke_page_check",
                )
                or self.has_ocr(NikkeROI.LOBBY_TOP_RIGHT, ["咨询"], name="nikke_page_check")
                or self.has_ocr(_LIBERATION_ENTRY_ROI, ["更生", "更生馆"], name="nikke_liberation_entry_peek")
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入妮姬列表",
            harmless=True,
        )
        entered = False
        if in_nikke:
            entered = bool(
                self.enter_page(
                    "liberation",
                    lambda: self.click_ocr(
                        ["更生", "更生馆"],
                        _LIBERATION_ENTRY_ROI,
                        wait_after=1.2,
                        name="intogengshengguan",
                    ),
                    target_check=self._liberation_or_transition_visible,
                    label="从妮姬页面进入更生馆",
                    harmless=True,
                )
            )

        # 可选兜底：若部分环境未进入妮姬界面，再尝试大厅左上角旧入口
        if not entered:
            entered = bool(
                self.enter_page(
                    "liberation",
                    lambda: self.click_feature_or_ocr(
                        "lobby_liberation_icon",
                        ["更生馆", "解放"],
                        NikkeROI.LOBBY_TOP_LEFT,
                        wait_after=0.6,
                    ),
                    target_check=self._liberation_or_transition_visible,
                    before_check=lambda fr: self.in_lobby(fr),
                    label="从大厅左上角进入更生馆（兜底）",
                    harmless=True,
                )
            )

        if not entered:
            return False

        for _ in range(4):
            if self._is_liberation_page():
                return True
            if not self._dismiss_help_or_ride_elevator():
                break
            self.watch_frame(self.capture_frame())
        return self._is_liberation_page()

    def _click_liberation_finish(self) -> bool:
        for feat in _LIBERATION_FINISH_FEATURES:
            hit = self.find_feature_in_roi(feat)
            if hit is not None:
                self.notify_pressed()
                self.click_box(hit)
                self._wait_step(0.8)
                return True
        return self.confirm_click_ocr(
            "领取更生馆进度",
            ["完成", "领取"],
            NikkeROI.LIBERATION_TASKS_AREA,
            harmless=True,
            wait_after=0.8,
            name="liberation_claim",
        )

    def _handle_new_char_confirm(self) -> None:
        dialog_hits = self.ocr_in_roi(NikkeROI.POPUP_CENTER_DIALOG, name="liberation_confirm_guard")
        joined = " ".join(str(getattr(item, "name", "") or "") for item in dialog_hits)
        if any(tok in joined for tok in _UNSAFE_CONFIRM_KEYWORDS):
            return
        self.click_ocr(
            ["确认"],
            _NEW_GS_CHAR_ROI,
            wait_after=0.6,
            name="new_gs_char_confirm",
        )

    def _handle_sudden_event(self) -> None:
        for _ in range(2):
            self.watch_frame(self.capture_frame())
            if self.click_ocr(
                ["跳过"],
                NikkeROI.POPUP_TOP_RIGHT_CLOSE,
                wait_after=0.6,
                name="liberation_suddenevent_skip",
            ):
                continue
            if self.click_ocr(
                ["跳过", "取消", "点击领取"],
                _FULL_SCREEN,
                wait_after=0.6,
                name="liberation_suddenevent_action",
            ):
                continue
            break

    def run(self) -> bool:
        self._done_already_note = ""
        self.log_info("开始执行：更生馆每日进度领取")
        if not self.ensure_in_lobby():
            return False

        if not self._enter_liberation():
            self.log_info("未检测到更生馆入口（可能已全部解放或未解锁）")
            self._done_already_note = "未检测到更生馆入口（可能已全部解放或未解锁），已跳过"
            self.back_to_lobby()
            return True

        claimed = 0
        for _ in range(3):
            self.watch_frame(self.capture_frame())
            if self._click_liberation_finish():
                self._handle_sudden_event()
                self._handle_new_char_confirm()
                self.dismiss_popups_until_clear(max_rounds=2)
                claimed += 1
            else:
                break

        self._handle_new_char_confirm()
        self.log_info(f"更生馆检查完毕，本次领取 {claimed} 项解放任务进度")
        return self.back_to_lobby()
