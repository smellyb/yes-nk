"""后台触发守护任务：突发弹窗清理与网络波动断线重连（仿 YES-BD2 TriggerTask）。"""

from __future__ import annotations

from typing import Any

from yes_nk.scene.NikkeScene import NikkeROI
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTriggerTask
from yes_nk.utils.stop_exc import reraise_if_stopping


class PopupGuardTrigger(BaseNikkeTriggerTask):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = "突发弹窗与断线重连守护"
        self.description = "低频巡检限时礼包弹窗、每日签到、网络断线重试与点击继续遮罩。"
        if not isinstance(getattr(self, "config", None), dict):
            self.config = {}
        self.default_config.update(
            {
                "自动处理网络重连弹窗": True,
                "自动关闭限时礼包公告": True,
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def _safe_box(self, *roi: float, name: str) -> Any:
        box_fn = getattr(self, "box_of_screen", None)
        if not callable(box_fn):
            return None
        try:
            return box_fn(*roi, name=name)
        except Exception:
            reraise_if_stopping()
            return None

    def run(self) -> bool:
        cfg = getattr(self, "config", None) or {}
        ocr_fn = getattr(self, "ocr", None)
        click_fn = getattr(self, "click_box", None)
        sleep_fn = getattr(self, "sleep", None)

        # 1. 网络波动重试守护
        if cfg.get("自动处理网络重连弹窗", True) and callable(ocr_fn):
            reconnect_box = self._safe_box(*NikkeROI.POPUP_CENTER_DIALOG, name="reconnect")
            try:
                hits = ocr_fn(box=reconnect_box, match=["重新连接", "网络异常", "连接中断"]) or []
            except Exception:
                reraise_if_stopping()
                hits = []
            if hits:
                self.log_info("检测到网络波动弹窗，尝试点击确认重连")
                try:
                    confirm_hits = ocr_fn(box=reconnect_box, match=["确认", "重试", "确定"]) or []
                except Exception:
                    reraise_if_stopping()
                    confirm_hits = []
                target = confirm_hits[0] if confirm_hits else hits[0]
                if callable(click_fn):
                    click_fn(target)
                if callable(sleep_fn):
                    sleep_fn(1.5)
                return True

        # 2. 限时公告与关闭按钮守护
        if cfg.get("自动关闭限时礼包公告", True):
            close_box = self._safe_box(*NikkeROI.POPUP_TOP_RIGHT_CLOSE, name="popup_close")
            close_btn = None
            find_fn = getattr(self, "find_one", None)
            if callable(find_fn):
                try:
                    close_btn = find_fn("popup_close_x", box=close_box)
                except ValueError as exc:
                    if "not found in featureDict" not in str(exc):
                        raise
                except Exception:
                    reraise_if_stopping()
                    close_btn = None
            if close_btn is not None:
                self.log_info("触发守护：关闭突发活动/礼包弹窗")
                if callable(click_fn):
                    click_fn(close_btn)
                if callable(sleep_fn):
                    sleep_fn(0.8)
                return True

        return False
