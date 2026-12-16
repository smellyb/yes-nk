"""启动游戏与登录奖励领取任务（对齐 MaaNikke StartGame + LoginRewards 闭环流水线）。"""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any

from yes_nk.scene.NikkeScene import NikkeROI
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
from yes_nk.utils import maintenance_notice, player_call, run_notify, wait_settings
from yes_nk.utils.game_day import GAME_TZ

_START_CLICK_ROI = (0.28, 0.68, 0.72, 0.90)
_LOGIN_SYNC_PROGRESS = re.compile(r"\[\s*\d+\s*/\s*\d+\s*\]")
_CHECKIN_CLAIM_LABELS = ("全部领取", "点击领取", "领取", "签到")
_LOGIN_DISCLAIMER_TOKENS = (
    "未成年",
    "实名注册",
    "防沉迷",
    "出版署",
    "著作权",
    "健康生活",
    "适度游戏",
)


class AutoLoginTask(BaseNikkeTask):
    frozen_retry = True

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "启动登录与签到奖励"
        self.description = (
            "检测国服客户端进入界面，处理热更新、系统公告、“点击开始”、月卡（30天补给品）、"
            "累计登录活动与全新角色弹窗直至稳定到达大厅；遇维护或未登录账号时快速失败。"
        )
        self.default_config.update(
            {
                "最大等待进入大厅次数": 18,
                "清理每日签到与限时礼包弹窗": True,
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def _resolve_wait_limits(self) -> tuple[float, int]:
        """从 wait_settings 读取登录后等待上限与重试阈值，异常时安全回退任务默认配置。"""
        max_rounds = int(self.config.get("最大等待进入大厅次数", 18))
        fallback_wait = max(120.0, float(max_rounds) * 15.0)
        try:
            home_wait = float(wait_settings.get(wait_settings.LOGIN_HOME_WAIT))
            if home_wait <= 0:
                home_wait = fallback_wait
        except Exception:
            home_wait = fallback_wait
        try:
            give_up = int(wait_settings.get(wait_settings.LOGIN_GIVE_UP))
            if give_up <= 0:
                give_up = 3
        except Exception:
            give_up = 3
        return home_wait, give_up

    def _notify_maintenance_problem(self, msg: str) -> None:
        try:
            run_notify.after_problem(msg, maintenance=True)
        except Exception:
            pass

    def _call_player_once(self, message: str) -> None:
        if getattr(self, "_player_called_this_run", False):
            return
        self._player_called_this_run = True
        try:
            player_call.call(self, message)
        except Exception:
            pass

    def _check_maintenance_notice(self, now: datetime | None = None) -> str | None:
        """解析登录界面完整公告文本中的维护窗口；处于维护时段内时记录日志并触发 run_notify。"""
        hits = self.ocr_in_roi(NikkeROI.FULL_CENTER, name="login_maintenance_notice")
        if not hits:
            return None
        text = " ".join(str(getattr(hit, "name", hit) or "") for hit in hits).strip()
        if not text:
            return None
        moment = now if now is not None else datetime.now(GAME_TZ)
        notice = maintenance_notice.read(text, moment)
        if notice is None or not notice.now_in(moment):
            return None
        msg = maintenance_notice.message(notice, closed=False)
        self._notify_maintenance_problem(msg)
        return msg

    def _check_fatal_login_state(self) -> str | None:
        """检测维护中、未登录账号、人机验证或需从 WeGame 启动的阻断提示，命中即返回明确失败原因。"""
        maint_notice = self._check_maintenance_notice()
        if maint_notice:
            return maint_notice
        if self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["正在维护", "维护中"],
            name="login_maintenance_check",
        ):
            msg = "游戏正在维护中，已中止自动登录"
            self._notify_maintenance_problem(msg)
            return msg
        if self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["请先登录WeGame", "请通过WeGame", "从WeGame启动", "通过启动器启动"],
            name="login_wegame_required_check",
        ):
            msg = "国服客户端要求先登录 WeGame 再启动游戏，请先在 WeGame 完成登录后重试"
            self._call_player_once(msg)
            return msg
        if self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["微信登陆", "QQ登陆", "微信登录", "QQ登录"],
            name="login_auth_required_check",
        ):
            msg = "检测到未登录账号界面（微信/QQ登陆），请先手动登录游戏"
            self._call_player_once(msg)
            return msg
        if self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["安全验证", "人机验证", "滑动验证", "验证码"],
            name="login_verification_check",
        ):
            msg = "登录过程弹出安全/人机验证，需要你手动完成验证"
            self._call_player_once(msg)
            return msg
        return None

    def _handle_hot_update(self) -> bool:
        """处理热更新提示弹窗与下载进度等待（startgame: updategame / confirmupdating）。"""
        if self.has_ocr(
            NikkeROI.POPUP_CENTER_DIALOG,
            ["后台下载", "建议在", "是否继续"],
            name="login_update_prompt",
        ):
            self._last_step_label = "确认游戏热更新"
            if self.click_ocr(
                ["确认", "确定"],
                NikkeROI.POPUP_CENTER_DIALOG,
                wait_after=0.8,
                name="login_update_confirm",
            ):
                self.notify_progress()
                self.log_info("已确认游戏热更新下载")
                return True
        if self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["正在下载", "下载状态推送"],
            name="login_update_downloading",
        ):
            self._last_step_label = "等待游戏热更新下载"
            self.log_info("正在下载游戏更新资源，等待中...")
            self._timed_sleep(1.5)
            return True
        return False

    def _handle_login_notice(self) -> bool:
        """处理“亲爱的指挥官”/“活动公告”/“系统公告”/“一周内不再显示”（startgame + loginrewards）。"""
        has_notice = self.has_ocr(
            NikkeROI.LOGIN_NOTICE_HEADER,
            ["亲爱的指挥官", "活动公告", "系统公告"],
            name="login_notice_header",
        ) or self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["亲爱的指挥官", "一周内不再显示"],
            name="login_notice_body",
        )
        if not has_notice:
            return False

        self._last_step_label = "关闭登录公告"
        if self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["一周内不再显示", "一周内", "不再显示"],
            name="login_notice_aweek",
        ):
            if not self.click_ocr(
                ["一周内不再显示", "不再显示"],
                NikkeROI.POPUP_CENTER_DIALOG,
                wait_after=0.3,
                name="login_notice_aweek_click",
            ):
                self.notify_pressed()
                self.click_relative(488.0 / 1280.0, 538.0 / 720.0)
                self._wait_step(0.3)

        close_x = self._find_any_popup_close_x()
        if close_x is not None:
            self.notify_pressed()
            self.click_box(close_x)
            self._wait_step(0.6)
            self.nikke_scene.record_popup_dismissed()
            self.notify_progress()
            return True
        if self.click_ocr(
            ["关闭"],
            NikkeROI.POPUP_TOP_RIGHT_CLOSE,
            wait_after=0.6,
            name="login_notice_close",
        ):
            self.nikke_scene.record_popup_dismissed()
            self.notify_progress()
            return True
        return False

    def _is_login_checkin_disabled(self, hit: Any, frame: Any) -> bool:
        pad_x, pad_y = (0.12, 0.25)
        if self.is_box_colorful(hit, thresh=0.10, pad_ratio=(pad_x, pad_y), frame=frame) is not False:
            return False
        h, w = frame.shape[:2]
        dx, dy = hit.width * pad_x, hit.height * pad_y
        x1, y1 = max(0, round(hit.x - dx)), max(0, round(hit.y - dy))
        x2 = min(w, round(hit.x + hit.width + dx))
        y2 = min(h, round(hit.y + hit.height + dy))
        button = frame[y1:y2, x1:x2, :3]
        return bool(button.size and float(button.mean()) > 95.0)

    def _handle_post_login_overlays(self) -> bool:
        """处理登录后的月卡（30天补给品）、累计登录活动、全新角色推荐与公告弹窗。"""
        if self._handle_login_notice():
            return True

        # 1. 月卡奖励：30天补给品
        if self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["30天补给品", "30天"],
            name="login_mooncard_check",
        ):
            self._last_step_label = "领取月卡（30天补给品）"
            if self.click_ocr(
                ["点击领取", "领取奖励", "确认"],
                NikkeROI.FULL_CENTER,
                wait_after=0.8,
                name="login_mooncard_claim",
            ):
                self.dismiss_popups_until_clear(max_rounds=2)
                self.notify_progress()
                self.log_info("已领取 30 天补给品月卡奖励")
                return True

        # 2. 累计登录活动：活动期间 / 累计登录 -> 全部领取 / 点击领取 -> 关闭
        if self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["活动期间", "累计登录"],
            name="login_event_reward_check",
        ):
            self._last_step_label = "领取累计登录活动奖励"
            self.confirm_click_ocr(
                "领取累计登录活动",
                ["全部领取", "点击领取", "确定"],
                NikkeROI.FULL_CENTER,
                harmless=False,
                wait_after=0.8,
                name="login_event_claim",
            )
            self.click_ocr(
                ["点击领取", "领取奖励", "跳过"],
                NikkeROI.FULL_CENTER,
                wait_after=0.6,
                name="login_event_reward_popup",
            )
            close_x = self._find_any_popup_close_x()
            self.notify_pressed()
            if close_x is not None:
                self.click_box(close_x)
            else:
                self.click_relative(1079.5 / 1280.0, 472.5 / 720.0)
            self._wait_step(0.5)
            self.nikke_scene.record_popup_dismissed()
            self.notify_progress()
            self.log_info("已处理累计登录活动奖励弹窗")
            return True

        # 3. 全新角色宣传弹窗
        if self._dismiss_pass_recommend_popup():
            self.notify_progress()
            return True

        # 4. 其余通用每日签到/确认弹窗
        frame = self._peek_latest_frame()
        can_claim = True
        if frame is not None:
            hits = self.ocr_in_roi(
                NikkeROI.POPUP_CENTER_DIALOG, match=_CHECKIN_CLAIM_LABELS, name="login_checkin_claim",
            )
            can_claim = bool(hits) and not self._is_login_checkin_disabled(hits[0], frame)
        if can_claim and self.confirm_click_ocr(
            "领取签到奖励",
            _CHECKIN_CLAIM_LABELS,
            NikkeROI.POPUP_CENTER_DIALOG,
            harmless=False,
            wait_after=0.6,
            name="login_checkin_claim",
        ):
            self.dismiss_popups_until_clear(max_rounds=2)
            self.log_info("已领取登录签到奖励")
            return True

        if self.handle_common_popups():
            return True

        return False

    def _click_login_start_prompt(self) -> bool:
        """点击标题页「点击开始」按钮，过滤底部防沉迷免责声明长句（含“进入游戏”四字）。"""
        hits = self.ocr_in_roi(
            _START_CLICK_ROI,
            match=["点击开始", "击开始", "点击开", "点击继续", "进入游戏", "开始游戏", "TOUCH TO CONTINUE"],
            name="login_touch_continue",
        )
        for hit in hits:
            text = str(getattr(hit, "name", "") or "").strip()
            if len(text) > 20 or any(tok in text for tok in _LOGIN_DISCLAIMER_TOKENS):
                continue
            self.notify_pressed()
            self.click_box(hit)
            self._wait_step(0.8)
            return True
        return False

    def _is_login_sync_screen(self, frame: Any) -> bool:
        """识别标题页加载、黑/白屏过场及 [1/2]/[2/2] 消息同步阶段，避免过早退出或误按 ESC。"""
        if frame is None:
            return False
        if self.is_loading_screen(frame):
            return True
        return self.has_ocr(
            (0.15, 0.70, 0.85, 0.98),
            [
                "[1/2]", "[2/2]", "1/2", "2/2", "消息同步", "正在登录", "资源加载", "初始化",
                "自动登录成功", "自动登录", "连接服务器", _LOGIN_SYNC_PROGRESS,
            ],
            name="login_sync_check",
        )

    def run(self) -> bool:
        self.log_info("开始执行：启动登录与签到奖励")
        self._player_called_this_run = False
        max_rounds = int(self.config.get("最大等待进入大厅次数", 18))
        login_home_wait, login_give_up = self._resolve_wait_limits()
        call_player_at = min(6, max(2, login_give_up))
        started_at = self._now()
        max_loading_waits = 40
        clear_overlays = bool(self.config.get("清理每日签到与限时礼包弹窗", True))
        saw_login_flow = False
        customer_center_idle = 0
        post_login_overlay_checks = 0
        lobby_overlays_clear = False
        delayed_lobby_checks = 0
        round_idx = 0
        loading_waits = 0

        while round_idx < max_rounds:
            if (self._now() - started_at) >= login_home_wait:
                self._why = f"登录等待超过 {int(login_home_wait)} 秒仍未进入大厅"
                self._call_player_once(self._why)
                self.log_error(self._why)
                return False
            frame = self.watch_frame(self.capture_frame())
            if self.in_lobby(frame):
                # 仅在确实走过登录流程或有实帧时，在确认大厅前额外检查登录后月卡/活动弹窗直至清空
                if (
                    clear_overlays
                    and not lobby_overlays_clear
                    and post_login_overlay_checks < 6
                    and (saw_login_flow or frame is not None)
                ):
                    post_login_overlay_checks += 1
                    if self._handle_post_login_overlays():
                        saw_login_flow = True
                        continue
                    if saw_login_flow and frame is not None and delayed_lobby_checks < 2:
                        delayed_lobby_checks += 1
                        self._timed_sleep(1.5)
                        fresh_frame = self.watch_frame(self.capture_frame())
                        if not self.in_lobby(fresh_frame) or self._handle_post_login_overlays():
                            continue
                    lobby_overlays_clear = True
                self.notify_progress()
                self.nikke_scene.set_logged_in(True)
                self.log_info("已稳定进入国服主大厅")
                return True

            fatal_why = self._check_fatal_login_state()
            if fatal_why:
                self._why = fatal_why
                self.log_error(fatal_why)
                return False

            if frame is not None and self._is_login_sync_screen(frame) and loading_waits < max_loading_waits:
                self._last_step_label = "等待登录加载"
                saw_login_flow = True
                customer_center_idle = 0
                loading_waits += 1
                self._timed_sleep(0.8)
                continue

            round_idx += 1
            if self._handle_hot_update():
                saw_login_flow = True
                customer_center_idle = 0
                continue

            if self._handle_login_notice():
                saw_login_flow = True
                customer_center_idle = 0
                continue

            self._last_step_label = "点击开始进入游戏"
            if self._click_login_start_prompt():
                saw_login_flow = True
                customer_center_idle = 0
                self.log_info("已点击登录引导进入游戏")
                continue

            if clear_overlays and self._handle_post_login_overlays():
                saw_login_flow = True
                customer_center_idle = 0
                continue

            customer_hits = self.ocr_in_roi(NikkeROI.LOGIN_CUSTOMER_CENTER, name="login_customer_center")
            customer_text = " ".join(str(getattr(hit, "name", hit) or "") for hit in customer_hits)
            if "客户" not in customer_text or "登出" in customer_text or self.has_ocr(
                NikkeROI.FULL_CENTER, ["服务器", "微信区", "QQ区"], name="login_server_region",
            ):
                customer_center_idle = 0
            else:
                customer_center_idle += 1
                if customer_center_idle == call_player_at:
                    self._call_player_once(
                        "登录停留在客户中心/未登录界面，请检查是否需要手动登录账号或完成验证"
                    )
                if customer_center_idle >= 6:
                    self._why = "停留在客户中心/未登录界面，请先手动登录游戏账号"
                    self._call_player_once(self._why)
                    self.log_error(self._why)
                    return False

            self.log_info(f"等待加载主大厅 ({round_idx}/{max_rounds})...")
            self._wait_step(0.9)

        if self.ensure_in_lobby():
            self.nikke_scene.set_logged_in(True)
            return True
        self._why = self._why or "登录超时未能进入游戏大厅"
        return False
