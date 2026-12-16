"""Lucide 线性矢量图标系统（assets/ui/icons，运行时按主题着色与 HiDPI 缓存）。"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import re

from PySide6.QtCore import QByteArray, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication

from yes_nk.config import RESOURCE_ROOT

ICON_DIR = RESOURCE_ROOT / "assets" / "ui" / "icons"


def available_icons() -> list[str]:
    """返回资源目录下所有可用的 Lucide 图标名。"""
    if not ICON_DIR.is_dir():
        return []
    return sorted(p.stem for p in ICON_DIR.glob("*.svg"))


@lru_cache(maxsize=None)
def _svg_source(name: str) -> str:
    path = ICON_DIR / f"{name}.svg"
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def _svg_bytes(name: str, color: str, stroke: float, opacity: float) -> QByteArray:
    source = _svg_source(name)
    if not source:
        return QByteArray()
    source = source.replace("currentColor", color)
    source = re.sub(r'stroke-width="[^"]*"', f'stroke-width="{stroke:g}"', source)
    if opacity < 1.0:
        source = source.replace("<svg ", f'<svg stroke-opacity="{opacity:.3f}" ', 1)
    return QByteArray(source.encode("utf-8"))


def _device_ratio() -> float:
    app = QApplication.instance()
    screen = app.primaryScreen() if app is not None else None
    try:
        return max(1.0, float(screen.devicePixelRatio())) if screen is not None else 1.0
    except Exception:
        return 1.0


@lru_cache(maxsize=2048)
def _pixmap(
    name: str, color: str, opacity: float, size: int, stroke: float, ratio: float
) -> QPixmap:
    from PySide6.QtSvg import QSvgRenderer

    side = max(1, round(size * ratio))
    result = QPixmap(side, side)
    result.fill(Qt.GlobalColor.transparent)
    data = _svg_bytes(name, color, stroke, opacity)
    if not data.isEmpty():
        renderer = QSvgRenderer(data)
        if renderer.isValid():
            painter = QPainter(result)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            renderer.render(painter, QRectF(0, 0, side, side))
            painter.end()
    result.setDevicePixelRatio(ratio)
    return result


def pixmap(name: str, color: QColor | str, size: int = 18, stroke: float = 1.9) -> QPixmap:
    value = QColor(color)
    opacity = round(value.alphaF(), 3)
    return _pixmap(name, value.name(), opacity, int(size), float(stroke), _device_ratio())


def icon(name: str, color: QColor | str, size: int = 18, stroke: float = 1.9) -> QIcon:
    result = QIcon()
    result.addPixmap(pixmap(name, color, size, stroke))
    return result


@lru_cache(maxsize=1024)
def _renderer(name: str, color: str, opacity: float, stroke: float):
    from PySide6.QtSvg import QSvgRenderer

    return QSvgRenderer(_svg_bytes(name, color, stroke, opacity))


def paint(
    painter: QPainter, rect: QRectF, name: str, color: QColor | str, stroke: float = 1.9
) -> None:
    """将矢量图标直接按当前画家分辨率绘制到 ``rect``（逻辑像素）中。"""
    value = QColor(color)
    side = min(rect.width(), rect.height())
    if side <= 0:
        return
    renderer = _renderer(name, value.name(), round(value.alphaF(), 3), float(stroke))
    if not renderer.isValid():
        return
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter, QRectF(rect.x(), rect.y(), side, side))
    painter.restore()


def icon_size(size: int) -> QSize:
    return QSize(size, size)
