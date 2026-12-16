"""跑完通知设置浮窗：Server酱（Turbo / SC3）微信通知 + 自定义 Webhook。

- 左侧两份 ``Inset`` 分区：微信 Server酱 与 自定义 Webhook；
- 所有配置实时落盘到 ``yes_nk.utils.run_notify`` 管理的 ``configs/run_notify.json``；
- 测试发送在后台线程执行，通过 ``ProgressButton`` 与内联状态文字反馈，绝不阻塞界面。
"""

from __future__ import annotations

from datetime import datetime
import threading

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QLineEdit, QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell import safe
from yes_nk.gui.shell.floating import Floating, Panel
from yes_nk.gui.shell.progress_button import ProgressButton
from yes_nk.gui.shell.run_confirm import HeroIcon
from yes_nk.gui.shell.widgets import (
    Button,
    IconTile,
    Inset,
    Text,
    Toggle,
    hbox,
    set_prop,
    t,
    tf,
    vbox,
)
from yes_nk.utils import run_notify

PANEL_WIDTH = 560
SENDING = "正在发送测试消息…"
WECHAT_SENT = "测试消息已送达，请查看微信"
WEBHOOK_SENT = "Webhook 测试已送达，服务端返回 2xx"


class _ThemeLineEdit(QLineEdit):
    """随主题令牌自动着色的圆角输入框。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(theme.size("control_md"))
        self._apply_theme()
        theme.on_theme_changed(self, self._apply_theme)

    def _apply_theme(self) -> None:
        tk = theme.tokens()
        radius = int(theme.size("corner_small"))
        self.setStyleSheet(
            f"QLineEdit {{ background: {tk['well']}; color: {tk['ink']};"
            f" border: 1px solid {tk['line2']}; border-radius: {radius}px;"
            f" padding: 0px 12px; font-size: {theme.size('text_md')}px;"
            f" selection-background-color: {tk['accent_soft']};"
            f" selection-color: {tk['ink']}; }}"
            f"QLineEdit:focus {{ border-color: {tk['primary']}; }}"
        )


class RunNotifyDialog(Floating):
    """跑完通知配置浮窗（居中模态）。"""

    PANEL_WIDTH = PANEL_WIDTH - 2 * Panel.SHADOW
    MARGIN = 64
    PAD = (24, 20)
    SPACING = 12

    send_tested = Signal(str)
    webhook_tested = Signal(str)

    def __init__(
        self,
        key: str | QWidget = "",
        parent: QWidget | None = None,
    ) -> None:
        if isinstance(key, QWidget) and parent is None:
            parent, key = key, ""
        super().__init__(parent)
        self._sending = False
        self._sending_webhook = False
        column = self.column

        head = hbox(None, (0, 0, 0, 0), 12)
        head.addWidget(HeroIcon("send", 40), 0, Qt.AlignmentFlag.AlignTop)
        titles = vbox(None, (0, 0, 0, 0), 2)
        titles.addWidget(Text("跑完通知", "h1"))
        titles.addWidget(
            Text(
                "一键完成日常结束后，把结果发到你自己的微信或自定义 Webhook；只在本地保存配置。",
                "sub",
                wrap=True,
            )
        )
        head.addLayout(titles, 1)
        close_button = Button("", "ghost", "x", on_click=self.reject)
        close_button.setFixedSize(32, 32)
        head.addWidget(close_button, 0, Qt.AlignmentFlag.AlignTop)
        column.addLayout(head)

        self._build_wechat(key or run_notify.sendkey(), column)
        self._build_webhook(column)

        column.addWidget(
            Text(
                "隐私说明：消息只包含游戏日、完成/失败/跳过数量、失败项目与原因、用时与版本号，"
                "不会发送账号名称、电脑用户名、文件路径或截图。",
                "muted",
                wrap=True,
            )
        )

        buttons = hbox(None, (0, 6, 0, 0), 8)
        buttons.addStretch(1)
        buttons.addWidget(Button("取消", "secondary", on_click=self.reject))
        self.done_button = Button("完成", "primary", on_click=self._done)
        buttons.addWidget(self.done_button)
        column.addLayout(buttons)

        self.send_tested.connect(safe.guarded("run_notify.test", self._show_test_result))
        self.webhook_tested.connect(safe.guarded("run_notify.webhook", self._show_webhook_result))
        self._refresh_key_state()
        self._refresh_last_result()
        self._refresh_webhook_state()

    # ------------------------------------------------------------ sections

    def _build_wechat(self, key: str, column) -> None:
        box = Inset(self.panel)
        body = vbox(box, (14, 12, 14, 12), 8)

        top = hbox(None, (0, 0, 0, 0), 10)
        top.addWidget(IconTile("send", 30, 16, kind="claim"), 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(Text("微信通知（Server酱 Turbo / SC3）", "h3"), 1)
        self.wechat_toggle = self.enable_toggle = self.notify_toggle = Toggle(False, self.panel)
        self.wechat_toggle.setChecked(run_notify.enabled())
        self.wechat_toggle.toggled.connect(self._toggle_wechat)
        top.addWidget(self.wechat_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(top)

        hint_row = hbox(None, (0, 0, 0, 0), 8)
        hint_row.addWidget(
            Text(
                "用微信扫码登录 Server酱 复制 SendKey：支持 Turbo 的 SCT 开头或 Server酱³ 的 sctp… 开头。",
                "muted",
                wrap=True,
            ),
            1,
        )
        self.site_button = Button(
            "打开 Server酱",
            "ghost",
            "external-link",
            "sm",
            on_click=self._open_site,
        )
        hint_row.addWidget(self.site_button, 0, Qt.AlignmentFlag.AlignTop)
        body.addLayout(hint_row)

        self.key_edit = _ThemeLineEdit(box)
        self.sendkey_edit = self.key_edit
        self.key_edit.setPlaceholderText(t("贴上 SendKey（例如 SCT... 或 sctp...）"))
        self.key_edit.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self.key_edit.setText(key)
        self.key_edit.textChanged.connect(lambda _text: self._refresh_key_state())
        self.key_edit.editingFinished.connect(self._save_key)
        body.addWidget(self.key_edit)

        edit_row = hbox(None, (0, 0, 0, 0), 8)
        self.show_key_button = Button(
            "显示", "ghost", "eye", "sm", on_click=self._toggle_key_visible
        )
        self.show_key_button.setToolTip(t("显示 / 隐藏 SendKey"))
        edit_row.addWidget(self.show_key_button)
        self.key_status = Text("", "muted", wrap=True)
        edit_row.addWidget(self.key_status, 1)
        body.addLayout(edit_row)

        action_row = hbox(None, (10, 6, 10, 6), 10)
        self.test_button = self.send_test_button = ProgressButton(
            "发送测试消息",
            "secondary",
            "send",
            "sm",
            on_click=self._test_send,
        )
        action_row.addWidget(self.test_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.status_label = Text("", "muted", wrap=True)
        action_row.addWidget(self.status_label, 1, Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(action_row)
        self.last_status_label = self.status_label

        column.addWidget(box)

    def _build_webhook(self, column) -> None:
        box = Inset(self.panel)
        body = vbox(box, (14, 12, 14, 12), 8)

        top = hbox(None, (0, 0, 0, 0), 10)
        top.addWidget(IconTile("plug", 30, 16, kind="week"), 0, Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(Text("自定义 Webhook", "h3"), 1)
        self.webhook_toggle = Toggle(False, self.panel)
        self.webhook_toggle.setChecked(run_notify.webhook_on())
        self.webhook_toggle.toggled.connect(self._toggle_webhook)
        top.addWidget(self.webhook_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(top)

        body.addWidget(
            Text(
                "支持钉钉 / 飞书 / Discord 机器人或自建服务：以 JSON POST 推送标题、内容、统计与失败项目。",
                "muted",
                wrap=True,
            )
        )

        self.webhook_edit = self.url_edit = _ThemeLineEdit(box)
        self.webhook_edit.setPlaceholderText(t("https://example.com/webhook"))
        self.webhook_edit.setText(run_notify.webhook_url())
        self.webhook_edit.textChanged.connect(lambda _text: self._refresh_webhook_state())
        self.webhook_edit.editingFinished.connect(self._save_webhook_url)
        body.addWidget(self.webhook_edit)

        action_row = hbox(None, (10, 6, 10, 6), 10)
        self.webhook_test_button = ProgressButton(
            "测试 Webhook",
            "secondary",
            "send",
            "sm",
            on_click=self._test_webhook,
        )
        action_row.addWidget(self.webhook_test_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.webhook_status = Text("", "muted", wrap=True)
        action_row.addWidget(self.webhook_status, 1, Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(action_row)
        self.webhook_result_label = self.webhook_status

        column.addWidget(box)

    # ------------------------------------------------------------ values

    def key(self) -> str:
        return run_notify.clean(self.key_edit.text())

    def webhook_url(self) -> str:
        return str(self.webhook_edit.text() or "").strip()

    def _say(self, text: str, tone: str = "muted") -> None:
        self.key_status.set_text(text)
        self.key_status.setVisible(bool(text))
        set_prop(self.key_status, "role", tone)

    def _say_webhook(self, text: str, tone: str = "muted") -> None:
        self.webhook_status.set_text(text)
        set_prop(self.webhook_status, "role", tone)

    # ------------------------------------------------------------ wechat

    def _open_site(self) -> None:
        try:
            QDesktopServices.openUrl(QUrl(run_notify.SITE))
        except Exception:
            pass

    def _toggle_key_visible(self) -> None:
        hidden = self.key_edit.echoMode() != QLineEdit.EchoMode.Normal
        self.key_edit.setEchoMode(
            QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password
        )
        self.show_key_button.set_label("隐藏" if hidden else "显示")
        self.show_key_button.set_icon_name("eye-off" if hidden else "eye")

    def _refresh_key_state(self) -> None:
        cleaned = self.key()
        usable = run_notify.valid(cleaned)
        self.test_button.setEnabled(usable and not self._sending)
        if not cleaned:
            self._say("")
        elif usable:
            self._say(tf("已识别 SendKey：{masked}", masked=run_notify.masked(cleaned)), "ok")
        else:
            self._say(run_notify.BAD_SHAPE, "bad")

    def _save_key(self) -> None:
        cleaned = self.key()
        if cleaned != run_notify.sendkey():
            run_notify.set_sendkey(cleaned)

    def _toggle_wechat(self, on: bool) -> None:
        if on:
            cleaned = self.key()
            if not run_notify.valid(cleaned):
                self.wechat_toggle.set_checked_quietly(False)
                self._refresh_key_state()
                if not cleaned:
                    self._say(run_notify.BAD_SHAPE, "bad")
                return
            self._save_key()
        run_notify.set_enabled(bool(on))
        self._refresh_last_result()

    def _refresh_last_result(self) -> None:
        at, error = run_notify.last_result()
        if at is None:
            self._refresh_footer_status()
            return
        try:
            when = datetime.fromtimestamp(at).strftime("%m/%d %H:%M")
        except Exception:
            when = ""
        if error:
            self.status_label.set_text(tf("上次发送 {when}：{why}", when=when, why=t(error)))
            set_prop(self.status_label, "role", "bad")
        else:
            self.status_label.set_text(tf("上次发送 {when}：已送达", when=when))
            set_prop(self.status_label, "role", "ok")
        self._refresh_footer_status()

    def _test_send(self) -> None:
        cleaned = self.key()
        if self._sending or not run_notify.valid(cleaned):
            self._refresh_key_state()
            return
        self._save_key()
        self._sending = True
        self.test_button.setEnabled(False)
        self.status_label.set_text(SENDING)
        set_prop(self.status_label, "role", "muted")
        self.test_button.start()
        threading.Thread(
            target=lambda: self.send_tested.emit(run_notify.send_test(cleaned)),
            name="YesNkRunNotifyTest",
            daemon=True,
        ).start()

    def _show_test_result(self, error: str) -> None:
        error = str(error or "")
        self._sending = False
        self.test_button.setEnabled(run_notify.valid(self.key()))
        self.test_button.finish(not error)
        if error:
            self.status_label.set_text(tf("测试未能送达：{why}", why=t(error)))
            set_prop(self.status_label, "role", "bad")
        else:
            self.status_label.set_text(WECHAT_SENT)
            set_prop(self.status_label, "role", "ok")
        self._refresh_footer_status()

    # ------------------------------------------------------------ webhook

    def _refresh_webhook_state(self) -> None:
        url = self.webhook_url()
        valid = url.lower().startswith(("http://", "https://"))
        self.webhook_test_button.setEnabled(valid and not self._sending_webhook)
        if not valid and url:
            self.webhook_status.set_text(run_notify.BAD_WEBHOOK_URL)
            set_prop(self.webhook_status, "role", "bad")
        elif valid and not self._sending_webhook:
            self.webhook_status.set_text("")
            set_prop(self.webhook_status, "role", "muted")
        elif not url and not self._sending_webhook:
            self.webhook_status.set_text("")

    def _save_webhook_url(self) -> None:
        url = self.webhook_url()
        if url != run_notify.webhook_url():
            run_notify.set_webhook_url(url)

    def _toggle_webhook(self, on: bool) -> None:
        if on:
            url = self.webhook_url()
            if not url.lower().startswith(("http://", "https://")):
                self.webhook_toggle.set_checked_quietly(False)
                self._refresh_webhook_state()
                self.webhook_status.set_text(run_notify.BAD_WEBHOOK_URL)
                set_prop(self.webhook_status, "role", "bad")
                return
            self._save_webhook_url()
        run_notify.set_webhook_on(bool(on))
        self._refresh_footer_status()

    def _test_webhook(self) -> None:
        url = self.webhook_url()
        if self._sending_webhook or not url.lower().startswith(("http://", "https://")):
            self._refresh_webhook_state()
            return
        self._save_webhook_url()
        self._sending_webhook = True
        self.webhook_test_button.setEnabled(False)
        self.webhook_status.set_text(SENDING)
        set_prop(self.webhook_status, "role", "muted")
        self.webhook_test_button.start()
        payload = {
            "title": f"{run_notify.SOURCE} 测试",
            "content": "收到这则，Webhook 通知就设定好了。",
            "source": run_notify.SOURCE,
            "ended": "test",
            "done": 0,
            "failed": 0,
            "skipped": 0,
            "failed_items": [],
            "duration_minutes": 0,
        }
        threading.Thread(
            target=lambda: self.webhook_tested.emit(run_notify.send_webhook(url, payload)),
            name="YesNkRunNotifyWebhookTest",
            daemon=True,
        ).start()

    def _show_webhook_result(self, error: str) -> None:
        error = str(error or "")
        self._sending_webhook = False
        url = self.webhook_url()
        valid = url.lower().startswith(("http://", "https://"))
        self.webhook_test_button.setEnabled(valid)
        self.webhook_test_button.finish(not error)
        if error:
            self.webhook_status.set_text(tf("Webhook 未能送达：{why}", why=t(error)))
            set_prop(self.webhook_status, "role", "bad")
        else:
            self.webhook_status.set_text(WEBHOOK_SENT)
            set_prop(self.webhook_status, "role", "ok")
        self._refresh_footer_status()

    # ------------------------------------------------------------ footer

    def _refresh_footer_status(self) -> None:
        """在「完成」按钮旁保持简洁：没有可用通道时禁用完成？始终允许保存。"""
        self.done_button.setEnabled(True)

    def _done(self) -> None:
        self._save_key()
        self._save_webhook_url()
        self.accept()

    def mouseReleaseEvent(self, event) -> None:
        if not self.panel.geometry().contains(event.position().toPoint()):
            self.reject()
        super().mouseReleaseEvent(event)


def ask(window: QWidget | None, key: str = "") -> str | None:
    """显示配置浮窗；点击「完成」返回清理后的 SendKey，取消返回 None。"""
    dialog = RunNotifyDialog(key, window)
    if not dialog.exec():
        return None
    return dialog.key()


__all__ = ["RunNotifyDialog", "ask"]
