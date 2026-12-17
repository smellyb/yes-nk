"""Shell 微交互与转场动效：HoverFade、Tween、4K 友好的 PageCover 切页与 ThemeReveal 圆形主题揭示。"""

from __future__ import annotations

from collections.abc import Callable
import sys
from typing import Any

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell import cover

DURATION_MS = 220
RISE_PX = 18
HOVER_MS = 140

REVEAL_MS = 550
REVEAL_START_PX = 10
REVEAL_RING = QColor(154, 154, 154, 178)
REVEAL_RING_SHARE = 0.018
REVEAL_RING_MIN_PX = 6

_SPI_GETCLIENTAREAANIMATION = 0x1042


def in_desktop_clone() -> bool:
    """当前进程是否运行在桌面分身子会话内（惰性导入，避免循环依赖，异常按 False）。"""
    try:
        from yes_nk.utils import desktop_clone

        return bool(desktop_clone.in_clone())
    except Exception:
        return False


def reduced_motion() -> bool:
    """系统关闭「显示动画」、处于无界面测试或运行在桌面分身内时返回 True。

    桌面分身的画面要经 RDP 编码后在主桌面呈现，任何一帧动画都会多一块 RDP 脏区；
    分身内统一按「减弱动效」处理，PageCover / HoverFade / Tween / ThemeReveal
    全部自动直达终态，主桌面保持原样。
    """
    if in_desktop_clone():
        return True
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        on = ctypes.c_int(1)
        if not ctypes.windll.user32.SystemParametersInfoW(
            _SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(on), 0
        ):
            return False
        return not on.value
    except Exception:
        return False


class PageCover(QWidget):
    """不透明位图遮罩层：将新页离屏抓取后执行 220ms 18px 上浮淡入，避免 4K 透明重绘卡顿。"""

    def __init__(self, stack: QWidget) -> None:
        super().__init__(stack)
        self._stack = stack
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._shot = QPixmap()
        self._page: QWidget | None = None
        self._progress = 1.0
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(DURATION_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._step)
        self._anim.finished.connect(self._done)
        self.hide()

    def play(self, page: QWidget) -> None:
        self._anim.stop()
        if reduced_motion() or not self.window().isVisible() or page.width() <= 0:
            self._done()
            return
        self._page = page
        self._shot = QPixmap()
        self._progress = 0.0
        self.setGeometry(page.geometry())
        self.raise_()
        self.show()
        QTimer.singleShot(0, self._start)

    def _start(self) -> None:
        page, self._page = self._page, None
        if page is None or not self.isVisible():
            return
        _settle_layout(page)
        self.setGeometry(page.geometry())
        self._shot = page.grab()
        self._anim.start()

    def _step(self, value: Any) -> None:
        self._progress = float(value)
        self.update()

    def _done(self) -> None:
        self._page = None
        self.hide()
        self._shot = QPixmap()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.fillRect(self.rect(), theme.color("bg"))
        if self._shot.isNull():
            return
        painter.setOpacity(self._progress)
        painter.drawPixmap(0, round(RISE_PX * (1.0 - self._progress)), self._shot)


def _settle_layout(page: QWidget) -> None:
    """抓图前冲刷待处理布局请求。"""
    QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)


class HoverFade(QObject):
    """鼠标悬停时在 0..1 之间平滑插值的辅助器（140ms OutCubic）。"""

    def __init__(self, source: QWidget, on_change: Callable[[], None]) -> None:
        super().__init__(source)
        self.value = 0.0
        self._on_change = on_change
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(HOVER_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._step)
        source.installEventFilter(self)

    def eventFilter(self, _watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind == QEvent.Type.Enter:
            self._fade(1.0)
        elif kind in (QEvent.Type.Leave, QEvent.Type.Hide):
            self._fade(0.0)
        return False

    def _fade(self, target: float) -> None:
        self._anim.stop()
        if self.value == target or reduced_motion():
            self.value = target
            self._on_change()
            return
        self._anim.setStartValue(self.value)
        self._anim.setEndValue(target)
        self._anim.start()

    def _step(self, value: Any) -> None:
        self.value = float(value)
        self._on_change()


class Tween(QObject):
    """可见时平滑缓动到目标值，不可见或减弱动效时直接跳至终点。"""

    def __init__(
        self,
        owner: QWidget,
        on_change: Callable[[], None],
        duration: int,
        value: Any = 0.0,
        easing: QEasingCurve.Type = QEasingCurve.Type.OutCubic,
    ) -> None:
        super().__init__(owner)
        self._owner = owner
        self.value = value
        self.target = value
        self._on_change = on_change
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(duration)
        self._anim.setEasingCurve(easing)
        self._anim.valueChanged.connect(self._step)

    def running(self) -> bool:
        return self._anim.state() == QVariantAnimation.State.Running

    def go(self, target: Any, animate: bool = True) -> None:
        self.target = target
        self._anim.stop()
        if not animate or reduced_motion() or not self._owner.isVisible() or self.value == target:
            self.value = target
            self._on_change()
            return
        self._anim.setStartValue(self.value)
        self._anim.setEndValue(target)
        self._anim.start()

    def _step(self, value: Any) -> None:
        self.value = value
        self._on_change()


class ThemeReveal(QWidget):
    """550ms 圆形扩散主题揭示遮罩（附带柔和灰边环，点击穿透，结束后自动销毁）。"""

    def __init__(self, window: QWidget, shot: QPixmap, origin: QPoint) -> None:
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._shot = shot
        self._origin = QPointF(origin)
        self._progress = 0.0
        self._anim = QVariantAnimation(self)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setDuration(REVEAL_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.InQuart)
        self._anim.valueChanged.connect(self._step)
        self._anim.finished.connect(self.finish)
        cover.follow(self, window)
        self.raise_()
        self.show()

    def start(self) -> None:
        self._anim.start()

    def finish(self) -> None:
        self._anim.stop()
        self.hide()
        self._shot = QPixmap()
        self.deleteLater()

    def ring_width(self) -> float:
        return max(REVEAL_RING_MIN_PX, self.width() * REVEAL_RING_SHARE)

    def end_radius(self) -> float:
        """确保边界灰边环完全离开最远窗口四角。"""
        x, y = self._origin.x(), self._origin.y()
        far_x = max(x, self.width() - x)
        far_y = max(y, self.height() - y)
        return (far_x * far_x + far_y * far_y) ** 0.5 + self.ring_width()

    def radius(self) -> float:
        return REVEAL_START_PX + (self.end_radius() - REVEAL_START_PX) * self._progress

    def _step(self, value: Any) -> None:
        self._progress = float(value)
        self.update()

    def paintEvent(self, _event) -> None:
        if self._shot.isNull():
            return
        r = self.radius()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        old = QPainterPath()
        old.addRect(QRectF(self.rect()))
        hole = QPainterPath()
        hole.addEllipse(self._origin, r, r)
        painter.setClipPath(old.subtracted(hole))
        painter.drawPixmap(0, 0, self._shot)
        painter.setClipping(False)
        ring = self.ring_width()
        painter.setPen(QPen(REVEAL_RING, ring))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        mid = r - ring / 2
        if mid > 0:
            painter.drawEllipse(self._origin, mid, mid)


def switch_theme(mode: str, source: QWidget | None = None) -> ThemeReveal | None:
    """切换 淡紫 / 深色 主题，并在可见窗口上从 ``source`` 中心播放圆形揭示动效。"""
    window = source.window() if source is not None else None
    for stale in window.findChildren(ThemeReveal) if window is not None else ():
        stale.finish()
    reveal = None
    was_dark = theme.is_dark()
    try:
        if (
            not reduced_motion()
            and window is not None
            and source is not None
            and source.isVisible()
            and window.isVisible()
            and not window.isMinimized()
            and window.width() > 0
        ):
            shot = window.grab()
            if not shot.isNull():
                origin = source.mapTo(window, source.rect().center())
                reveal = ThemeReveal(window, shot, origin)
    except Exception:
        reveal = None
    theme.set_theme(mode)
    if reveal is None:
        return None
    if theme.is_dark() == was_dark:
        reveal.finish()
        return None
    reveal.start()
    return reveal
