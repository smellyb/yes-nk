"""装备升级日常任务（闭环状态机版）。"""

from __future__ import annotations

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


def _box(x: int, y: int, w: int, h: int) -> NormalizedBox:
    return (x / 1280.0, y / 720.0, (x + w) / 1280.0, (y + h) / 720.0)


# MaaNikke v2.4.2 (1280x720) gearup.json 归一化 ROI
_ITEMBAR_BTN_ROI: NormalizedBox = _box(642, 601, 140, 114)
_INVENTORY_HEADER_ROI: NormalizedBox = _box(445, 43, 165, 70)
_GEAR_TAB_ROI: NormalizedBox = _box(585, 106, 72, 43)
_FIRST_GEAR_SLOT_ROI: NormalizedBox = _box(72, 169, 40, 43)
_GEAR_UPGRADE_BTN_ROI: NormalizedBox = _box(466, 433, 355, 209)
_GEAR_EXP_SLOT_ROI: NormalizedBox = _box(491, 364, 42, 44)


class EquipmentUpgradeTask(BaseNikkeTask):
    frozen_retry = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "装备升级（日常 1 次）"
        self.description = "从大厅进入物品栏装备页，使用低阶强化素材升级 1 次未满级装备以完成每日活跃任务。"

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

    def _fallback_nikke_equip_upgrade(self) -> bool:
        """兜底路径：通过妮姬详情页进入装备槽位完成升级。"""
        self._set_step("经妮姬详情兜底升级装备")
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
                    name="nikke_list_check",
                )
                or self.has_ocr(
                    NikkeROI.LOBBY_TOP_RIGHT,
                    ["咨询", "全部", "重置"],
                    name="nikke_list_check",
                )
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入妮姬列表（兜底）",
            harmless=True,
        )
        if not in_nikke:
            return False

        self.nikke_scene.mark("equipment_upgrade")
        self.enter_page(
            "nikke_detail",
            lambda: self.click_relative(0.24, 0.34),
            target_check=lambda _fr: (
                self.find_feature_in_roi("equip_slot_head", box=NikkeROI.EQUIP_SLOT_AREA)
                is not None
                or self.has_ocr(NikkeROI.EQUIP_SLOT_AREA, ["头盔", "胸甲", "手套", "靴子", "强化"])
            ),
            label="打开首位妮姬详情页",
            harmless=True,
        )

        if not self.confirm_click_feature_or_ocr(
            "选择首位装备槽位",
            "equip_slot_head",
            ["头盔", "胸甲", "手套", "靴子", "强化"],
            NikkeROI.EQUIP_SLOT_AREA,
            harmless=True,
            wait_after=0.6,
        ):
            self.notify_pressed()
            self.click_relative(0.16, 0.44)
            self._wait_step(0.8)

        if self.confirm_click_ocr(
            "打开装备强化界面",
            ["强化", "升级"],
            NikkeROI.EQUIP_UPGRADE_ACTIONS,
            harmless=True,
            wait_after=0.6,
        ):
            self.confirm_click_ocr(
                "勾选单个低阶素材",
                ["自动选择", "模组"],
                NikkeROI.EQUIP_UPGRADE_ACTIONS,
                harmless=True,
                wait_after=0.4,
            )
            if self.confirm_click_ocr(
                "确认装备升级",
                ["强化", "升级"],
                NikkeROI.EQUIP_UPGRADE_ACTIONS,
                harmless=False,
                wait_after=0.8,
            ):
                self.log_info("已完成 1 次日常装备升级（妮姬兜底路径）")
                self.dismiss_popups_until_clear(max_rounds=2)
        return True

    def _close_gear_modal(self) -> None:
        close_x = self._find_any_popup_close_x()
        if close_x is not None:
            self.notify_pressed()
            self.click_box(close_x)
            self._wait_step(0.5)
            return
        self.click_ocr(
            ["关闭"],
            NikkeROI.POPUP_TOP_RIGHT_CLOSE,
            wait_after=0.5,
            name="gearup_close_x",
        )

    def run(self) -> bool:
        self.log_info("开始执行：装备升级（日常 1 次）")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self._preserve_failure_context("无法回到游戏大厅，跳过装备升级", overwrite_why=False)
            return False

        self._set_step("进入物品栏")
        in_inventory = self.enter_page(
            "inventory",
            lambda: self.click_feature_or_ocr(
                "gearup_itembar",
                ["物品栏"],
                _ITEMBAR_BTN_ROI,
                wait_after=0.4,
            ),
            target_check=lambda _fr: (
                self.has_ocr(_INVENTORY_HEADER_ROI, ["库存"], name="inventory_header_check")
                or self.has_ocr(NikkeROI.MODAL_TOP_HEADER, ["库存"], name="inventory_header_modal_check")
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入物品栏",
            harmless=True,
        )
        if not in_inventory:
            self._log_warn("未通过物品栏进入库存页，尝试妮姬详情兜底路径")
            if not self._fallback_nikke_equip_upgrade():
                self._preserve_failure_context("未能通过物品栏或妮姬详情进入装备界面")
                self.back_to_lobby()
                return False
            self._set_step("返回大厅")
            return self.back_to_lobby()

        self._set_step("切换装备标签页")
        self.nikke_scene.mark("equipment_upgrade")
        if not self.confirm_click_ocr(
            "切换装备标签页",
            ["装备"],
            _GEAR_TAB_ROI,
            harmless=True,
            wait_after=0.8,
            name="gear_tab",
        ):
            self.log_info("未在物品栏检测到装备标签页")
            self._preserve_failure_context("未在物品栏检测到装备标签页")
            self.back_to_lobby()
            return False

        self._set_step("选择装备并执行强化")

        # 若默认未选中可升级装备，点击首个装备槽位（[72, 169, 40, 43]）
        for _ in range(2):
            if self.has_ocr(_GEAR_UPGRADE_BTN_ROI, ["升级"], name="gear_upgrade_btn_peek"):
                break
            self.notify_pressed()
            self.click_box(self.roi(_FIRST_GEAR_SLOT_ROI, name="gearup_first_slot"))
            self._wait_step(0.7)

        if self.confirm_click_ocr(
            "进入装备升级界面",
            ["升级"],
            _GEAR_UPGRADE_BTN_ROI,
            harmless=True,
            wait_after=0.7,
            name="gear_enter_upgrade",
        ):
            for idx in range(2):
                self.notify_pressed()
                self.click_box(self.roi(_GEAR_EXP_SLOT_ROI, name=f"gearup_fodder_slot_{idx + 1}"))
                self._wait_step(0.6)

            confirm_hit = self.find_feature_in_roi("gearup_confirm")
            if confirm_hit is not None:
                self.notify_pressed()
                self.click_box(confirm_hit)
                self._wait_step(0.8)
                self.log_info("已完成 1 次日常装备升级")
            elif self.confirm_click_ocr(
                "确认装备升级",
                ["强化", "升级"],
                NikkeROI.EQUIP_UPGRADE_ACTIONS,
                harmless=False,
                wait_after=0.8,
                name="gearup_confirm_ocr",
            ) or self.confirm_click_ocr(
                "确认装备升级",
                ["强化", "升级"],
                NikkeROI.POPUP_CENTER_DIALOG,
                harmless=False,
                wait_after=0.8,
                name="gearup_confirm_dialog_ocr",
            ):
                self.log_info("已完成 1 次日常装备升级")

            self.dismiss_popups_until_clear(max_rounds=2)
            self._close_gear_modal()
        else:
            self.log_info("装备页未检测到可升级装备，直接返回大厅")

        self._set_step("返回大厅")
        return self.back_to_lobby()
