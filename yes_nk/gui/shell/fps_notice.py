"""FPS 悬浮工具、非 16:9 比例与 HDR 异常检测横幅，以及开跑前 3 秒倒计时提示浮窗。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell import icons
from yes_nk.gui.shell.floating import Floating, Panel
from yes_nk.gui.shell.widgets import (
    Alert,
    Bar,
    Button,
    Text,
    flow_container,
    hbox,
    tf,
    vbox,
)
from yes_nk.utils import fps_tools

COUNT_DOWN_S = 3
PANEL_WIDTH = 440

TITLE = "检测到 FPS 悬浮工具"
BODY = "{names} 会在游戏画面上叠加文字或修改帧率，可能导致识别出错。"
HINT = "建议运行前先关闭相关叠加层"
STARTS_IN = "{n} 秒后自动开始"


class WarnIcon(QWidget):
    """柔和琥珀底圆标 + 警示矢量图标。"""

    def __init__(self, size: int = 40, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        theme.on_theme_changed(self, self.update)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = float(self.width())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("warn_soft"))
        painter.drawEllipse(QRectF(0, 0, side, side))
        pad = side * 0.24
        icons.paint(
            painter,
            QRectF(pad, pad, side - 2 * pad, side - 2 * pad),
            "circle-alert",
            theme.color("warn"),
            2.1,
        )


class FpsBanner(Alert):
    """首页顶部紧凑可关闭提示条：检测 FPS 工具、非 16:9 分辨率与 HDR 异常，并提供快捷跳转。"""

    dismissed = Signal()

    def __init__(
        self,
        on_navigate: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("warn", parent)
        self._on_navigate = on_navigate
        self._dismissed = False

        outer = hbox(self, (14, 10, 12, 10), 10)
        outer.addWidget(WarnIcon(32), 0, Qt.AlignmentFlag.AlignTop)

        content = vbox(None, (0, 0, 0, 0), 6)
        head = hbox(None, (0, 0, 0, 0), 8)
        self.title_label = Text("画面环境提醒", "h3", elide=True)
        head.addWidget(self.title_label, 1)
        self.close_btn = Button("", "flat", "x", "sm", on_click=self.dismiss)
        self.close_btn.setToolTip("关闭此次提醒")
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        content.addLayout(head)

        self.message_label = Text("", "warn", wrap=True)
        content.addWidget(self.message_label)

        self.settings_btn = Button(
            "前往设置",
            "secondary",
            "settings",
            "sm",
            on_click=lambda: self._jump("settings"),
        )
        self.clone_btn = Button(
            "桌面分身",
            "secondary",
            "monitor",
            "sm",
            on_click=lambda: self._jump("clone"),
        )
        self.guide_btn = Button(
            "查看说明",
            "ghost",
            "book-open",
            "sm",
            on_click=lambda: self._jump("guide"),
        )
        actions_box, _ = flow_container(
            [self.settings_btn, self.clone_btn, self.guide_btn], spacing=6
        )
        content.addWidget(actions_box)

        outer.addLayout(content, 1)
        self.hide()

    def _jump(self, key: str) -> None:
        if callable(self._on_navigate):
            self._on_navigate(key)

    def dismiss(self) -> None:
        self._dismissed = True
        self.hide()
        self.dismissed.emit()

    def reset_dismissed(self) -> None:
        self._dismissed = False

    def detect_and_update(
        self,
        fps_list: list[str] | None = None,
        *,
        non_16_9: bool = False,
        hdr_on: bool = False,
        auto_detect: bool = True,
    ) -> bool:
        """检测环境异常并更新横幅可见性；存在异常返回 True。"""
        detected_fps = (
            fps_tools.running() if (fps_list is None and auto_detect) else list(fps_list or [])
        )
        reasons: list[str] = []
        if detected_fps:
            reasons.append(
                tf(
                    "检测到 FPS 悬浮工具（{names}），可能遮挡识别画面",
                    names=fps_tools.joined(detected_fps),
                )
            )
        if non_16_9:
            reasons.append("游戏窗口比例非 16:9（建议 1600×900 窗口化或分身 1920×1080 无边框）")
        if hdr_on:
            reasons.append("检测到开启了 HDR，若画面发白或发暗请开启 HDR 兼容抓图或使用桌面分身")

        if not reasons:
            self.hide()
            return False

        self.message_label.set_text("；".join(reasons) + "。")
        if not self._dismissed:
            self.show()
        return True


class FpsNotice(Floating):
    """开跑前 3 秒倒计时提示浮窗（不阻塞自动化：倒计时结束自动确认开始）。"""

    PANEL_WIDTH = PANEL_WIDTH - 2 * Panel.SHADOW
    MARGIN = 64
    PAD = (24, 20)

    def __init__(
        self,
        labels: list[str],
        parent: QWidget | None = None,
        seconds: int = COUNT_DOWN_S,
    ) -> None:
        super().__init__(parent)
        self._left = max(0, int(seconds))
        self._total = max(1, int(seconds))
        column = self.column

        head = hbox(None, (0, 0, 0, 0), 12)
        head.addWidget(WarnIcon(40), 0, Qt.AlignmentFlag.AlignTop)
        titles = vbox(None, (0, 0, 0, 0), 4)
        titles.addWidget(Text(TITLE, "h2"))
        self.body = Text(tf(BODY, names=fps_tools.joined(labels)), "sub", wrap=True)
        titles.addWidget(self.body)
        titles.addWidget(Text(HINT, "muted", wrap=True))
        head.addLayout(titles, 1)
        column.addLayout(head)

        self.bar = Bar(height=6, colour="warn")
        self.bar.set_value(1.0)
        column.addWidget(self.bar)

        buttons = hbox(None, (0, 4, 0, 0), 8)
        self.count = Text("", "muted")
        buttons.addWidget(self.count, 1, Qt.AlignmentFlag.AlignVCenter)
        self.cancel_button = Button("取消", "secondary", on_click=self.reject)
        buttons.addWidget(self.cancel_button)
        self.go_button = Button("现在开始", "primary", on_click=self.accept)
        buttons.addWidget(self.go_button)
        column.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._tick)
        self._show_left()

    def _show_left(self) -> None:
        self.count.set_text(tf(STARTS_IN, n=self._left))
        self.bar.set_value(self._left / self._total)

    def _tick(self) -> None:
        self._left -= 1
        if self._left <= 0:
            self._timer.stop()
            self.accept()
            return
        self._show_left()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._left <= 0:
            QTimer.singleShot(0, self.accept)
        elif not self._timer.isActive():
            self._timer.start()

    def done(self, result: int) -> None:
        self._timer.stop()
        super().done(result)


def go_ahead(window: QWidget | None, labels: list[str] | None = None) -> bool:
    """运行前检查 FPS 工具：无工具/无窗体返回 True，存在时弹出 3 秒自动开始浮窗。"""
    if window is None:
        return True
    try:
        found = fps_tools.running() if labels is None else labels
        if not found:
            return True
        return bool(FpsNotice(found, window).exec())
    except Exception:
        return True
