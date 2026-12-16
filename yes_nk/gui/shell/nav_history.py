"""页面浏览历史栈与鼠标侧键 / Alt+Left / Alt+Right 快捷键导航。"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeySequence, QShortcut

MAX_STEPS = 50


class History:
    """带指针的访问历史栈，行为与浏览器前进/后退一致。"""

    def __init__(self) -> None:
        self.back: list[str] = []
        self.forward: list[str] = []
        self.current: str | None = None
        self._pending: list[str] = []

    def arrived(self, key: str) -> None:
        """页面已展示：若非前进/后退触发则记录为新访问节点。"""
        if key in self._pending:
            del self._pending[: self._pending.index(key) + 1]
            return
        self._pending.clear()
        self.visit(key)

    def visit(self, key: str) -> None:
        if key == self.current:
            return
        if self.current is not None:
            self.back.append(self.current)
            del self.back[:-MAX_STEPS]
        self.forward.clear()
        self.current = key

    def go_back(self) -> str | None:
        if not self.back:
            return None
        if self.current is not None:
            self.forward.append(self.current)
        self.current = self.back.pop()
        self._pending.append(self.current)
        return self.current

    def go_forward(self) -> str | None:
        if not self.forward:
            return None
        if self.current is not None:
            self.back.append(self.current)
        self.current = self.forward.pop()
        self._pending.append(self.current)
        return self.current


class BackForward(QObject):
    """在主窗口上绑定鼠标侧键 (XButton1/XButton2) 与 Alt+Left / Alt+Right。"""

    def __init__(
        self,
        window: QObject,
        back: Callable[[], None],
        forward: Callable[[], None],
    ) -> None:
        super().__init__(window)
        self._back = back
        self._forward = forward
        window.installEventFilter(self)
        self.shortcuts = []
        for keys, action in (
            (QKeySequence(Qt.Modifier.ALT | Qt.Key.Key_Left), back),
            (QKeySequence(Qt.Modifier.ALT | Qt.Key.Key_Right), forward),
            (QKeySequence(Qt.Key.Key_Back), back),
            (QKeySequence(Qt.Key.Key_Forward), forward),
        ):
            shortcut = QShortcut(keys, window)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(action)
            self.shortcuts.append(shortcut)

    def eventFilter(self, _watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.MouseButtonPress:
            button = event.button()  # type: ignore[attr-defined]
            if button == Qt.MouseButton.BackButton:
                self._back()
                return True
            if button == Qt.MouseButton.ForwardButton:
                self._forward()
                return True
        return False
