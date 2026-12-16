"""离屏 Qt 几何挤压 / 截断 / 越界溢出检测器（供 Wave 4 & 5 页面视觉验收复用）。"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QWidget,
)

SLACK = 1  # 舍入容差（px）


def _inside_scroll(widget: QWidget, root: QWidget) -> bool:
    parent = widget.parentWidget()
    while parent is not None and parent is not root:
        if isinstance(parent, QAbstractScrollArea):
            return True
        parent = parent.parentWidget()
    return False


def _in_scroll_bar(widget: QWidget, root: QWidget) -> bool:
    while widget is not None and widget is not root:
        if "ScrollBar" in type(widget).__name__:
            return True
        widget = widget.parentWidget()
    return False


def problems(root: QWidget) -> list[str]:
    """扫描 ``root`` 中高度被压缩、超出父容器边界、单行文本被无 tooltip 截断或横向溢出滚动区的控件。"""
    found: list[str] = []
    for widget in root.findChildren(QWidget):
        if (
            not widget.isVisibleTo(root)
            or widget.isWindow()
            or _in_scroll_bar(widget, root)
        ):
            continue
        label_text = getattr(widget, "text", lambda: "")()
        name = f"{type(widget).__name__} {label_text!r}"
        least = widget.minimumSizeHint()
        policy = widget.sizePolicy().verticalPolicy()
        if (
            least.isValid()
            and policy != QSizePolicy.Policy.Ignored
            and widget.height() + SLACK < least.height()
        ):
            found.append(f"{name}: {widget.height()} px tall, needs {least.height()}")
        parent = widget.parentWidget()
        if parent is not None and not _inside_scroll(widget, root):
            box = widget.geometry()
            area = parent.rect().adjusted(-SLACK, -SLACK, SLACK, SLACK)
            if not area.contains(box):
                found.append(
                    f"{name}: {box.getRect()} sticks out of "
                    f"{type(parent).__name__} {parent.rect().getRect()}"
                )
        if isinstance(widget, QLabel) and not widget.wordWrap() and widget.text():
            need = widget.sizeHint()
            if widget.width() + SLACK < need.width() and not widget.toolTip():
                found.append(
                    f"{name}: {widget.width()} px wide, text needs {need.width()}"
                )
            if widget.height() + SLACK < need.height():
                found.append(
                    f"{name}: {widget.height()} px tall, text needs {need.height()}"
                )
    for area in root.findChildren(QScrollArea):
        content = area.widget()
        if (
            area.isVisibleTo(root)
            and content is not None
            and area.horizontalScrollBarPolicy()
            == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            and content.width() > area.viewport().width() + SLACK
        ):
            found.append(
                f"{type(area).__name__}: content {content.width()} px wide in a "
                f"{area.viewport().width()} px view"
            )
    return found


def audit_widget(root: QWidget) -> list[str]:
    """冲刷挂起布局事件后返回 ``root`` 中的所有几何/截断/溢出问题列表。"""
    app = QApplication.instance()
    if app is not None:
        QApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        app.processEvents()
    return problems(root)
