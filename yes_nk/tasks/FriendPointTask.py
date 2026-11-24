"""好友友情点赠送与收取任务（闭环状态机版）。"""

from __future__ import annotations

from yes_nk.scene.NikkeScene import NikkeROI
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


class FriendPointTask(BaseNikkeTask):
    frozen_retry = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "好友友情点互赠"
        self.description = "进入好友列表一键赠送并收取每日友情点。"

    def run(self) -> bool:
        self.log_info("开始执行：好友友情点互赠")
        if not self.ensure_in_lobby():
            self.log_error("无法回到大厅，跳过好友友情点")
            return False

        entered = self.enter_page(
            "friend",
            lambda: self.click_feature_or_ocr(
                "lobby_friend_icon",
                ["好友"],
                NikkeROI.LOBBY_TOP_RIGHT,
                wait_after=0.3,
            ),
            target_check=lambda _fr: (
                self.has_ocr(
                    NikkeROI.BOTTOM_ACTION_BAR,
                    ["赠送", "一键赠送", "全部赠送"],
                    name="friend_page_check",
                )
                or self.has_ocr(
                    NikkeROI.MODAL_TOP_HEADER,
                    ["好友", "好友目录"],
                    name="friend_title_check",
                )
                or self.has_ocr(NikkeROI.TOP_LEFT_BACK, ["好友"], name="friend_title_check")
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入好友页面",
            harmless=True,
        )
        if not entered:
            self.log_info("未定位到好友图标或未成功打开好友页面")
            self.back_to_lobby()
            return False

        # friend_send_all_btn 原模板误截了顶栏笑脸图标，此处直接以底部栏 OCR 匹配“赠送”文字按钮
        sent = self.confirm_click_ocr(
            "好友一键互赠",
            ["赠送", "一键赠送", "全部赠送"],
            NikkeROI.BOTTOM_ACTION_BAR,
            harmless=True,
            wait_after=0.6,
            name="friend_send_all_btn",
        )
        if sent:
            self.log_info("已完成每日友情点赠送与收取")
            self.dismiss_popups_until_clear(max_rounds=2)
        else:
            self.log_info("今日友情点已赠送或未检测到可点击按钮")

        return self.back_to_lobby()
