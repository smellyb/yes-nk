"""前哨基地防御收菜与每日免费/可选钻石一举歼灭任务（对齐 MaaNikke outpostdefense.json + 珠宝安全护栏）。"""

from __future__ import annotations

from yes_nk.scene.NikkeScene import NikkeROI
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask


class OutpostDefenseTask(BaseNikkeTask):
    frozen_retry = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "前哨基地收菜与一举歼灭"
        self.description = (
            "收取前哨基地累积防御奖励（无奖励时快速跳过），并按配置执行每日免费一举歼灭及可选的钻石一举歼灭。"
        )
        self.default_config.update(
            {
                "执行每日免费一举歼灭": True,
                "使用钻石一举歼灭": False,
                "钻石一举歼灭次数": 0,
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def _has_diamond_wipe_cost(self) -> bool:
        """检测一举歼灭弹窗是否处于耗钻状态（outpost_spendzuan 模板或消费文案）。"""
        if self.find_feature_in_roi("outpost_spendzuan", box=NikkeROI.OUTPOST_WIPE_OUT_SPENDZUAN) is not None:
            return True
        if self.find_feature_in_roi("outpost_wipe_out_btn", box=NikkeROI.OUTPOST_WIPE_OUT_SPENDZUAN) is not None:
            return True
        return self.has_ocr(
            NikkeROI.POPUP_CENTER_DIALOG,
            ["是否消耗珠宝", "优先扣除免费珠宝", "免费珠宝不足", "消耗珠宝"],
            name="wipe_out_diamond_cost_check",
        )

    def _dismiss_no_reward_dialog(self) -> bool:
        """处理“无可获得”前哨奖励空弹窗并立即放行后续一举歼灭。"""
        if not self.has_ocr(
            NikkeROI.OUTPOST_NO_REWARD_DIALOG,
            ["无可获得"],
            name="outpost_no_reward_check",
        ):
            return False
        self.click_ocr(
            ["确认", "确定"],
            NikkeROI.OUTPOST_NO_REWARD_CONFIRM,
            wait_after=0.4,
            name="outpost_no_reward_confirm",
        )
        return True

    def _open_wipe_out_dialog(self) -> bool:
        return bool(
            self.enter_page(
                "wipe_out_dialog",
                lambda: self.click_ocr(
                    ["一举歼灭", "举歼灭", "歼灭"],
                    NikkeROI.OUTPOST_REWARD_ACTIONS,
                    wait_after=0.3,
                    name="outpost_wipe_out_ocr",
                ),
                target_check=lambda _fr: self.has_ocr(
                    NikkeROI.POPUP_CENTER_DIALOG,
                    ["进行歼灭", "进行一举歼灭", "确认", "免费", "珠宝"],
                    name="wipe_out_dialog_check",
                ),
                label="打开一举歼灭弹窗",
                harmless=True,
            )
        )

    def _claim_wipe_out_reward(self) -> None:
        self.click_ocr(
            ["点击领取奖励", "点击领取", "领取奖励"],
            NikkeROI.FULL_CENTER,
            wait_after=0.6,
            name="outpost_wipe_claim",
        )
        self.dismiss_popups_until_clear(max_rounds=2)

    def _run_diamond_wipe_out(self, count: int) -> None:
        """仅在配置显式开启“使用钻石一举歼灭”且次数 > 0 时执行钻石扫荡。"""
        for idx in range(count):
            if not self._open_wipe_out_dialog():
                break

            if self.has_ocr(
                NikkeROI.OUTPOST_WIPE_OUT_LIMIT_PAGE,
                ["关卡通关次数", "关卡通关", "通关次数", "已达上限"],
                name="outpost_diamond_wipe_limit",
            ):
                self.log_info("一举歼灭次数已达上限，停止钻石一举歼灭")
                self.click_ocr(["取消", "关闭"], NikkeROI.POPUP_CENTER_DIALOG, wait_after=0.3)
                break

            # 先处理已弹出的耗钻二次确认框（今日不再显示 + 确认）
            if self.has_ocr(
                NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND,
                ["免费珠宝不足", "珠宝不足"],
                name="outpost_diamond_insufficient",
            ):
                self.log_info("免费珠宝不足，中止钻石一举歼灭")
                self.click_ocr(["取消", "关闭", "确认"], NikkeROI.POPUP_CENTER_DIALOG, wait_after=0.3)
                break

            if not self.confirm_click_ocr(
                f"执行钻石一举歼灭 ({idx + 1}/{count})",
                ["进行歼灭", "进行一举歼灭"],
                NikkeROI.OUTPOST_WIPE_OUT_EXECUTE,
                harmless=False,
                wait_after=0.6,
                name="outpost_diamond_wipe_exec",
            ):
                self.confirm_click_ocr(
                    f"执行钻石一举歼灭 ({idx + 1}/{count})",
                    ["进行歼灭", "进行一举歼灭", "确认"],
                    NikkeROI.POPUP_CENTER_DIALOG,
                    harmless=False,
                    wait_after=0.6,
                    name="outpost_diamond_wipe_exec_fallback",
                )

            if self.has_ocr(
                NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND,
                ["是否消耗珠宝", "今日不再显示", "优先扣除免费珠宝", "免费珠宝不足"],
                name="outpost_diamond_confirm_dialog",
            ):
                if self.has_ocr(
                    NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND,
                    ["免费珠宝不足", "珠宝不足"],
                    name="outpost_diamond_insufficient_after",
                ):
                    self.log_info("免费珠宝不足，中止钻石一举歼灭")
                    self.click_ocr(["取消", "关闭", "确认"], NikkeROI.POPUP_CENTER_DIALOG, wait_after=0.3)
                    break
                self.click_ocr(
                    ["今日不再显示", "今日不再"],
                    NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND,
                    wait_after=0.25,
                    name="outpost_diamond_dont_show",
                )
                self.confirm_click_ocr(
                    "确认消耗钻石一举歼灭",
                    ["确认"],
                    NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_OK,
                    harmless=False,
                    wait_after=0.6,
                    name="outpost_diamond_confirm_ok",
                )

            self._claim_wipe_out_reward()
            self.log_info(f"已完成第 {idx + 1}/{count} 次钻石一举歼灭")

    def run(self) -> bool:
        self.log_info("开始执行：前哨基地收菜与一举歼灭")
        if not self.ensure_in_lobby():
            self.log_error("无法回到大厅，跳过前哨基地收菜")
            return False

        entered = self.enter_page(
            "outpost_defense",
            lambda: self.click_feature_or_ocr(
                "lobby_outpost_defense_btn",
                ["前哨防御", "防御", "%", "LV"],
                NikkeROI.LOBBY_OUTPOST_DEFENSE,
                wait_after=0.3,
            ),
            target_check=lambda _fr: (
                self.find_feature_in_roi("outpost_claim_reward_btn", box=NikkeROI.OUTPOST_REWARD_ACTIONS)
                is not None
                or self.has_ocr(
                    NikkeROI.OUTPOST_REWARD_ACTIONS,
                    ["领取奖励", "获得奖励", "领取", "一举歼灭"],
                    name="outpost_defense_check",
                )
                or self.has_ocr(
                    NikkeROI.OUTPOST_TITLE_ROI,
                    ["防御前哨基地", "前哨基地防御", "前哨防御"],
                    name="outpost_defense_title",
                )
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入前哨基地防御",
            harmless=True,
        )
        if not entered:
            self.log_info("未定位到前哨基地防御入口")
            self.back_to_lobby()
            return False

        # 快速路径：进入时已显示“目前没有获得”则跳过领取，直接走一举歼灭
        if self.has_ocr(
            NikkeROI.OUTPOST_NO_TIME_REWARD,
            ["目前没有获得", "目前没有", "没有获得"],
            name="outpost_no_time_reward",
        ):
            self.log_info("前哨基地当前暂无累积奖励（目前没有获得），直接进入一举歼灭")
        elif self.confirm_click_feature_or_ocr(
            "领取防御奖励",
            "outpost_claim_reward_btn",
            ["获得奖励", "领取奖励", "领取"],
            NikkeROI.OUTPOST_REWARD_ACTIONS,
            harmless=True,
            wait_after=0.5,
        ):
            if self._dismiss_no_reward_dialog():
                self.log_info("前哨基地无可获得奖励，已确认并直接进入一举歼灭")
            else:
                self.click_ocr(
                    ["点击领取奖励", "领取奖励", "点击领取"],
                    NikkeROI.POPUP_CENTER_DIALOG,
                    wait_after=0.5,
                    name="outpost_claim_reward_popup",
                )
                self.log_info("已收取前哨基地防御奖励")
                self.dismiss_popups_until_clear(max_rounds=2)

        if self.config.get("执行每日免费一举歼灭", True):
            # outpost_wipe_out_btn / outpost_spendzuan 为耗钻图标，仅用于反向拦截绝不误点
            opened_wipe = self._open_wipe_out_dialog()
            if opened_wipe:
                has_diamond_cost = self._has_diamond_wipe_cost()
                free_confirm = self.ocr_in_roi(
                    NikkeROI.POPUP_CENTER_DIALOG,
                    match=["免费"],
                    name="wipe_out_free_check",
                )
                if free_confirm and not has_diamond_cost:
                    # 绝不补按，防止免费额度刚消耗完毕时二次误花珠宝
                    if not self.confirm_click_ocr(
                        "确认免费一举歼灭",
                        ["进行歼灭", "进行一举歼灭", "确认", "免费"],
                        NikkeROI.OUTPOST_WIPE_OUT_EXECUTE,
                        harmless=False,
                        wait_after=0.8,
                        name="wipe_out_confirm",
                    ):
                        self.confirm_click_ocr(
                            "确认免费一举歼灭",
                            ["进行歼灭", "进行一举歼灭", "确认", "免费"],
                            NikkeROI.POPUP_CENTER_DIALOG,
                            harmless=False,
                            wait_after=0.8,
                            name="wipe_out_confirm_fallback",
                        )
                    self.log_info("已完成每日免费一举歼灭")
                    self._claim_wipe_out_reward()
                else:
                    self.log_info("检测到耗钻标识或缺少免费标识，为防止误花珠宝已自动取消免费一举歼灭")
                    self.click_ocr(
                        ["取消", "关闭"],
                        NikkeROI.POPUP_CENTER_DIALOG,
                        wait_after=0.3,
                        name="wipe_out_cancel_non_free",
                    )
                    self.dismiss_popups_until_clear(max_rounds=1)

        use_diamond_wipe = bool(self.config.get("使用钻石一举歼灭", False))
        diamond_wipe_count = max(0, int(self.config.get("钻石一举歼灭次数", 0) or 0))
        if use_diamond_wipe and diamond_wipe_count > 0:
            self._run_diamond_wipe_out(diamond_wipe_count)

        # 退出前哨防御弹窗后归位大厅
        self.click_ocr(
            ["关闭", "返回"],
            NikkeROI.OUTPOST_EXIT_BTN,
            wait_after=0.3,
            name="outpost_exit_btn",
        )
        return self.back_to_lobby()
