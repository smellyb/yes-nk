"""全窗体遮罩层几何跟随器：随父窗体缩放、最大化、还原或移动自动同步尺寸。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QRect, QTimer
from PySide6.QtWidgets import QWidget

_EVENTS = (
    QEvent.Type.Resize,
    QEvent.Type.Move,
    QEvent.Type.WindowStateChange,
    QEvent.Type.Show,
)


def target_rect(overlay: QWidget, window: QWidget) -> QRect:
    """计算遮罩层应覆盖的矩形：独立弹层取窗体屏幕几何，子控件取内部 rect。"""
    if overlay.isWindow():
        return window.geometry()
    return window.rect()


class _Follow(QObject):
    def __init__(
        self,
        overlay: QWidget,
        window: QWidget,
        on_change: Callable[[], None] | None,
    ) -> None:
        super().__init__(overlay)
        self._overlay = overlay
        self._window = window
        self._on_change = on_change
        window.installEventFilter(self)
        self.sync()

    def sync(self) -> bool:
        """同步遮罩层几何；若发生位置/尺寸变更返回 True。"""
        rect = target_rect(self._overlay, self._window)
        if rect.isEmpty() or self._overlay.geometry() == rect:
            return False
        self._overlay.setGeometry(rect)
        if self._on_change is not None:
            self._on_change()
        return True

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._window and event.type() in _EVENTS:
            self.sync()
            if event.type() == QEvent.Type.WindowStateChange:
                QTimer.singleShot(0, self.sync)
                QTimer.singleShot(150, self.sync)
        return False


def follow(
    overlay: QWidget,
    window: QWidget,
    on_change: Callable[[], None] | None = None,
) -> _Follow:
    """使 ``overlay`` 持续覆盖 ``window`` 并随窗口变化自动调整。"""
    target = window.window() if overlay.isWindow() else window
    return _Follow(overlay, target, on_change)
