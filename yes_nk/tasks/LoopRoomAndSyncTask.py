"""前哨基地同步器与循环室升级任务（闭环状态机版）。"""

from __future__ import annotations

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


def _box(x: int, y: int, w: int, h: int) -> NormalizedBox:
    return (x / 1280.0, y / 720.0, (x + w) / 1280.0, (y + h) / 720.0)


# MaaNikke v2.4.2 (1280x720) looproomandsync.json 归一化 ROI
_COMMAND_CENTER_ROI: NormalizedBox = _box(597, 606, 92, 51)
_OUTPOST_ENTER_BTN_ROI: NormalizedBox = _box(636, 645, 186, 73)
_LOOP_UPGRADE_ROI: NormalizedBox = _box(1106, 645, 168, 63)
_SYNC_ENHANCE_TAB_ROI: NormalizedBox = _box(573, 110, 127, 103)
_SYNC_BOX_TOGGLE_ROI: NormalizedBox = _box(768, 406, 22, 9)
_SYNC_AUTO_CHOOSE_ROI: NormalizedBox = _box(533, 532, 117, 50)
_SYNC_START_ENHANCE_ROI: NormalizedBox = _box(649, 529, 152, 53)
_SYNC_RESULT_ROI: NormalizedBox = _box(465, 247, 358, 166)
_SYNC_CLAIM_CONFIRM_ROI: NormalizedBox = _box(497, 398, 297, 110)
_SYNC_X_ROI: NormalizedBox = _box(776, 86, 43, 36)
_SYNC_BACK2_ROI: NormalizedBox = _box(486, 663, 138, 43)
_OUTPOST_DOCK_ROI: NormalizedBox = (0.34, 0.79, 0.66, 0.99)
_OUTPOST_POPUP_CLOSE_ROI: NormalizedBox = (0.36, 0.90, 0.51, 0.99)


class LoopRoomAndSyncTask(BaseNikkeTask):
    frozen_retry = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "同步器与循环室升级"
        self.description = (
            "进入前哨基地升级循环室研究与同步器等级，默认不自动消耗时间资源箱，防止误耗囤积箱子。"
        )
        self.default_config.update(
            {
                "升级循环室": True,
                "升级同步器": True,
                "允许使用时间盒子道具": False,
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

    def _in_outpost_facilities(self, _fr=None) -> bool:
        return (
            self.has_ocr(_COMMAND_CENTER_ROI, ["指挥中心"], name="outpost_command_center_check")
            or self.find_feature_in_roi("outpost_loop_room_icon", box=NikkeROI.OUTPOST_FACILITIES)
            is not None
            or self.find_feature_in_roi("outpost_sync_device_icon", box=NikkeROI.OUTPOST_FACILITIES)
            is not None
            or self.has_ocr(
                NikkeROI.OUTPOST_FACILITIES,
                ["循环室", "同步器", "指挥中心"],
                name="outpost_facilities_check",
            )
            or self.has_ocr(
                _OUTPOST_DOCK_ROI,
                ["循环室", "同步器", "指挥中心"],
                name="outpost_dock_check",
            )
        )

    def _exit_facility_to_outpost(self, label: str) -> None:
        self.confirm_click_feature_or_ocr(
            label,
            "nav_back_btn",
            ["返回"],
            NikkeROI.TOP_LEFT_BACK,
            harmless=True,
            wait_after=0.8,
        )
        if not self._in_outpost_facilities():
            if not self.click_ocr(
                ["返回", "关闭"],
                _SYNC_BACK2_ROI,
                wait_after=0.8,
                name="facility_back_bottom",
            ):
                self.click_ocr(
                    ["返回", "关闭"],
                    NikkeROI.TOP_LEFT_BACK,
                    wait_after=0.8,
                    name="facility_back_top",
                )
        if self.has_ocr(_OUTPOST_POPUP_CLOSE_ROI, ["关闭"], name="outpost_building_popup_close"):
            self.click_ocr(
                ["关闭"],
                _OUTPOST_POPUP_CLOSE_ROI,
                wait_after=0.5,
                name="outpost_building_popup_close_btn",
            )

    def _click_outpost_enter(self, label: str) -> bool:
        return self.confirm_click_ocr(
            label,
            ["进入"],
            _OUTPOST_ENTER_BTN_ROI,
            harmless=True,
            wait_after=1.2,
            name="outpost_facility_enter",
        ) or self.confirm_click_ocr(
            label,
            ["进入"],
            NikkeROI.BOTTOM_ACTION_BAR,
            harmless=True,
            wait_after=1.2,
            name="outpost_facility_enter_bar",
        )

    def _run_loop_room(self) -> None:
        self._set_step("升级循环室研究")
        clicked_icon = self.confirm_click_feature_or_ocr(
            "选中循环室",
            "outpost_loop_room_icon",
            ["循环室", "研究"],
            NikkeROI.OUTPOST_FACILITIES,
            harmless=True,
            wait_after=0.6,
        ) or self.confirm_click_ocr(
            "选中循环室(底栏)",
            ["循环室"],
            _OUTPOST_DOCK_ROI,
            harmless=True,
            wait_after=0.6,
            name="outpost_dock_loop_room",
        )
        if not clicked_icon:
            self.log_info("前哨基地未定位到循环室入口")
            return

        if not self._click_outpost_enter("进入循环室"):
            self.log_info("未见循环室「进入」按钮，尝试直接检测升级界面")

        upgraded = self.confirm_click_ocr(
            "升级循环室研究",
            ["升级"],
            _LOOP_UPGRADE_ROI,
            harmless=False,
            wait_after=0.7,
            name="loop_room_upgrade",
        ) or self.confirm_click_ocr(
            "升级循环室研究",
            ["全部升级", "升级", "研究"],
            NikkeROI.BOTTOM_ACTION_BAR,
            harmless=False,
            wait_after=0.7,
            name="loop_room_upgrade_bar",
        )
        if upgraded:
            for idx in range(2):
                if not self.confirm_click_ocr(
                    f"确认循环室升级({idx + 1}/2)",
                    ["确认", "确定"],
                    NikkeROI.POPUP_CENTER_DIALOG,
                    harmless=False,
                    wait_after=0.6,
                    name=f"loop_room_confirm_{idx + 1}",
                ):
                    break
            self.dismiss_popups_until_clear(max_rounds=2)
            self.log_info("完成循环室升级检查")
        else:
            self.log_info("循环室当前无可用升级，直接返回")

        self._exit_facility_to_outpost("退出循环室")

    def _sync_time_box_toggle(self) -> None:
        allow_box = bool(self.config.get("允许使用时间盒子道具", False))
        box_on = self.find_feature_in_roi("sync_box_on")
        box_off = self.find_feature_in_roi("sync_box_off")

        if allow_box:
            if box_on is not None:
                return
            if box_off is not None:
                self.notify_pressed()
                self.click_box(self.roi(_SYNC_BOX_TOGGLE_ROI, name="sync_enable_time_box"))
                self._wait_step(0.4)
        else:
            if box_off is not None:
                return
            if box_on is not None:
                self.notify_pressed()
                self.click_box(self.roi(_SYNC_BOX_TOGGLE_ROI, name="sync_disable_time_box"))
                self._wait_step(0.4)

    def _run_sync_device(self) -> None:
        self._set_step("升级同步器等级")
        clicked_icon = self.confirm_click_feature_or_ocr(
            "选中同步器",
            "outpost_sync_device_icon",
            ["同步器", "同步"],
            NikkeROI.OUTPOST_FACILITIES,
            harmless=True,
            wait_after=0.6,
        ) or self.confirm_click_ocr(
            "选中同步器(底栏)",
            ["同步器"],
            _OUTPOST_DOCK_ROI,
            harmless=True,
            wait_after=0.6,
            name="outpost_dock_sync_device",
        )
        if not clicked_icon:
            self.log_info("前哨基地未定位到同步器入口")
            return

        if not self._click_outpost_enter("进入同步器"):
            self.log_info("未见同步器「进入」按钮，尝试直接检测增强标签页")

        entered_enhance = self.confirm_click_ocr(
            "切换同步器增强页",
            ["增强"],
            _SYNC_ENHANCE_TAB_ROI,
            harmless=True,
            wait_after=0.7,
            name="sync_enhance_tab",
        )
        if not entered_enhance and self.has_ocr(
            (0.35, 0.30, 0.65, 0.50),
            ["同步等级", "一键上阵"],
            name="sync_main_screen_check",
        ):
            self.notify_pressed()
            self.click_relative(0.50, 0.20)
            self._wait_step(0.7)
            entered_enhance = self.has_ocr(
                (0.35, 0.65, 0.68, 0.90),
                ["自动选择", "开始增强", "升级", "强化"],
                name="sync_enhance_modal_check",
            )
        if not entered_enhance:
            # 兼容直接处于同步器升级操作栏的场景
            if not self.has_ocr(NikkeROI.BOTTOM_ACTION_BAR, ["升级", "强化", "自动选择"], name="sync_enhance_fallback"):
                self._exit_facility_to_outpost("退出同步器")
                return

        self._sync_time_box_toggle()

        if not (
            self.confirm_click_ocr(
                "自动选择同步器材料",
                ["自动选择"],
                _SYNC_AUTO_CHOOSE_ROI,
                harmless=True,
                wait_after=0.5,
                name="sync_auto_choose",
            )
            or self.confirm_click_ocr(
                "自动选择同步器材料",
                ["自动选择"],
                NikkeROI.POPUP_CENTER_DIALOG,
                harmless=True,
                wait_after=0.5,
                name="sync_auto_choose_dialog",
            )
        ):
            self.log_info("未定位到「自动选择」按钮，仍尝试触发同步器增强")

        started = (
            self.confirm_click_ocr(
                "开始增强同步器",
                ["开始增强"],
                _SYNC_START_ENHANCE_ROI,
                harmless=False,
                wait_after=0.8,
                name="sync_start_enhance",
            )
            or self.confirm_click_ocr(
                "开始增强同步器",
                ["升级", "强化", "开始增强"],
                NikkeROI.BOTTOM_ACTION_BAR,
                harmless=False,
                wait_after=0.8,
                name="sync_start_enhance_bar",
            )
        )
        if not started:
            btn_hit = self.find_feature_in_roi("advise_gift_send")
            if btn_hit is not None:
                self.notify_pressed()
                self.click_box(btn_hit)
                self._wait_step(0.8)
                started = True

        if started:
            if self.has_ocr(_SYNC_RESULT_ROI, ["LEVEL UP", "LEVEL", "UP"], name="sync_level_up"):
                if not self.confirm_click_ocr(
                    "确认同步器升级",
                    ["确认", "确定"],
                    _SYNC_CLAIM_CONFIRM_ROI,
                    harmless=False,
                    wait_after=0.6,
                    name="sync_claim_levelup",
                ):
                    self.confirm_click_ocr(
                        "确认同步器升级",
                        ["确认", "确定"],
                        NikkeROI.POPUP_CENTER_DIALOG,
                        harmless=False,
                        wait_after=0.6,
                        name="sync_claim_levelup_dialog",
                    )
                self.log_info("完成同步器等级增强")
            elif self.has_ocr(_SYNC_RESULT_ROI, ["材料不足"], name="sync_no_materials"):
                self.log_info("同步器增强材料不足，关闭提示")
                if not self.click_feature_or_ocr(
                    "popup_close_x",
                    ["关闭"],
                    _SYNC_X_ROI,
                    wait_after=0.5,
                ):
                    self.click_ocr(
                        ["关闭"],
                        NikkeROI.POPUP_TOP_RIGHT_CLOSE,
                        wait_after=0.5,
                        name="sync_close_no_materials",
                    )
            self.dismiss_popups_until_clear(max_rounds=2)

        self._exit_facility_to_outpost("退出同步器")

    def run(self) -> bool:
        self.log_info("开始执行：同步器与循环室升级")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过同步器与循环室", overwrite_why=False)
            return False

        self._set_step("进入前哨基地设施")
        entered_outpost = self.enter_page(
            "outpost_facilities",
            lambda: self.click_feature_or_ocr(
                "lobby_outpost_entry",
                ["前哨基地"],
                NikkeROI.LOBBY_OUTPOST_ENTRY,
                wait_after=0.4,
            ),
            target_check=self._in_outpost_facilities,
            before_check=lambda fr: self.in_lobby(fr),
            label="进入前哨基地设施",
            harmless=True,
        )
        if not entered_outpost:
            self.log_info("未定位到前哨基地入口，跳过同步器与循环室")
            self._preserve_failure_context("未定位到前哨基地入口或未能进入设施界面")
            self.back_to_lobby()
            return False

        if self.config.get("升级循环室", True):
            self._run_loop_room()

        if self.config.get("升级同步器", True):
            self._run_sync_device()

        self._set_step("返回大厅")
        return self.back_to_lobby()
