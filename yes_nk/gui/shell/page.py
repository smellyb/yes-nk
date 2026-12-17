"""Shell 页面统一基类：带可见性作用域定时器、脏标记、卡片边缘对齐与标准页眉。"""

from __future__ import annotations

import logging
from typing import Any

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QBoxLayout, QFrame, QLayout, QScrollArea, QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell import safe
from yes_nk.gui.shell.widgets import SHADOW_MARGINS, Card, Text, hbox, set_prop, vbox

try:
    from qfluentwidgets import ScrollArea as _BaseScrollArea
except Exception:
    _BaseScrollArea = QScrollArea  # type: ignore[misc,assignment]

logger = logging.getLogger(__name__)

PAGE_MARGINS = (28, 6, 28, 28)
CARD_EDGE = SHADOW_MARGINS[0]


def _has_card(item: Any) -> bool:
    widget = item.widget() if hasattr(item, "widget") else item
    if isinstance(widget, QWidget):
        return isinstance(widget, Card) or bool(widget.findChildren(Card))
    layout = item.layout() if hasattr(item, "layout") else None
    if layout is None:
        return False
    return any(_has_card(layout.itemAt(index)) for index in range(layout.count()))


def _empty(item: Any) -> bool:
    """尚无子控件的空占位容器。"""
    widget = item.widget() if hasattr(item, "widget") else item
    if isinstance(widget, QWidget):
        return widget.layout() is not None and not widget.findChildren(QWidget)
    layout = item.layout() if hasattr(item, "layout") else None
    if layout is None:
        return True
    return all(_empty(layout.itemAt(index)) for index in range(layout.count()))


def _inset(target: QWidget | QLayout) -> None:
    if target.property("cardEdge"):
        return
    margins = target.contentsMargins()
    target.setContentsMargins(
        margins.left() + CARD_EDGE,
        margins.top(),
        margins.right() + CARD_EDGE,
        margins.bottom(),
    )
    target.setProperty("cardEdge", True)


def align_to_cards(layout: QLayout) -> None:
    """将非 Card 行向内补偿 ``SHADOW_MARGINS`` 宽度，使其视觉边界与卡片正文对齐。"""
    for index in range(layout.count()):
        item = layout.itemAt(index)
        if item is None:
            continue
        widget = item.widget()
        child = item.layout()
        if widget is not None:
            if widget.isWindow() or isinstance(widget, Card) or _empty(widget):
                continue
            if not _has_card(widget):
                _inset(widget)
            elif isinstance(widget.layout(), QBoxLayout):
                align_to_cards(widget.layout())
        elif child is not None and not _empty(child):
            if not _has_card(child):
                _inset(child)
            elif isinstance(child, QBoxLayout):
                align_to_cards(child)


class Page(_BaseScrollArea):
    """标准可滚动页面：页眉（眉标、标题、副标题、右侧操作区）+ 仅在可见时运行的刷新器。"""

    interval = 2000

    def __init__(
        self,
        object_name: str,
        title: str,
        sub: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(object_name)
        self.setProperty("shell", True)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.view = QWidget()
        self.view.setObjectName("shellView")
        self.setWidget(self.view)
        self.body = vbox(self.view, PAGE_MARGINS, 16)

        header = QWidget(self.view)
        row = hbox(header, (0, 0, 0, 2), 12)
        titles = vbox(None, (0, 0, 0, 0), 2)
        self.eyebrow = Text("", "eyebrow")
        self.eyebrow.hide()
        self.title = Text(title, "h1")
        self.sub = Text(sub, "sub", elide=True)
        self.sub.setVisible(bool(sub))
        titles.addWidget(self.eyebrow)
        titles.addWidget(self.title)
        titles.addWidget(self.sub)
        row.addLayout(titles, 1)
        self.header_actions = hbox(None, (0, 0, 0, 0), 8)
        row.addLayout(self.header_actions)
        row.setAlignment(self.header_actions, Qt.AlignmentFlag.AlignVCenter)
        self.body.addWidget(header)

        self._failed = False
        self._stale = True
        self._align_dirty = True
        self._aligned_count = -1
        self.view.installEventFilter(self)
        self._scoped_timers: list[QTimer] = []
        self._timer = QTimer(self)
        self._timer.setInterval(self.interval)
        self._timer.timeout.connect(
            safe.guarded(f"{object_name}.tick", self._page_tick, on_gone=self._timer.stop)
        )
        self._applied_theme_mode: str = ""
        self.apply_style()
        theme.on_theme_changed(self, self._on_theme_changed)

    # ---------------------------------------------------------- header

    def set_title(self, text: str) -> None:
        self.title.set_text(text)

    def set_sub(self, text: str) -> None:
        self.sub.set_text(text)
        self.sub.setVisible(bool(text))

    def set_eyebrow(self, text: str) -> None:
        self.eyebrow.set_text(text)
        self.eyebrow.setVisible(bool(text))

    def add_action(self, widget: QWidget) -> QWidget:
        self.header_actions.addWidget(widget)
        return widget

    def add_timer(self, timer: QTimer) -> QTimer:
        """注册与页面可见性同步启停的辅助定时器。"""
        if timer not in self._scoped_timers:
            self._scoped_timers.append(timer)
        if self.isVisible() and not timer.isActive():
            timer.start()
        return timer

    def mark_stale(self) -> None:
        """标记页面内容需要刷新：若当前可见则立即刷新，否则延后至下次显示。"""
        self._stale = True
        if self.isVisible():
            self._page_tick()

    # ---------------------------------------------------------- life cycle

    def apply_style(self) -> None:
        self._applied_theme_mode = theme.current_mode()
        self.setStyleSheet(theme.style_sheet())

    def _on_theme_changed(self) -> None:
        if self.isVisible():
            self.apply_style()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._applied_theme_mode != theme.current_mode():
            self.apply_style()
        self._align_dirty = True
        self._page_tick()
        self._timer.start()
        for timer in self._scoped_timers:
            if not timer.isActive():
                timer.start()

    def eventFilter(self, watched, event) -> bool:
        view = getattr(self, "view", None)
        if view is not None and watched is view and event.type() in (
            QEvent.Type.LayoutRequest,
            QEvent.Type.ChildAdded,
            QEvent.Type.ChildRemoved,
        ):
            self._align_dirty = True
        return super().eventFilter(watched, event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._align_dirty = True
        super().resizeEvent(event)

    def _align(self) -> None:
        if not self._align_dirty:
            return
        self._align_dirty = False
        count = len(self.view.findChildren(QWidget))
        if count != self._aligned_count:
            self._aligned_count = count
            align_to_cards(self.body)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        for timer in self._scoped_timers:
            timer.stop()
        self._stale = True
        super().hideEvent(event)

    def _page_tick(self) -> None:
        try:
            win = self.window()
            if win is not None and win.isMinimized():
                return
            self.refresh()
            self._stale = False
            self._align()
        except RuntimeError:
            self._timer.stop()
        except Exception as exc:
            if not self._failed:
                self._failed = True
                logger.error("%s refresh failed: %s", self.objectName(), exc, exc_info=exc)

    def refresh(self) -> None:
        """刷新页面内容（由子类覆写）。"""


def pill(text: str = "", tone: str | None = None) -> Text:
    label = Text(text, "pill")
    if tone:
        label.setProperty("tone", tone)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    return label


def set_pill(label: Text, text: str, tone: str | None = None) -> None:
    label.set_text(text)
    set_prop(label, "tone", tone or "")
    label.setVisible(bool(text))


def section_title(text: str, parent: QWidget | None = None) -> Text:
    return Text(text, "h2", parent)
