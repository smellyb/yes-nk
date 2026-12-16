"""邮箱一键领取任务（闭环状态机版）。"""

from __future__ import annotations

from yes_nk.scene.NikkeScene import NikkeROI
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


class MailTask(BaseNikkeTask):
    frozen_retry = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "邮箱一键领取"
        self.description = "从大厅进入邮箱界面并点击“全部领取”，随后清理奖励结算弹窗。"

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

    def run(self) -> bool:
        self.log_info("开始执行：邮箱一键领取")
        self._set_step("返回大厅")
        if not self.ensure_in_lobby():
            self.log_error("无法回到大厅，跳过邮箱领取")
            self._preserve_failure_context("无法回到游戏大厅，跳过邮箱领取", overwrite_why=False)
            return False

        self._set_step("进入邮箱")
        entered = self.enter_page(
            "mail",
            lambda: self.click_feature_or_ocr(
                "lobby_mail_icon",
                ["邮箱", "邮件"],
                NikkeROI.LOBBY_TOP_RIGHT,
                wait_after=0.5,
            ),
            target_check=lambda _fr: (
                self.find_feature_in_roi("mail_claim_all_btn", box=NikkeROI.MAIL_CLAIM_ALL_ROI)
                is not None
                or self.find_feature_in_roi("mail_claim_all_btn", box=NikkeROI.BOTTOM_ACTION_BAR)
                is not None
                or self.has_ocr(
                    NikkeROI.MAIL_CLAIM_ALL_ROI,
                    ["全部领取", "一键领取", "全部删除"],
                    name="mail_page_check",
                )
                or self.has_ocr(
                    NikkeROI.BOTTOM_ACTION_BAR,
                    ["全部领取", "一键领取", "全部删除"],
                    name="mail_page_check",
                )
                or self.has_ocr(
                    NikkeROI.MAIL_HEADER_ROI,
                    ["邮箱", "邮件", "收件箱"],
                    name="mail_title_check",
                )
                or self.has_ocr(
                    NikkeROI.MODAL_TOP_HEADER,
                    ["邮箱", "邮件", "收件箱"],
                    name="mail_title_check",
                )
                or self.has_ocr(NikkeROI.TOP_LEFT_BACK, ["邮箱", "邮件"], name="mail_title_check")
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入邮箱页面",
            harmless=True,
            timeout=4.0,
            handle_popups=True,
        )
        if not entered:
            self.log_info("未在右上角定位到邮箱入口或未进入邮箱页面")
            self._preserve_failure_context("未在右上角定位到邮箱入口或未能进入邮箱页面")
            self.back_to_lobby()
            return False

        self._set_step("一键领取邮件")
        claimed = self.confirm_click_feature_or_ocr(
            "邮箱全部领取",
            "mail_claim_all_btn",
            ["全部领取", "一键领取"],
            NikkeROI.MAIL_CLAIM_ALL_ROI,
            harmless=True,
            wait_after=0.6,
        ) or self.confirm_click_feature_or_ocr(
            "邮箱全部领取",
            "mail_claim_all_btn",
            ["全部领取", "一键领取"],
            NikkeROI.BOTTOM_ACTION_BAR,
            harmless=True,
            wait_after=0.6,
        )
        if claimed:
            self.log_info("已点击邮箱“全部领取”")
            self.dismiss_popups_until_clear(max_rounds=2)
        else:
            self.log_info("邮箱无可领取附件或按钮已置灰")

        self._set_step("返回大厅")
        return self.back_to_lobby()
