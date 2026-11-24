"""前哨基地公告栏派遣任务一键收取与重派（对齐 MaaNikke dispatchboard.json 闭环状态机版）。"""

from __future__ import annotations

from yes_nk.scene.NikkeScene import NikkeROI
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


class DispatchTask(BaseNikkeTask):
    frozen_retry = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "公告栏派遣收取与重派"
        self.description = "进入前哨基地公告栏，一键收取已完成派遣、拦截菲比快闪礼包并自动全部重新派遣。"

    def _in_dispatch_page(self) -> bool:
        return (
            self.find_feature_in_roi("dispatch_send_all_btn", box=NikkeROI.DISPATCH_ACTIONS) is not None
            or self.has_ocr(
                NikkeROI.DISPATCH_HEADER_ROI,
                ["派遣公告栏", "公告栏"],
                name="dispatch_header_check",
            )
            or self.has_ocr(
                NikkeROI.MODAL_TOP_HEADER,
                ["派遣公告栏", "公告栏"],
                name="dispatch_modal_header_check",
            )
            or self.has_ocr(
                NikkeROI.DISPATCH_ACTIONS,
                ["全部领取", "全部收取", "全部派遣", "一键派遣"],
                name="dispatch_page_check",
            )
        )

    def _intercept_feibi_popup(self) -> bool:
        """拦截进入派遣或收取奖励后弹出的菲比快闪礼包弹窗。"""
        if self._dismiss_feibi_flash_sale():
            self.log_info("已拦截并关闭派遣期间弹出的菲比快闪礼包")
            return True
        return False

    def run(self) -> bool:
        self.log_info("开始执行：公告栏派遣收取与重派")
        if not self.ensure_in_lobby():
            self.log_error("无法回到大厅，跳过派遣任务")
            return False

        entered = self.enter_page(
            "dispatch",
            lambda: self.click_feature_or_ocr(
                "outpost_bulletin_icon",
                ["公告栏", "派遣", "公"],
                NikkeROI.LOBBY_DISPATCH_BULLETIN,
                wait_after=0.3,
            ),
            target_check=lambda _fr: self._in_dispatch_page(),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入公告栏派遣",
            harmless=True,
            handle_popups=True,
        )
        if not entered:
            self.log_info("大厅未直接进入公告栏，尝试经前哨基地主入口进入")
            in_outpost = self.enter_page(
                "outpost_facilities",
                lambda: self.click_feature_or_ocr(
                    "lobby_outpost_entry",
                    ["前哨基地"],
                    NikkeROI.LOBBY_OUTPOST_ENTRY,
                    wait_after=0.4,
                ),
                target_check=lambda _fr: (
                    self.find_feature_in_roi("outpost_bulletin_icon", box=NikkeROI.LOBBY_TOP_RIGHT)
                    is not None
                    or self.has_ocr(NikkeROI.LOBBY_TOP_RIGHT, ["公告栏", "派遣"], name="outpost_bulletin_peek")
                ),
                before_check=lambda fr: self.in_lobby(fr),
                label="进入前哨基地",
                harmless=True,
                handle_popups=True,
            )
            if not in_outpost:
                self.back_to_lobby()
                return False
            entered = self.enter_page(
                "dispatch",
                lambda: self.click_feature_or_ocr(
                    "outpost_bulletin_icon",
                    ["公告栏", "派遣"],
                    NikkeROI.LOBBY_TOP_RIGHT,
                    wait_after=0.3,
                ),
                target_check=lambda _fr: self._in_dispatch_page(),
                label="在前哨基地打开公告栏",
                harmless=True,
                handle_popups=True,
            )
            if not entered:
                self.back_to_lobby()
                return False

        self._intercept_feibi_popup()

        # dispatch_claim_all_btn 原模板为关闭 X 图标，直接以底部栏 OCR 点击“全部领取”
        if self.confirm_click_ocr(
            "收取全部派遣",
            ["全部领取", "全部收取"],
            NikkeROI.DISPATCH_ACTIONS,
            harmless=True,
            wait_after=0.6,
            name="dispatch_claim_all_btn",
        ):
            self.log_info("已收取已完成派遣奖励")
            self._intercept_feibi_popup()
            self.dismiss_popups_until_clear(max_rounds=2)
            self._intercept_feibi_popup()

        if self.confirm_click_feature_or_ocr(
            "全部重新派遣",
            "dispatch_send_all_btn",
            ["全部派遣", "一键派遣"],
            NikkeROI.DISPATCH_ACTIONS,
            harmless=True,
            wait_after=0.5,
        ):
            if self.has_ocr(
                NikkeROI.FULL_CENTER,
                ["没有可进行"],
                name="dispatch_nothing_notice",
            ):
                self.log_info("当前没有可进行的派遣任务，直接退出派遣公告栏")
                self.dismiss_popups_until_clear(max_rounds=1)
            else:
                # 确认重派涉及消耗空闲妮姬槽位，确认按钮严格 harmless=False
                self.confirm_click_ocr(
                    "确认全部派遣",
                    ["派遣", "确认"],
                    NikkeROI.POPUP_CENTER_DIALOG,
                    harmless=False,
                    wait_after=0.6,
                    name="dispatch_confirm",
                )
                self.dismiss_popups_until_clear(max_rounds=1)
                self.log_info("已完成全部重新派遣")

        close_x = self._find_any_popup_close_x()
        if close_x is not None:
            self.notify_pressed()
            self.click_box(close_x)
            self._wait_step(0.4)

        return self.back_to_lobby()
