"""需要玩家介入提醒卡（WeGame 扫码/验证/维护弹窗等）：含耗时计时、「我已处理，继续」与「停止任务」。"""

from __future__ import annotations

from collections.abc import Callable
import logging
import sys
import time
from typing import Any

from PySide6.QtCore import QObject, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QWidget
import shiboken6

from yes_nk.gui import theme
from yes_nk.gui.shell import actions, data
from yes_nk.gui.shell.floating import Panel
from yes_nk.gui.shell.fps_notice import WarnIcon
from yes_nk.gui.shell.safe import guarded
from yes_nk.gui.shell.widgets import (
    Button,
    Card,
    Text,
    fmt_clock,
    hbox,
    t,
    tf,
    vbox,
)
from yes_nk.utils import desktop_clone as clone_desktop, player_call

logger = logging.getLogger(__name__)

CARD_WIDTH = 390
EDGE = 16
CHECK_MS = 1000
SETTLE_S = 5.0
SOUND_GAP_S = 10.0
CLONE_FRESH_S = 15.0


def _default_resume() -> None:
    current = data.current_task() if data.busy() else None
    if current is not None:
        if getattr(current, "paused", False) and hasattr(current, "unpause"):
            current.unpause()
        if hasattr(current, "waiting_for_player"):
            try:
                setattr(current, "waiting_for_player", False)
            except Exception:
                pass
        return
    actions.toggle_pause()


def _default_stop() -> None:
    actions.stop()


class PlayerCallBanner(Card):
    """可嵌入首页的人工介入提醒横幅卡片：展示原因、已等待时长、「我已处理，继续」与「停止任务」。"""

    resolved = Signal()
    stopped = Signal()

    def __init__(
        self,
        on_resume: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_resume = on_resume
        self._on_stop = on_stop
        self._started_at: float | None = None

        layout = vbox(self, (16, 12, 16, 12), 10)
        head = hbox(None, (0, 0, 0, 0), 12)
        head.addWidget(WarnIcon(36), 0, Qt.AlignmentFlag.AlignTop)

        words = vbox(None, (0, 0, 0, 0), 3)
        title_row = hbox(None, (0, 0, 0, 0), 8)
        self.title = Text("需要你处理", "h3", elide=True)
        self.elapsed_label = Text("已等待 0:00", "warn", digits=True)
        title_row.addWidget(self.title, 1)
        title_row.addWidget(self.elapsed_label, 0, Qt.AlignmentFlag.AlignVCenter)
        words.addLayout(title_row)

        self.body = Text("", "sub", wrap=True)
        words.addWidget(self.body)
        head.addLayout(words, 1)
        layout.addLayout(head)

        row = hbox(None, (0, 0, 0, 0), 8)
        row.addStretch(1)
        self.stop_button = Button("停止任务", "danger", "square", "sm", on_click=self._handle_stop)
        self.resume_button = Button(
            "我已处理，继续", "primary", "play", "sm", on_click=self._handle_resume
        )
        row.addWidget(self.stop_button)
        row.addWidget(self.resume_button)
        layout.addLayout(row)

        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(guarded("player_call_banner.tick", self._refresh_elapsed))
        self.hide()

    def _apply_style(self) -> None:
        if self.isVisible():
            self.setStyleSheet(theme.style_sheet())

    def set_call(self, title: str, message: str) -> None:
        self.title.set_text(title or "需要你处理")
        self.body.set_text(message)
        self._started_at = time.monotonic()
        self._refresh_elapsed()
        self.show()
        if not self._timer.isActive():
            self._timer.start()

    def elapsed_seconds(self) -> float:
        if self._started_at is None:
            return 0.0
        return max(0.0, time.monotonic() - self._started_at)

    def _refresh_elapsed(self) -> None:
        self.elapsed_label.set_text(tf("已等待 {t}", t=fmt_clock(self.elapsed_seconds())))

    def dismiss(self) -> None:
        self._timer.stop()
        self._started_at = None
        self.hide()

    def _handle_resume(self) -> None:
        self.dismiss()
        if callable(self._on_resume):
            self._on_resume()
        else:
            _default_resume()
        self.resolved.emit()

    def _handle_stop(self) -> None:
        self.dismiss()
        if callable(self._on_stop):
            self._on_stop()
        else:
            _default_stop()
        self.stopped.emit()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)


class CallCard(QWidget):
    """不抢焦点的屏幕右下角置顶提示浮窗（自动隐藏截图affinity，支持「我已处理，继续」与「停止任务」）。"""

    PAD = (20, 16)
    resolved = Signal()
    stopped = Signal()

    def __init__(
        self,
        on_resume: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(None)
        self._on_resume = on_resume
        self._on_stop = on_stop
        self._started_at: float | None = None

        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._style_sheet = theme.style_sheet()
        self.setStyleSheet(self._style_sheet)
        theme.on_theme_changed(self, self._apply_style)

        self.panel = Panel(self)
        pad = Panel.SHADOW
        side, top = self.PAD
        column = vbox(
            self.panel,
            (pad + side, pad - 6 + top, pad + side, pad + 6 + top),
            10,
        )

        head = hbox(None, (0, 0, 0, 0), 12)
        head.addWidget(WarnIcon(36), 0, Qt.AlignmentFlag.AlignTop)
        words = vbox(None, (0, 0, 0, 0), 4)
        title_row = hbox(None, (0, 0, 0, 0), 8)
        self.title = Text("需要你操作", "h3", elide=True)
        self.elapsed_label = Text("已等待 0:00", "warn", digits=True)
        title_row.addWidget(self.title, 1)
        title_row.addWidget(self.elapsed_label, 0, Qt.AlignmentFlag.AlignVCenter)
        words.addLayout(title_row)
        self.body = Text("", "sub", wrap=True)
        words.addWidget(self.body)
        head.addLayout(words, 1)
        column.addLayout(head)

        row = hbox(None, (0, 0, 0, 0), 6)
        self.hide_button = Button("不再跳出", "flat", "eye-off", "sm", on_click=self.turn_off)
        self.hide_button.setToolTip(t("关闭此浮窗提示（仍保留提示音）"))
        row.addWidget(self.hide_button)
        row.addStretch(1)
        self.stop_button = Button("停止任务", "danger", "square", "sm", on_click=self._handle_stop)
        self.ok_button = Button("我已处理，继续", "primary", "play", "sm", on_click=self._handle_resume)
        row.addWidget(self.stop_button)
        row.addWidget(self.ok_button)
        column.addLayout(row)

        self.dismissed = False
        self._kept_out = False
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(guarded("call_card.elapsed", self._refresh_elapsed))

    def _sync_style(self) -> None:
        """仅当主题样式确实变化时才 setStyleSheet（避免每次 set_call 重解析整份全局 QSS）。"""
        sheet = theme.style_sheet()
        if sheet == self._style_sheet:
            return
        self._style_sheet = sheet
        self.setStyleSheet(sheet)

    def _apply_style(self) -> None:
        self._sync_style()

    def set_call(self, title: str, message: str) -> None:
        self._sync_style()
        self.title.set_text(title)
        self.body.set_text(message)
        self.dismissed = False
        self._started_at = time.monotonic()
        self._refresh_elapsed()
        self._fit()

    def elapsed_seconds(self) -> float:
        if self._started_at is None:
            return 0.0
        return max(0.0, time.monotonic() - self._started_at)

    def _refresh_elapsed(self) -> None:
        self.elapsed_label.set_text(tf("已等待 {t}", t=fmt_clock(self.elapsed_seconds())))

    def _fit(self) -> None:
        width = CARD_WIDTH + 2 * Panel.SHADOW
        layout = self.panel.layout()
        if layout is not None:
            layout.invalidate()
            layout.activate()
            height = max(
                layout.totalSizeHint().height(),
                layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else 0,
            )
        else:
            height = 160
        self.panel.setFixedSize(width, height)
        self.setFixedSize(width, height)
        area = _screen_area()
        if area is not None:
            self.move(
                area.right() - width - EDGE + Panel.SHADOW,
                area.bottom() - height - EDGE + Panel.SHADOW,
            )

    def show_card(self) -> None:
        self.show()
        self.raise_()
        if not self._timer.isActive():
            self._timer.start()
        if not self._kept_out:
            self._kept_out = keep_out_of_pictures(int(self.winId()))

    def dismiss(self) -> None:
        self.dismissed = True
        self._timer.stop()
        self.hide()

    def turn_off(self) -> None:
        player_call.set_card_on(False)
        self.dismiss()

    def _handle_resume(self) -> None:
        self.dismiss()
        if callable(self._on_resume):
            self._on_resume()
        else:
            _default_resume()
        self.resolved.emit()

    def _handle_stop(self) -> None:
        self.dismiss()
        if callable(self._on_stop):
            self._on_stop()
        else:
            _default_stop()
        self.stopped.emit()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)


def _screen_area() -> QRect | None:
    screen = QGuiApplication.primaryScreen()
    return screen.availableGeometry() if screen is not None else None


def keep_out_of_pictures(hwnd: int) -> bool:
    """将提示卡从截图采集（WDA_EXCLUDEFROMCAPTURE）中排除，避免遮挡识别画面。"""
    if sys.platform != "win32" or hwnd <= 0:
        return False
    try:
        import ctypes

        return bool(ctypes.windll.user32.SetWindowDisplayAffinity(hwnd, 0x11))
    except Exception:
        return False


def local_wait_over() -> bool:
    task = data.current_task()
    if task is None:
        return True
    return not getattr(task, "paused", False) and not getattr(task, "waiting_for_player", False)


def clone_wait_over() -> bool:
    status = clone_desktop.read_status(CLONE_FRESH_S)
    if not status or not status.get("running"):
        return True
    return not status.get("paused") and not status.get("waiting")


class Calls(QObject):
    """监听「需要你操作」通知，播放提示音并在桌面展示 CallCard（等待结束自动关闭）。"""

    _called = Signal(str)

    def __init__(
        self,
        parent: QObject | None = None,
        make_card: Callable[[], CallCard] = CallCard,
        sound: Callable[[], Any] = player_call.play_sound,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(parent)
        self._called.connect(self._call_here)
        self._make_card = make_card
        self._sound = sound
        self._clock = clock
        self.card: CallCard | None = None
        self.from_clone = False
        self.shown_at = 0.0
        self.rang_at: float | None = None
        self._timer: QTimer | None = None
        if parent is not None:
            self._timer = QTimer(self)
            self._timer.timeout.connect(guarded("player call card", self.tick))
            self._timer.start(CHECK_MS)

    def call(self, message: str, from_clone: bool = False) -> None:
        now = self._clock()
        title = t(player_call.CALL_TITLE)
        if from_clone:
            title = f"{t('桌面分身')} · {title}"
        logger.info("player call (%s): %s", "clone" if from_clone else "here", message)
        if self.rang_at is None or now - self.rang_at >= SOUND_GAP_S:
            self.rang_at = now
            try:
                self._sound()
            except Exception:
                pass
        if not player_call.card_on():
            return
        if self.card is None or not shiboken6.isValid(self.card):
            self.card = self._make_card()
        self.from_clone = from_clone
        self.shown_at = now
        self.card.set_call(title, message)
        self.card.show_card()

    def tick(self) -> None:
        card = self.card
        if card is None or not card.isVisible():
            return
        if self._clock() - self.shown_at < SETTLE_S:
            return
        if clone_wait_over() if self.from_clone else local_wait_over():
            card.hide()

    def on_notification(
        self, message: Any, title: Any = None, _error: bool = False, tray: bool = False, *_rest: Any
    ) -> None:
        if not tray or not player_call.is_call(title) or clone_desktop.in_clone():
            return
        self._called.emit(str(message or ""))

    def _call_here(self, message: str) -> None:
        self.call(message)


_calls: dict[str, Calls | None] = {"calls": None}


def start(shell: Any) -> Calls | None:
    """在主窗口/Shell 启动后监听「需要你操作」信号（桌面分身内部不重复弹窗）。"""
    if _calls["calls"] is not None or clone_desktop.in_clone():
        return _calls["calls"]
    owner = getattr(shell, "window", None) or getattr(shell, "root_widget", None) or shell
    qparent = owner if isinstance(owner, QObject) else None
    calls = Calls(qparent)
    try:
        from ok.core.events import communicate

        communicate.notification.connect(calls.on_notification)
    except Exception:
        pass
    _calls["calls"] = calls
    return calls


def call_from_clone(message: str) -> None:
    calls = _calls["calls"]
    if calls is not None:
        calls.call(message, from_clone=True)
