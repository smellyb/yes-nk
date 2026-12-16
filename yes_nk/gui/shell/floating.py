"""全窗体暗化居中模态弹层：`Panel` 深软阴影浮窗与 `Floating` 遮罩基类。"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QKeyEvent, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QDialog, QFrame, QLayout, QVBoxLayout, QWidget
import shiboken6

from yes_nk.gui import theme
from yes_nk.gui.shell import cover, motion


class Panel(QFrame):
    """浮动模态卡片主体：圆角、12 层深软阴影与顶部微弱淡紫光晕。"""

    SHADOW = 18

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

    def body(self) -> QRectF:
        pad = self.SHADOW
        return QRectF(self.rect()).adjusted(pad, pad - 6, -pad, -pad - 6)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = self.body()
        corner = float(theme.radius()) + 8
        painter.setPen(Qt.PenStyle.NoPen)
        layers = 12
        for step in range(layers, 0, -1):
            fade = 1 - (step - 1) / layers
            painter.setBrush(theme.color("shadow", 0.05 * fade))
            grow = step * 1.4
            painter.drawRoundedRect(
                body.adjusted(-grow, -grow * 0.4 + 2, grow, grow * 1.2 + 2),
                corner + grow,
                corner + grow,
            )
        path = QPainterPath()
        path.addRoundedRect(body, corner, corner)
        painter.fillPath(path, theme.color("card"))
        painter.save()
        painter.setClipPath(path)
        top = QLinearGradient(body.topLeft(), body.topLeft() + QPointF(0, 150))
        top.setColorAt(0.0, theme.color("primary", 0.10))
        top.setColorAt(1.0, theme.color("primary", 0.0))
        painter.fillRect(QRectF(body.left(), body.top(), body.width(), 150), top)
        painter.restore()
        painter.setPen(QPen(theme.color("line2"), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)


class Floating(QDialog):
    """居中显示在暗化背景遮罩上的模态浮窗（支持 Esc 关闭与上浮淡入，动态重测内容高度）。"""

    PANEL_WIDTH = 520
    MARGIN = 32
    PAD = (28, 24)
    SPACING = 14

    def __init__(self, parent: QWidget | None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setModal(True)
        self._applied_theme_mode: str = theme.current_mode()
        self.setStyleSheet(theme.style_sheet())
        self._open = motion.Tween(self, self._place, 220, 0.0)
        self.panel = Panel(self)
        pad = Panel.SHADOW
        side, top = self.PAD
        self.column = QVBoxLayout(self.panel)
        self.column.setContentsMargins(pad + side, pad - 6 + top, pad + side, pad + 6 + top)
        self.column.setSpacing(self.SPACING)
        self._place_queued = False
        self.panel.installEventFilter(self)
        if parent is not None:
            cover.follow(self, parent.window())
        theme.on_theme_changed(self, self._apply_style)

    def _apply_style(self) -> None:
        if self.isVisible():
            self._applied_theme_mode = theme.current_mode()
            self.setStyleSheet(theme.style_sheet())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.panel and event.type() == QEvent.Type.LayoutRequest:
            self._queue_place()
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            return
        super().keyPressEvent(event)

    def _queue_place(self) -> None:
        if not self._place_queued:
            self._place_queued = True
            QTimer.singleShot(0, self._place)

    def content_height(self, width: int) -> int:
        """在指定宽度下测量面板所需高度，不低于最小尺寸。"""
        for inner in self.panel.findChildren(QLayout):
            inner.invalidate()
        layout = self.panel.layout()
        if layout is None:
            return 0
        layout.invalidate()
        layout.activate()
        need = layout.totalSizeHint().height()
        if layout.hasHeightForWidth():
            need = max(need, layout.totalHeightForWidth(width))
        return max(need, layout.totalMinimumSize().height())

    def least_width(self) -> int:
        layout = self.panel.layout()
        return layout.totalMinimumSize().width() if layout is not None else 0

    def _place(self) -> None:
        if not shiboken6.isValid(self):
            return
        self._place_queued = False
        area = self.rect()
        if area.width() <= 0 or area.height() <= 0:
            return
        width = max(self.PANEL_WIDTH + 2 * Panel.SHADOW, self.least_width())
        width = min(width, max(120, area.width() - self.MARGIN))
        self.panel.setFixedWidth(width)
        height = min(self.content_height(width), max(80, area.height() - self.MARGIN))
        self.panel.setFixedHeight(height)
        shown = float(self._open.value)
        x = (area.width() - width) // 2
        y = (area.height() - height) // 2 + round(14 * (1 - shown))
        self.panel.move(x, y)
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._applied_theme_mode != theme.current_mode():
            self._applied_theme_mode = theme.current_mode()
            self.setStyleSheet(theme.style_sheet())
        self._place()
        self._open.go(1.0)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        alpha = (0.62 if theme.is_dark() else 0.42) * float(self._open.value)
        painter.fillRect(self.rect(), theme.color("shot", alpha))
