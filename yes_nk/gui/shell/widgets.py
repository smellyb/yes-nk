"""统一 Shell 基础组件库（Card / Inset / Text / Button / Toggle / Segmented / Slider / Ring / Grid / Flow）。

所有绘制控件均在 paintEvent 时读取 :mod:`yes_nk.gui.theme` 语义色板，禁止硬编码十六进制色值，
切换 淡紫 / 深色 主题时只需重绘即可生效。
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterable
import math
import re
import textwrap
from typing import Any

from PySide6.QtCore import (
    Property,
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTransform,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QGraphicsEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QStylePainter,
    QVBoxLayout,
    QWidget,
)

from yes_nk.gui import theme
from yes_nk.gui.shell import icons, motion


def t(text: str) -> str:
    """文本透传钩子（保留后续多语言/繁简转换扩展点）。"""
    return str(text)


def tf(template: str, **values: Any) -> str:
    return t(template).format(**values)


def repolish(widget: QWidget) -> None:
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)
    own = widget.styleSheet()
    widget.setStyleSheet(own + " ")
    widget.setStyleSheet(own)
    widget.updateGeometry()
    widget.update()


def set_prop(widget: QWidget, name: str, value: Any) -> None:
    if widget.property(name) != value:
        widget.setProperty(name, value)
        repolish(widget)


# ---------------------------------------------------------------- frames


SHADOW_MARGINS = theme.SHADOW_MARGINS


class Card(QFrame):
    """无边框圆角悬浮卡片：自绘 8 层渐变软阴影并按 64MB LRU 预算缓存。"""

    edge_fades = False

    def __init__(
        self,
        parent: QWidget | None = None,
        tone: str | None = None,
        corner: float | None = None,
    ) -> None:
        super().__init__(parent)
        self.setProperty("card", True)
        self.setProperty("customPaint", True)
        self.corner = corner
        if tone:
            self.setProperty("tone", tone)
        self.setContentsMargins(*SHADOW_MARGINS)
        theme.on_theme_changed(self, self.update)

    def set_tone(self, tone: str | None) -> None:
        set_prop(self, "tone", tone or "")
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        edge = self.edge_colour()
        rest = Card.edge_colour(self) if self.edge_fades else edge
        painter.drawPixmap(
            QPointF(0, 0),
            card_picture(self.size(), self.devicePixelRatioF(), rest, self.corner),
        )
        if edge != rest:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(edge, 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            c = float(theme.radius() if self.corner is None else self.corner)
            body = card_body(QRectF(self.rect())).adjusted(0.5, 0.5, -0.5, -0.5)
            painter.drawRoundedRect(body, c, c)

    def edge_colour(self) -> QColor:
        line = "done_line" if self.property("tone") == "done" else "card_line"
        return theme.color(line)


def card_body(whole: QRectF) -> QRectF:
    left, top, right, bottom = SHADOW_MARGINS
    return whole.adjusted(left, top, -right, -bottom)


def paint_card(
    painter: QPainter, whole: QRectF, edge: QColor, corner: float | None = None
) -> None:
    """在 ``whole`` 矩形内绘制卡片 8 层渐变软阴影与主体。"""
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    body = card_body(whole)
    c = float(theme.radius() if corner is None else corner)
    painter.setPen(Qt.PenStyle.NoPen)
    strength = float(theme.shape("shadow"))
    layers = 8
    for step in range(layers, 0, -1):
        fade = 1 - (step - 1) / layers
        painter.setBrush(theme.color("shadow", strength * 0.25 * fade))
        grow = step * 0.6
        painter.drawRoundedRect(
            body.adjusted(-grow, -grow * 0.3 + 1, grow, grow * 1.1 + 1),
            c + grow,
            c + grow,
        )
    painter.setPen(QPen(edge, 1))
    painter.setBrush(theme.color("card"))
    painter.drawRoundedRect(body.adjusted(0.5, 0.5, -0.5, -0.5), c, c)


_CARDS: OrderedDict[tuple[Any, ...], QPixmap] = OrderedDict()
_CARDS_BUDGET = 64 * 1024 * 1024
_cards_bytes = [0]


def card_picture(
    size: QSize, ratio: float, edge: QColor, corner: float | None = None
) -> QPixmap:
    c = float(theme.radius() if corner is None else corner)
    key = (
        size.width(),
        size.height(),
        ratio,
        c,
        float(theme.shape("shadow")),
        theme.color("shadow").rgba(),
        theme.color("card").rgba(),
        edge.rgba(),
    )
    hit = _CARDS.get(key)
    if hit is not None:
        _CARDS.move_to_end(key)
        return hit
    picture = QPixmap(
        max(1, math.ceil(size.width() * ratio)),
        max(1, math.ceil(size.height() * ratio)),
    )
    picture.setDevicePixelRatio(ratio)
    picture.fill(Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    paint_card(painter, QRectF(0, 0, size.width(), size.height()), edge, c)
    painter.end()
    cost = picture.width() * picture.height() * 4
    _CARDS[key] = picture
    _cards_bytes[0] += cost
    while _cards_bytes[0] > _CARDS_BUDGET and len(_CARDS) > 1:
        _old_key, old = _CARDS.popitem(last=False)
        _cards_bytes[0] -= old.width() * old.height() * 4
    return picture


def mix(a: QColor, b: QColor, amount: float) -> QColor:
    """将颜色 ``a`` 向 ``b`` 线性混合 ``amount`` (0..1)。"""
    amount = max(0.0, min(1.0, amount))
    return QColor.fromRgbF(
        a.redF() + (b.redF() - a.redF()) * amount,
        a.greenF() + (b.greenF() - a.greenF()) * amount,
        a.blueF() + (b.blueF() - a.blueF()) * amount,
        a.alphaF() + (b.alphaF() - a.alphaF()) * amount,
    )


class Inset(QFrame):
    """内嵌下沉背景区域。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("inset", True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)


class Separator(QFrame):
    """极细分割线（支持左侧缩进 ``indent``）。"""

    def __init__(self, parent: QWidget | None = None, indent: int = 0) -> None:
        super().__init__(parent)
        self._indent = indent
        self.setFixedHeight(1)
        if not indent:
            self.setProperty("sep", True)

    def paintEvent(self, event) -> None:
        if not self._indent:
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.fillRect(
            QRectF(self._indent, 0, max(0, self.width() - self._indent), 1),
            theme.color("line"),
        )


_ALERT_ICONS = {
    "info": ("info", "primary"),
    "ok": ("circle-check", "ok"),
    "warn": ("circle-alert", "warn"),
    "bad": ("circle-x", "bad"),
}


class Alert(QFrame):
    """柔和提示横幅（支持 ``info`` / ``ok`` / ``warn`` / ``bad``；可传 text 直接生成图文行，也可作容器）。"""

    def __init__(
        self,
        tone: str = "info",
        parent: QWidget | None = None,
        *,
        text: str = "",
        icon_name: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._tone = tone if tone in _ALERT_ICONS else "info"
        self.setProperty("alert", self._tone)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        if text:
            default_icon, icon_colour = _ALERT_ICONS[self._tone]
            row = hbox(self, (14, 10, 14, 10), 10)
            row.addWidget(
                IconLabel(icon_name or default_icon, 18, icon_colour, 2.0, self),
                0,
                Qt.AlignmentFlag.AlignTop,
            )
            text_role = self._tone if self._tone in ("ok", "warn", "bad") else "sub"
            row.addWidget(Text(text, text_role, self, wrap=True), 1)
        theme.on_theme_changed(self, self._repolish)

    def _repolish(self) -> None:
        repolish(self)


def vbox(
    widget: QWidget | None = None,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    spacing: int = 0,
) -> QVBoxLayout:
    layout = QVBoxLayout(widget) if widget is not None else QVBoxLayout()
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def hbox(
    widget: QWidget | None = None,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    spacing: int = 0,
) -> QHBoxLayout:
    layout = QHBoxLayout(widget) if widget is not None else QHBoxLayout()
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


# ---------------------------------------------------------------- text


_ROLE_PIXEL_SIZES = {
    "h1": 23,
    "h2": 15,
    "h3": 14,
    "sub": 13,
    "muted": 12,
    "eyebrow": 12,
    "guide": 16,
    "guide_note": 15,
    "card_title": 17,
    "card_desc": 13,
    "big": 26,
    "huge": 30,
    "pill": 12,
    "tag": 11,
}


class Text(QLabel):
    """语义文本组件：遵循 CJK ``BOLD_MIN_PX=20`` 规则，支持省略号截断、数字加粗、胶囊状态点和变化上浮。"""

    elide_mode = Qt.TextElideMode.ElideRight

    def __init__(
        self,
        text: str = "",
        role: str | None = None,
        parent: QWidget | None = None,
        wrap: bool = False,
        elide: bool = False,
        digits: bool = False,
    ) -> None:
        super().__init__(parent)
        self._elide = elide and not wrap
        self._digits = digits
        self._role = role
        self._full = ""
        self._raw_text: str | None = None
        self._role_key: tuple[Any, ...] | None = None
        self._elide_key: tuple[Any, ...] | None = None
        if role:
            self.setProperty("role", role)
        self.setWordWrap(wrap)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self._rise: motion.Tween | None = None
        self._apply_weight()
        self.set_text(text)

    def _weight_key(self) -> tuple[Any, ...]:
        return (
            self._role,
            bool(self._digits),
            theme.body_weight(),
            int(theme.BOLD_MIN_PX),
        )

    def _apply_weight(self) -> None:
        key = self._weight_key()
        if key == self._role_key:
            return
        self._role_key = key
        font = QFont(self.font())
        px = _ROLE_PIXEL_SIZES.get(self._role or "", 0)
        if px > 0:
            font.setPixelSize(px)
        font.setWeight(theme.body_weight())
        if self._digits or (px >= theme.BOLD_MIN_PX):
            theme.strong(font, digits=self._digits)
        else:
            font.setBold(False)
        self.setFont(font)

    def animate_changes(self) -> None:
        """为数值变化启用温和淡入上浮效果（用于大字指标）。"""
        self._rise = motion.Tween(self, self._rise_step, 260, 1.0)

    def set_text(self, text: str) -> None:
        value = t(str(text))
        if value == self._raw_text and self._full == value:
            # 文本未变：非省略标签无需重设；省略标签只在宽度/字体变化时重算。
            if self._elide:
                self._apply_elide()
            elif self.text() != value:
                self.setText(value)
            return
        if (
            self._rise is not None
            and self._full
            and value != self._full
            and self.isVisible()
            and not motion.reduced_motion()
        ):
            self.setGraphicsEffect(_Rise(self))
            self._rise.go(0.0, animate=False)
            self._rise.go(1.0)
        self._raw_text = value
        self._full = value
        if self._elide:
            self.setToolTip(value if value else "")
            self._apply_elide()
        elif self.text() != value:
            self.setText(value)

    def full_text(self) -> str:
        return self._full

    def set_role(self, role: str) -> None:
        if role == self._role and self._role_key == self._weight_key():
            return
        self._role = role
        set_prop(self, "role", role)
        self._apply_weight()

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        if self._elide:
            return QSize(0, hint.height())
        return hint

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        if self._elide:
            width = QFontMetrics(self.font()).horizontalAdvance(self._full) + 2
            return QSize(width, hint.height())
        return hint

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._elide:
            self._apply_elide()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if self._elide and event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._apply_elide()

    def _rise_step(self) -> None:
        effect = self.graphicsEffect()
        if not isinstance(effect, _Rise) or self._rise is None:
            return
        if self._rise.value >= 1.0:
            self.setGraphicsEffect(None)
            return
        effect.progress = float(self._rise.value)
        effect.update()

    _DOT = {"ok": "ok", "run": "pill_run_ink", "warn": "warn", "bad": "bad"}

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self.property("role") != "pill":
            return
        colour = self._DOT.get(str(self.property("tone") or ""))
        if colour is None or not self.text():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color(colour))
        painter.drawEllipse(QPointF(11.5, self.height() / 2), 3.5, 3.5)

    def _apply_elide(self) -> None:
        key = (self._full, max(0, self.width()), self.font().key())
        if key == self._elide_key:
            return
        self._elide_key = key
        metrics = QFontMetrics(self.font())
        width = max(0, self.width())
        shown = self._full
        if width > 0 and metrics.horizontalAdvance(shown) > width:
            shown = metrics.elidedText(shown, self.elide_mode, width)
        if self.text() != shown:
            self.setText(shown)


class _Rise(QGraphicsEffect):
    RISE_PX = 8

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.progress = 0.0

    def draw(self, painter: QPainter) -> None:
        painter.save()
        painter.setOpacity(self.progress)
        painter.translate(0, self.RISE_PX * (1 - self.progress))
        self.drawSource(painter)
        painter.restore()


# ---------------------------------------------------------------- buttons


_ICON_COLOUR = {
    "primary": "on_primary",
    "secondary": "ink",
    "ghost": "ghost_ink",
    "danger": "bad",
    "icon": "ink2",
    "flat": "ink2",
    "chip": "ink2",
    "stepper": "ink",
    "select": "ink2",
}


class Button(QPushButton):
    """胶囊按钮（支持 primary/secondary/ghost/danger/flat/icon/chip 与 sm/md/lg 尺寸及 SVG 图标）。"""

    ICON_GAP = 7
    QT_ICON_GAP = 4

    def __init__(
        self,
        text: str = "",
        kind: str = "secondary",
        icon_name: str | None = None,
        size: str | None = None,
        parent: QWidget | None = None,
        on_click: Callable[..., Any] | None = None,
    ) -> None:
        super().__init__(t(text), parent)
        self._icon_name = icon_name
        self._kind = kind
        self.setProperty("kind", kind)
        if size:
            self.setProperty("size", size)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._hover = motion.HoverFade(self, self.update)
        self._press = motion.Tween(self, self.update, 260, 0.0, QEasingCurve.Type.OutBack)
        self.pressed.connect(lambda: self._press.go(1.0))
        self.released.connect(lambda: self._press.go(0.0))
        self._refresh_icon()
        theme.on_theme_changed(self, self._refresh_icon)
        if on_click is not None:
            self.clicked.connect(lambda *_: on_click())

    def paintEvent(self, _event) -> None:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        rest = QStyleOptionButton(option)
        rest.state &= ~QStyle.StateFlag.State_MouseOver
        hot = QStyleOptionButton(option)
        hot.state |= QStyle.StateFlag.State_MouseOver
        hover = self._hover.value if self.isEnabled() else 0.0
        painter = QStylePainter(self)
        press = float(self._press.value)
        if press != 0:
            centre = QRectF(self.rect()).center()
            scale = 1.0 - 0.045 * press
            painter.translate(centre)
            painter.scale(scale, scale)
            painter.translate(-centre)
        if hover <= 0.0:
            painter.drawControl(QStyle.ControlElement.CE_PushButtonBevel, rest)
        elif hover >= 1.0:
            painter.drawControl(QStyle.ControlElement.CE_PushButtonBevel, hot)
        else:
            crossfade = self._kind in ("ghost", "icon")
            painter.setOpacity(1.0 - hover if crossfade else 1.0)
            painter.drawControl(QStyle.ControlElement.CE_PushButtonBevel, rest)
            painter.setOpacity(hover)
            painter.drawControl(QStyle.ControlElement.CE_PushButtonBevel, hot)
            painter.setOpacity(1.0)
        label = hot if hover >= 0.5 else rest
        btn_icon, text = self.icon(), self.text()
        if btn_icon.isNull() or not text:
            painter.drawControl(QStyle.ControlElement.CE_PushButtonLabel, label)
            return
        i_size = self.iconSize()
        text_width = self.fontMetrics().horizontalAdvance(text)
        shift = (i_size.width() + self.ICON_GAP) / 2
        left = (self.width() - i_size.width() - self.ICON_GAP - text_width) / 2
        mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
        pm = btn_icon.pixmap(i_size, self.devicePixelRatioF(), mode)
        top = (self.height() - i_size.height()) / 2
        painter.drawPixmap(QPointF(left, top), pm)
        label.icon = QIcon()
        label.rect = self.rect().translated(round(shift), 0)
        painter.drawControl(QStyle.ControlElement.CE_PushButtonLabel, label)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        if not self.icon().isNull() and self.text():
            hint.setWidth(hint.width() + self.ICON_GAP - self.QT_ICON_GAP)
        return hint

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        if not self.icon().isNull() and self.text():
            hint.setWidth(hint.width() + self.ICON_GAP - self.QT_ICON_GAP)
        return hint

    def set_label(self, text: str) -> None:
        value = t(text)
        if self.text() != value:
            self.setText(value)

    def set_icon_name(self, name: str | None) -> None:
        if name != self._icon_name:
            self._icon_name = name
            self._refresh_icon()

    def set_kind(self, kind: str) -> None:
        if kind != self._kind:
            self._kind = kind
            set_prop(self, "kind", kind)
            self._refresh_icon()

    def _refresh_icon(self) -> None:
        if not self._icon_name:
            self.setIcon(QIcon())
            return
        name = _ICON_COLOUR.get(self._kind, "ink")
        colour = theme.color("ink3") if not self.isEnabled() else theme.color(name)
        sz = 16 if self.property("size") != "sm" else 14
        self.setIcon(icons.icon(self._icon_name, colour, sz, 2.1))
        self.setIconSize(QSize(sz, sz))

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.EnabledChange,
            QEvent.Type.StyleChange,
            QEvent.Type.PaletteChange,
        ):
            self._refresh_icon()


def shell_buttons(box: Any) -> None:
    """将 Fluent ``MessageBox``/``MessageBoxBase`` 默认按钮替换为 Shell 统一样式按钮。"""
    for fluent, kind in ((box.yesButton, "primary"), (box.cancelButton, "secondary")):
        if fluent.isHidden():
            continue
        own = Button(fluent.text(), kind, on_click=fluent.click)
        own.setStyleSheet(theme.style_sheet())
        box.buttonLayout.addWidget(own, 1)
        fluent.hide()


# ---------------------------------------------------------------- icons


class IconTile(QWidget):
    """圆底图标块：含主题着色 Lucide SVG 图标与悬停 16% 平滑微放大。"""

    def __init__(
        self,
        icon_name: str,
        size: int = 30,
        icon_size: int | None = None,
        parent: QWidget | None = None,
        kind: str = "plain",
    ) -> None:
        super().__init__(parent)
        self._icon = icon_name
        self._size = size
        self._icon_size = icon_size or max(12, round(size * 0.56))
        self._kind = kind
        self._off = False
        self._hover: motion.HoverFade | None = None
        self.setFixedSize(size, size)
        theme.on_theme_changed(self, self.update)

    def follow_hover(self, source: QWidget) -> None:
        self._hover = motion.HoverFade(source, self.update)

    def set_icon(self, name: str, kind: str | None = None) -> None:
        kind = kind or self._kind
        if (name, kind) != (self._icon, self._kind):
            self._icon, self._kind = name, kind
            self.update()

    def set_off(self, off: bool) -> None:
        if off != self._off:
            self._off = off
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._off:
            bg, fg = theme.color("inset"), theme.color("ink3")
        else:
            fg, bg = theme.kind_colours(self._kind)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        if theme.shape("round_icons"):
            painter.drawEllipse(QRectF(0, 0, self._size, self._size))
        else:
            r = 5 if self._size >= 30 else 4
            painter.drawRoundedRect(QRectF(0, 0, self._size, self._size), r, r)
        grow = 1.0 + 0.16 * (self._hover.value if self._hover else 0.0)
        side = self._icon_size * grow
        offset = (self._size - side) / 2
        box = QRectF(offset, offset, side, side)
        icons.paint(painter, box, self._icon, fg, 1.9)


class IconLabel(QWidget):
    """纯线性着色的矢量小图标。"""

    def __init__(
        self,
        icon_name: str,
        size: int = 16,
        colour: str = "ink2",
        stroke: float = 2.0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._icon = icon_name
        self._colour = colour
        self._stroke = stroke
        self._size = size
        self.setFixedSize(size, size)
        theme.on_theme_changed(self, self.update)

    def set_icon(self, name: str, colour: str | None = None) -> None:
        changed = name != self._icon or (colour is not None and colour != self._colour)
        self._icon = name
        if colour is not None:
            self._colour = colour
        if changed:
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        icons.paint(
            painter,
            QRectF(0, 0, self._size, self._size),
            self._icon,
            theme.color(self._colour),
            self._stroke,
        )


HINT_LINE_CHARS = 26
HINT_LINE_WIDTH = 52
HINT_LINE_WIDTH_WIDE = 30
_CJK = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_HANGUL = re.compile(r"[\uac00-\ud7af]")


def wrap_hint(text: str) -> str:
    """将长提示语按阅读宽度折行。"""
    lines: list[str] = []
    for paragraph in str(text).strip().splitlines():
        if not _CJK.search(paragraph):
            width = HINT_LINE_WIDTH_WIDE if _HANGUL.search(paragraph) else HINT_LINE_WIDTH
            lines += textwrap.wrap(paragraph, width) or [""]
            continue
        while len(paragraph) > HINT_LINE_CHARS:
            lines.append(paragraph[:HINT_LINE_CHARS])
            paragraph = paragraph[HINT_LINE_CHARS:]
        lines.append(paragraph)
    return "\n".join(lines)


def attach_hint(widget: QWidget, text: str, below: bool = False) -> bool:
    """为控件绑定悬停说明气泡；空文本时返回 False。"""
    cleaned = str(text or "").strip()
    widget.setToolTip(wrap_hint(cleaned) if cleaned else "")
    if cleaned and not getattr(widget, "_hint_filter", None):
        try:
            from qfluentwidgets import ToolTipFilter, ToolTipPosition

            position = ToolTipPosition.BOTTOM if below else ToolTipPosition.TOP
            filt = ToolTipFilter(widget, 250, position)
            widget._hint_filter = filt  # type: ignore[attr-defined]
            widget.installEventFilter(filt)
        except Exception:
            pass
    return bool(cleaned)


class _Spin:
    """全应用共享的 33ms 旋转定时器（多个 Spinner/StateIcon 复用单个 QTimer）。

    motion.reduced_motion() 为 True（系统关闭动画或运行在桌面分身内）时完全不启动
    周期定时器，只静态绘制一次当前角度，避免 30Hz 持续制造 RDP 脏区。
    """

    timer: QTimer | None = None
    angle = 0.0
    widgets: set[QWidget] = set()

    @classmethod
    def add(cls, widget: QWidget) -> None:
        cls.widgets.add(widget)
        if motion.reduced_motion():
            cls._stop_timer()
            try:
                widget.update()
            except RuntimeError:
                cls.widgets.discard(widget)
            return
        if cls.timer is None:
            cls.timer = QTimer()
            cls.timer.setInterval(33)
            cls.timer.timeout.connect(cls._tick)
        if not cls.timer.isActive():
            cls.timer.start()

    @classmethod
    def _stop_timer(cls) -> None:
        if cls.timer is not None and cls.timer.isActive():
            cls.timer.stop()

    @classmethod
    def remove(cls, widget: QWidget) -> None:
        cls.widgets.discard(widget)
        if not cls.widgets:
            cls._stop_timer()

    @classmethod
    def _tick(cls) -> None:
        if motion.reduced_motion():
            cls._stop_timer()
            return
        cls.angle = (cls.angle + 12.0) % 360.0
        for widget in list(cls.widgets):
            try:
                widget.update()
            except RuntimeError:
                cls.widgets.discard(widget)


class StateIcon(QWidget):
    """任务行状态图标：``done`` / ``skip`` / ``fail`` / ``warn`` / ``wait`` / ``run`` / ``off``。"""

    ICONS = {
        "done": ("circle-check", "ok"),
        "skip": ("circle-minus", "skip"),
        "fail": ("circle-x", "bad"),
        "warn": ("circle-alert", "warn"),
        "wait": ("circle-dashed", "ink3"),
        "run": ("loader-circle", "run"),
        "off": ("circle-dashed", "line2"),
    }

    def __init__(
        self,
        state: str = "wait",
        size: int = 17,
        parent: QWidget | None = None,
        colour: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._state = state
        self._size = size
        self._colour = colour
        self.setFixedSize(size, size)
        self._sync_spin()
        theme.on_theme_changed(self, self.update)

    def state(self) -> str:
        return self._state

    def set_state(self, state: str) -> None:
        if state != self._state:
            self._state = state
            self._sync_spin()
            self.update()

    def _sync_spin(self) -> None:
        if self._state == "run" and self.isVisible():
            _Spin.add(self)
        else:
            _Spin.remove(self)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_spin()

    def hideEvent(self, event) -> None:
        _Spin.remove(self)
        super().hideEvent(event)

    def paintEvent(self, _event) -> None:
        name, colour = self.ICONS.get(self._state, self.ICONS["wait"])
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self._state == "run":
            painter.translate(self._size / 2, self._size / 2)
            painter.rotate(_Spin.angle)
            painter.translate(-self._size / 2, -self._size / 2)
        resolved = self._colour or colour
        icons.paint(
            painter,
            QRectF(0, 0, self._size, self._size),
            name,
            theme.color(resolved),
            2.2,
        )


class Spinner(StateIcon):
    def __init__(
        self,
        size: int = 14,
        parent: QWidget | None = None,
        colour: str | None = None,
    ) -> None:
        super().__init__("run", size, parent, colour)


# ---------------------------------------------------------------- toggle


class Toggle(QAbstractButton):
    """胶囊滑动开关（替代方形复选框）。"""

    PAD = 1

    def __init__(
        self,
        checked: bool = False,
        parent: QWidget | None = None,
        small: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        prefix = "toggle_sm" if small else "toggle"
        self._w, self._h = theme.size(f"{prefix}_w"), theme.size(f"{prefix}_h")
        self.setFixedSize(self._w + 2 * self.PAD, self._h + 2 * self.PAD)
        self._pos = 1.0 if checked else 0.0
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(300)
        spring = QEasingCurve(QEasingCurve.Type.OutBack)
        spring.setOvershoot(1.2)
        self._anim.setEasingCurve(spring)
        self.toggled.connect(self._animate)
        self._held = motion.Tween(self, self.update, 120, 0.0)
        self.pressed.connect(lambda: self._held.go(1.0))
        self.released.connect(lambda: self._held.go(0.0))
        theme.on_theme_changed(self, self.update)

    def _get_knob(self) -> float:
        return self._pos

    def _set_knob(self, value: float) -> None:
        self._pos = value
        self.update()

    knob = Property(float, _get_knob, _set_knob)

    def set_checked_quietly(self, checked: bool) -> None:
        if self.isChecked() == checked:
            return
        self.blockSignals(True)
        self.setChecked(checked)
        self.blockSignals(False)
        self._anim.stop()
        self._pos = 1.0 if checked else 0.0
        self.update()

    def _animate(self, checked: bool) -> None:
        self._anim.stop()
        target = 1.0 if checked else 0.0
        if motion.reduced_motion() or not self.isVisible():
            self._pos = target
            self.update()
            return
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(target)
        self._anim.start()

    def sizeHint(self) -> QSize:
        return QSize(self._w + 2 * self.PAD, self._h + 2 * self.PAD)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.PAD, self.PAD)
        on = theme.color("primary")
        off = theme.color("well2")
        mix_val = max(0.0, min(1.0, self._pos))
        track = QColor(
            round(off.red() + (on.red() - off.red()) * mix_val),
            round(off.green() + (on.green() - off.green()) * mix_val),
            round(off.blue() + (on.blue() - off.blue()) * mix_val),
        )
        if not self.isEnabled():
            track.setAlphaF(0.45)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(track)
        r = self._h / 2
        painter.drawRoundedRect(QRectF(0, 0, self._w, self._h), r, r)
        inset = 4
        knob_h = self._h - inset * 2
        knob_w = knob_h
        held = float(self._held.value) * 4
        travel = self._w - knob_w - inset * 2 - held
        x = inset + travel * self._pos
        painter.setBrush(theme.color("knob" if self.isEnabled() else "raised"))
        painter.drawRoundedRect(
            QRectF(x, inset, knob_w + held, knob_h), knob_h / 2, knob_h / 2
        )


class OptionSwitch(Button):
    """在两个互斥选项间一键切换的小型按钮。"""

    changed = Signal(str)

    def __init__(
        self,
        off: str,
        on: str,
        current: str | None = None,
        parent: QWidget | None = None,
        labels: dict[str, str] | None = None,
    ) -> None:
        self._options = (off, on)
        self._labels = dict(labels or {})
        self._value = on if current == on else off
        super().__init__(
            self._label(self._value), "secondary", "arrow-left-right", "sm", parent
        )
        self.clicked.connect(self._flip)

    def _label(self, value: str) -> str:
        return self._labels.get(value, value)

    def _flip(self) -> None:
        self.set_value(
            self._options[0] if self._value == self._options[1] else self._options[1]
        )

    def value(self) -> str:
        return self._value

    def set_value(self, value: str | None, quiet: bool = False) -> None:
        chosen = value if value in self._options else self._options[0]
        if chosen == self._value:
            return
        self._value = chosen
        self.setText(t(self._label(chosen)))
        if not quiet:
            self.changed.emit(chosen)


class KeyCap(QAbstractButton):
    """键帽风格快捷键选择器。"""

    changed = Signal(str)

    def __init__(
        self,
        options: Iterable[str],
        current: str,
        parent: QWidget | None = None,
        labels: dict[str, str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._options = list(options)
        self._labels = dict(labels or {})
        self._value = current if current in self._options else self._options[0]
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._press = motion.Tween(self, self.update, 160, 0.0)
        self.pressed.connect(lambda: self._press.go(1.0))
        self.released.connect(lambda: self._press.go(0.0))
        self.clicked.connect(self._open_menu)
        font = QFont(self.font())
        font.setPixelSize(theme.size("text_lg"))
        self.setFont(font)
        self._refresh()

    def _label(self, value: str) -> str:
        return t(self._labels.get(value, value))

    def _refresh(self) -> None:
        self.setText(self._label(self._value))
        self.setFixedSize(self.sizeHint())
        self.update()

    def value(self) -> str:
        return self._value

    def options(self) -> list[str]:
        return list(self._options)

    def set_value(self, value: str, quiet: bool = True) -> None:
        if value not in self._options or value == self._value:
            return
        self._value = value
        self._refresh()
        if not quiet:
            self.changed.emit(value)

    def _open_menu(self) -> None:
        try:
            from qfluentwidgets import Action, RoundMenu

            menu: Any = RoundMenu(parent=self)
            action_cls: Any = Action
        except Exception:
            menu = QMenu(self)
            action_cls = None

        for option in self._options:
            if action_cls is not None:
                act = action_cls(self._label(option), menu)
                act.setCheckable(True)
                act.setChecked(option == self._value)
                act.triggered.connect(
                    lambda _on=False, o=option: self.set_value(o, quiet=False)
                )
                menu.addAction(act)
            else:
                act = menu.addAction(self._label(option))
                act.setCheckable(True)
                act.setChecked(option == self._value)
                act.triggered.connect(
                    lambda _on=False, o=option: self.set_value(o, quiet=False)
                )
        menu.exec(self.mapToGlobal(QPoint(0, self.height() + 4)))

    def sizeHint(self) -> QSize:
        metrics = QFontMetrics(self.font())
        widest = max(metrics.horizontalAdvance(self._label(o)) for o in self._options)
        height = theme.size("control_sm")
        return QSize(max(height + 6, widest + 22), height)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -1.5)
        drop = 1.0 * float(self._press.value)
        rect.translate(0, drop)
        c = float(theme.size("corner_small"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("hair2"))
        painter.drawRoundedRect(rect.translated(0, 1.5 - drop), c, c)
        hot = self.underMouse() and self.isEnabled()
        painter.setPen(QPen(theme.color("primary" if hot else "hair"), 1))
        painter.setBrush(theme.color("well"))
        painter.drawRoundedRect(rect, c, c)
        painter.setPen(theme.color("ink" if self.isEnabled() else "ink3"))
        painter.setFont(theme.body_font(self.font()))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())


class Stepper(QFrame):
    """带 -/+ 按钮与可输入数字框的胶囊步进器。"""

    valueChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("stepper", True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._low, self._high, self._step, self._value = 0, 99, 1, 0
        self._special = ""
        layout = hbox(self, (3, 3, 3, 3), 0)
        self._minus = Button(
            "", "stepper", "minus", "sm", self, on_click=lambda: self._nudge(-1)
        )
        self._plus = Button(
            "", "stepper", "plus", "sm", self, on_click=lambda: self._nudge(1)
        )
        self._edit = QLineEdit(self)
        self._edit.setObjectName("stepperEdit")
        self._edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._edit.setFrame(False)
        self._edit.editingFinished.connect(self._typed)
        layout.addWidget(self._minus)
        layout.addWidget(self._edit, 1)
        layout.addWidget(self._plus)
        self.setFixedHeight(theme.size("control_md"))
        self.setFixedWidth(theme.size("control_md") * 4)
        self._show()

    def setRange(self, low: int, high: int) -> None:
        self._low, self._high = int(low), int(high)
        self.setValue(self._value)

    def setMinimum(self, low: int) -> None:
        self.setRange(low, self._high)

    def setMaximum(self, high: int) -> None:
        self.setRange(self._low, high)

    def setSingleStep(self, step: int) -> None:
        self._step = max(1, int(step))

    def setSpecialValueText(self, text: str) -> None:
        self._special = text
        self._show()

    def value(self) -> int:
        return self._value

    def setValue(self, value: int) -> None:
        value = max(self._low, min(self._high, int(value)))
        changed = value != self._value
        self._value = value
        self._show()
        if changed and not self.signalsBlocked():
            self.valueChanged.emit(value)

    def _nudge(self, direction: int) -> None:
        self.setValue(self._value + direction * self._step)

    def _typed(self) -> None:
        text = self._edit.text().strip()
        if self._special and text == self._special:
            self.setValue(self._low)
            return
        try:
            self.setValue(int(text))
        except ValueError:
            self._show()

    def _show(self) -> None:
        shown = (
            self._special
            if self._special and self._value == self._low
            else str(self._value)
        )
        if self._edit.text() != shown:
            self._edit.setText(shown)
        self._minus.setEnabled(self._value > self._low)
        self._plus.setEnabled(self._value < self._high)


class _SliderTrack(QWidget):
    def __init__(self, owner: "Slider") -> None:
        super().__init__(owner)
        self._owner = owner
        knob = theme.size("slider_knob")
        self.PAD = knob // 2 + 3
        self.setMinimumWidth(120)
        self.setFixedHeight(theme.size("control_md"))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._hover = motion.HoverFade(self, self.update)
        self._held = motion.Tween(self, self.update, 260, 0.0, QEasingCurve.Type.OutBack)
        self._pos = motion.Tween(self, self.update, 180, 0.0)
        self._drag = False
        self._key_focus = False

    def sizeHint(self) -> QSize:
        return QSize(180, theme.size("control_md"))

    def _span(self) -> tuple[float, float]:
        return self.PAD, max(1.0, self.width() - 2 * self.PAD)

    def _fraction_at(self, x: float) -> float:
        left, width = self._span()
        return max(0.0, min(1.0, (x - left) / width))

    def show_fraction(self, fraction: float, animate: bool) -> None:
        self._pos.go(fraction, animate=animate and not self._drag)

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        self._drag = True
        self._held.go(1.0)
        self._owner._slide_to(self._fraction_at(event.position().x()), jump=True)

    def mouseMoveEvent(self, event) -> None:
        if self._drag:
            self._owner._slide_to(self._fraction_at(event.position().x()), jump=False)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag:
            self._drag = False
            self._held.go(0.0)
            self._owner._settle()
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:
        if not self.hasFocus():
            event.ignore()
            return
        steps = 1 if event.angleDelta().y() > 0 else -1 if event.angleDelta().y() < 0 else 0
        self._owner._nudge(steps)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        moves = {
            Qt.Key.Key_Left: -1,
            Qt.Key.Key_Down: -1,
            Qt.Key.Key_Right: 1,
            Qt.Key.Key_Up: 1,
            Qt.Key.Key_PageDown: -10,
            Qt.Key.Key_PageUp: 10,
        }
        if key in moves:
            self._owner._nudge(moves[key])
        elif key == Qt.Key.Key_Home:
            self._owner.setValue(self._owner.minimum())
        elif key == Qt.Key.Key_End:
            self._owner.setValue(self._owner.maximum())
        else:
            super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self._key_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
        )
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        enabled = self.isEnabled()
        left, width = self._span()
        mid = self.height() / 2
        bar = theme.size("slider_track")
        fraction = max(0.0, min(1.0, float(self._pos.value)))
        x = left + width * fraction
        well = theme.color("well2")
        on = theme.color("primary")
        if not enabled:
            well.setAlphaF(0.6)
            on = theme.color("ink3")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(well)
        top = mid - bar / 2
        painter.drawRoundedRect(
            QRectF(left - bar / 2, top, width + bar, bar), bar / 2, bar / 2
        )
        painter.setBrush(on)
        painter.drawRoundedRect(
            QRectF(left - bar / 2, top, x - left + bar, bar), bar / 2, bar / 2
        )
        stops = self._owner._stop_fractions()
        if len(stops) > 1:
            for stop in stops:
                dot = theme.color("on_accent" if stop <= fraction else "ink3")
                dot.setAlphaF(0.55)
                painter.setBrush(dot)
                painter.drawEllipse(QPointF(left + width * stop, mid), 1.5, 1.5)
        knob = theme.size("slider_knob")
        hover = 0.5 * float(self._hover.value) if enabled else 0.0
        grow = 1.0 + 0.12 * max(float(self._held.value), hover)
        r = knob / 2 * grow
        centre = QPointF(x, mid)
        if self.hasFocus() and self._key_focus and enabled:
            ring = theme.color("primary")
            ring.setAlphaF(0.28)
            painter.setBrush(ring)
            painter.drawEllipse(centre, r + 4, r + 4)
        painter.setBrush(theme.color("shadow", 0.18 if enabled else 0.08))
        painter.drawEllipse(QPointF(x, mid + 1), r, r)
        painter.setBrush(theme.color("knob" if enabled else "raised"))
        painter.setPen(QPen(theme.color("hair2"), 1))
        painter.drawEllipse(centre, r - 0.5, r - 0.5)


class Slider(QWidget):
    """带右侧可输入数值框的滑动条（支持整数、浮点小数、步进刻度与单位后缀）。"""

    valueChanged = Signal(object)

    def __init__(self, parent: QWidget | None = None, decimals: int = 0) -> None:
        super().__init__(parent)
        self._decimals = max(0, int(decimals))
        self._low, self._high = 0, 99
        self._step: int | float = 1 if not self._decimals else 10**-self._decimals
        self._value: int | float = self._low
        self._special = ""
        self._suffix = ""
        self._stops: list[Any] = []
        self._box_width = 0
        self._box_floor = 0
        layout = hbox(self, (0, 0, 0, 0), theme.size("gap_sm"))
        self.track = _SliderTrack(self)
        layout.addWidget(self.track, 1)
        self.box = QFrame(self)
        self.box.setProperty("stepper", True)
        self.box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.box.setFixedHeight(theme.size("control_md"))
        inner = hbox(self.box, (10, 0, 10, 0), theme.size("gap_xs"))
        self._edit = QLineEdit(self.box)
        self._edit.setObjectName("stepperEdit")
        self._edit.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._edit.setFrame(False)
        self._edit.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self._edit.editingFinished.connect(self._typed)
        self.edit = self._edit
        self._unit = Text("", "muted", self.box)
        self._unit.hide()
        inner.addWidget(self._edit, 1)
        inner.addWidget(self._unit)
        layout.addWidget(self.box)
        self.setFixedHeight(theme.size("control_md"))
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._fit_box()
        self._show(animate=False)

    def setRange(self, low: Any, high: Any) -> None:
        self._low, self._high = self._cast(low), self._cast(max(low, high))
        self._fit_box()
        self.setValue(self._value)
        self._show(animate=False)

    def setMinimum(self, low: Any) -> None:
        self.setRange(low, self._high)

    def setMaximum(self, high: Any) -> None:
        self.setRange(self._low, high)

    def minimum(self) -> Any:
        return self._low

    def maximum(self) -> Any:
        return self._high

    def setSingleStep(self, step: Any) -> None:
        if self._decimals:
            self._step = max(float(step), 10**-self._decimals)
        else:
            self._step = max(1, int(step))

    def setDecimals(self, decimals: int) -> None:
        self._decimals = max(0, int(decimals))
        self._fit_box()
        self._show(animate=False)

    def setSpecialValueText(self, text: str) -> None:
        self._special = t(text) if text else ""
        self._fit_box()
        self._show(animate=False)

    def setSuffix(self, unit: str) -> None:
        self._suffix = unit
        self._unit.set_text(unit)
        self._unit.setVisible(bool(unit))
        self._fit_box()
        self._show(animate=False)

    def setStops(self, values: Iterable[Any]) -> None:
        self._stops = sorted(
            {self._cast(v) for v in values if self._low <= v <= self._high}
        )
        self.track.update()

    def value(self) -> Any:
        return self._value

    @staticmethod
    def same_box_width(sliders: Iterable["Slider"]) -> None:
        items = list(sliders)
        if not items:
            return
        widest = max(s._box_width for s in items)
        for s in items:
            s._box_floor = widest
            s._fit_box()

    def setValue(self, value: Any) -> None:
        val = self._cast(max(self._low, min(self._high, value)))
        changed = val != self._value
        self._value = val
        self._show(animate=True)
        if changed and not self.signalsBlocked():
            self.valueChanged.emit(val)

    def _cast(self, value: Any) -> Any:
        if self._decimals:
            return round(float(value), self._decimals)
        return int(round(float(value)))

    def _text(self, value: Any) -> str:
        if self._special and value == self._low:
            return self._special
        if self._decimals:
            return f"{value:.{self._decimals}f}"
        return str(value)

    def _fit_box(self) -> None:
        font = QFont(self.font())
        font.setPixelSize(theme.size("text_lg"))
        metrics = QFontMetrics(font)
        samples = [self._text(self._low), self._text(self._high)]
        if self._special:
            samples.append(self._special)
        widest = max(metrics.horizontalAdvance(sample) for sample in samples) + 6
        self._edit.setMinimumWidth(widest)
        unit = 0
        if self._suffix:
            unit_font = QFont(self.font())
            unit_font.setPixelSize(theme.size("text_sm"))
            unit = QFontMetrics(unit_font).horizontalAdvance(t(self._suffix))
            unit += theme.size("gap_xs") + 2
        self._box_width = max(theme.size("control_md") + 8, widest + unit + 22)
        self.box.setFixedWidth(max(self._box_width, self._box_floor))

    def _range(self) -> float:
        return float(self._high - self._low) or 1.0

    def _fraction_of(self, value: Any) -> float:
        stops = self._stops
        if len(stops) > 1:
            if value <= stops[0]:
                return 0.0
            for index in range(1, len(stops)):
                if value <= stops[index]:
                    a, b = stops[index - 1], stops[index]
                    part = (value - a) / (b - a) if b != a else 0.0
                    return (index - 1 + part) / (len(stops) - 1)
            return 1.0
        return (value - self._low) / self._range()

    def _stop_fractions(self) -> list[float]:
        stops = self._stops
        if len(stops) > 1:
            return [index / (len(stops) - 1) for index in range(len(stops))]
        return []

    def _value_at(self, fraction: float) -> Any:
        stops = self._stops
        if len(stops) > 1:
            return stops[round(fraction * (len(stops) - 1))]
        raw = self._low + fraction * self._range()
        steps = round((raw - self._low) / self._step)
        return self._low + steps * self._step

    def _slide_to(self, fraction: float, jump: bool) -> None:
        self.setValue(self._value_at(fraction))
        if not jump:
            self.track.show_fraction(self._fraction_of(self._value), animate=False)

    def _settle(self) -> None:
        self.track.show_fraction(self._fraction_of(self._value), animate=True)

    def _nudge(self, steps: int) -> None:
        if not steps:
            return
        stops = self._stops
        if len(stops) > 1:
            if steps > 0:
                ahead = [v for v in stops if v > self._value]
                target = ahead[min(len(ahead), steps) - 1] if ahead else stops[-1]
            else:
                behind = [v for v in stops if v < self._value]
                target = behind[max(-len(behind), steps)] if behind else stops[0]
            self.setValue(target)
            return
        if abs(steps) >= 10:
            sz = max(self._step, self._range() / 10)
            if not self._decimals:
                sz = max(self._step, int(round(sz / self._step)) * self._step)
            self.setValue(self._value + (1 if steps > 0 else -1) * sz)
            return
        self.setValue(self._value + steps * self._step)

    def _typed(self) -> None:
        text = self._edit.text().strip()
        if self._special and text == self._special:
            self.setValue(self._low)
            return
        try:
            self.setValue(float(text) if self._decimals else int(float(text)))
        except ValueError:
            pass
        self._edit.setText(self._text(self._value))

    def _show(self, animate: bool) -> None:
        shown = self._text(self._value)
        if self._edit.text() != shown and not self._edit.hasFocus():
            self._edit.setText(shown)
        elif (
            self._edit.hasFocus()
            and self._edit.text() != shown
            and not self._edit.isModified()
        ):
            self._edit.setText(shown)
        special = bool(self._special) and self._value == self._low
        self._unit.setVisible(bool(self._suffix) and not special)
        self.track.show_fraction(self._fraction_of(self._value), animate=animate)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.EnabledChange:
            self.track.update()


class Select(Button):
    """圆角下拉选择按钮（与同排控制条共享 ``control_md`` 高度）。"""

    currentIndexChanged = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("", "select", None, None, parent)
        self._items: list[tuple[str, object]] = []
        self._index = -1
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.clicked.connect(self._open_menu)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        hot = self.underMouse() and self.isEnabled()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("fill_hover" if hot else "fill"))
        body = QRectF(self.rect())
        painter.drawRoundedRect(body, body.height() / 2, body.height() / 2)
        painter.setPen(theme.color("ink" if self.isEnabled() else "ink3"))
        painter.setFont(theme.body_font(self.font()))
        painter.drawText(
            body.adjusted(14, 0, -36, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            self.text(),
        )
        sz = 14
        rect = QRectF(self.width() - sz - 14, (self.height() - sz) / 2, sz, sz)
        icons.paint(painter, rect, "chevron-down", theme.color("ink2"), 2.2)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        metrics = self.fontMetrics()
        widest = max(
            (metrics.horizontalAdvance(text) for text, _ in self._items), default=0
        )
        return QSize(max(hint.width(), widest + 54), hint.height())

    def addItem(self, text: str, userData: Any = None) -> None:
        self._items.append((text, userData))
        if self._index < 0:
            self.setCurrentIndex(0)

    def addItems(self, texts: Iterable[str]) -> None:
        for text in texts:
            self.addItem(text)

    def clear(self) -> None:
        self._items.clear()
        self._index = -1
        self.setText("")

    def count(self) -> int:
        return len(self._items)

    def itemData(self, index: int) -> Any:
        return self._items[index][1] if 0 <= index < len(self._items) else None

    def currentIndex(self) -> int:
        return self._index

    def currentText(self) -> str:
        return self._items[self._index][0] if 0 <= self._index < len(self._items) else ""

    def currentData(self) -> Any:
        return self.itemData(self._index)

    def setCurrentIndex(self, index: int) -> None:
        if not 0 <= index < len(self._items) or index == self._index:
            return
        self._index = index
        self.setText(self._items[index][0])
        if not self.signalsBlocked():
            self.currentIndexChanged.emit(index)

    def setCurrentText(self, text: str) -> None:
        for index, (item_text, _data) in enumerate(self._items):
            if item_text == text:
                self.setCurrentIndex(index)
                return

    def _open_menu(self) -> None:
        try:
            from qfluentwidgets import Action, RoundMenu

            menu: Any = RoundMenu(parent=self)
            action_cls: Any = Action
        except Exception:
            menu = QMenu(self)
            action_cls = None

        for index, (text, _data) in enumerate(self._items):
            if action_cls is not None:
                act = action_cls(text, menu)
            else:
                act = menu.addAction(text)
            act.setCheckable(True)
            act.setChecked(index == self._index)
            act.triggered.connect(lambda _on=False, i=index: self.setCurrentIndex(i))
            if action_cls is not None:
                menu.addAction(act)
        menu.setMinimumWidth(self.width())
        menu.exec(self.mapToGlobal(QPoint(0, self.height() + 4)))


def empty_state(
    card: QWidget,
    icon_name: str,
    title: str,
    desc: str = "",
    action_text: str = "",
    on_action: Callable[[], None] | None = None,
) -> None:
    """将空状态提示（居中大圆图标 + 标题 + 副标题 + 可选操作按钮）填充到 ``card``。"""
    layout = vbox(card, (20, 26, 20, 26), 6)
    tile = IconTile(icon_name, 56, 24)
    layout.addWidget(tile, 0, Qt.AlignmentFlag.AlignHCenter)
    layout.addSpacing(4)
    head = Text(title, "h3")
    head.setAlignment(Qt.AlignmentFlag.AlignCenter)
    layout.addWidget(head)
    if desc:
        line = Text(desc, "muted", wrap=True)
        line.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(line)
    if action_text:
        layout.addSpacing(6)
        btn = Button(action_text, "secondary", size="sm", parent=card, on_click=on_action)
        layout.addWidget(btn, 0, Qt.AlignmentFlag.AlignHCenter)


class EmptyState(Card):
    """标准空状态卡片组件（居中大圆图标 + 标题 + 说明 + 可选操作按钮）。"""

    def __init__(
        self,
        icon_name: str = "sparkles",
        title: str = "",
        desc: str = "",
        parent: QWidget | None = None,
        action_text: str = "",
        on_action: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        empty_state(
            self,
            icon_name,
            title,
            desc,
            action_text=action_text,
            on_action=on_action,
        )


# ---------------------------------------------------------------- segmented


class Segmented(QFrame):
    """滑动胶囊分段选择器（适用于 <=4 项枚举及 淡紫/深色 主题切换）。"""

    changed = Signal(str)

    def __init__(
        self,
        options: Iterable[str],
        current: str | None = None,
        parent: QWidget | None = None,
        labels: dict[str, str] | None = None,
        accent: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setProperty("segmented", True)
        self._accent = accent
        self._last: QPushButton | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = hbox(self, (3, 3, 3, 3), 2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for option in options:
            button = QPushButton(t((labels or {}).get(option, option)), self)
            button.setProperty("seg", True)
            button.setProperty("segAccent", accent)
            if accent:
                font = QFont(button.font())
                font.setStyleStrategy(QFont.StyleStrategy.NoSubpixelAntialias)
                button.setFont(font)
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(
                lambda _checked=False, val=option: self._clicked(val)
            )
            self._group.addButton(button)
            layout.addWidget(button)
            self._buttons[option] = button
            button.toggled.connect(lambda on, b=button: on and self._slide_to(b))
        self._pill = motion.Tween(
            self, self.update, 380, QRectF(), QEasingCurve.Type.OutBack
        )
        self.set_value(current)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        theme.on_theme_changed(self, self.update)

    def _checked(self) -> QPushButton | None:
        return next((b for b in self._buttons.values() if b.isChecked()), None)

    def _slide_to(self, button: QPushButton) -> None:
        if not self._pill.running():
            self._pill.value = QRectF(self._last.geometry()) if self._last else QRectF()
        self._last = button
        start = self._pill.value
        self._pill.go(QRectF(button.geometry()), animate=not start.isEmpty())

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        button = self._checked()
        if button is None:
            return
        rect = (
            QRectF(self._pill.value)
            if self._pill.running()
            else QRectF(button.geometry())
        )
        if rect.isEmpty():
            return
        bounds = QRectF(self.rect()).adjusted(2.5, 2.5, -2.5, -2.5)
        rect = rect.intersected(bounds)
        if rect.width() < 4 or rect.height() < 4:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._accent:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.color("accent"))
        else:
            painter.setPen(QPen(theme.color("hair"), 1))
            painter.setBrush(theme.color("raised"))
        c = theme.seg_item_radius(rect.height())
        painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), c, c)

    def _clicked(self, value: str) -> None:
        self.changed.emit(value)

    def button(self, option: str) -> QPushButton | None:
        return self._buttons.get(option)

    def set_value(self, value: str | None) -> None:
        button = self._buttons.get(value) if value is not None else None
        if button is not None and not button.isChecked():
            button.setChecked(True)

    def set_label(self, option: str, text: str) -> None:
        button = self._buttons.get(option)
        if button is not None and button.text() != text:
            button.setText(text)
            self.update()

    def value(self) -> str | None:
        for option, button in self._buttons.items():
            if button.isChecked():
                return option
        return None


# ---------------------------------------------------------------- check chip


class CheckBox(QAbstractButton):
    """矢量勾选复选框（按屏幕分辨率绘制对勾路径，高分屏不断笔）。"""

    def __init__(
        self,
        text: str = "",
        checked: bool = False,
        parent: QWidget | None = None,
        box: int | None = None,
    ) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setText(t(text))
        self._box = box or theme.size("check")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._on = motion.Tween(self, self.update, 200, 1.0 if checked else 0.0)
        self.toggled.connect(lambda on: self._on.go(1.0 if on else 0.0))
        self._press = motion.Tween(
            self, self.update, 220, 0.0, QEasingCurve.Type.OutBack
        )
        self.pressed.connect(lambda: self._press.go(1.0))
        self.released.connect(lambda: self._press.go(0.0))
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        theme.on_theme_changed(self, self.update)

    def set_checked_quietly(self, checked: bool) -> None:
        if self.isChecked() != checked:
            self.blockSignals(True)
            self.setChecked(checked)
            self.blockSignals(False)
            self._on.go(1.0 if checked else 0.0, animate=False)

    def sizeHint(self) -> QSize:
        metrics = QFontMetrics(self.font())
        width = self._box + (
            8 + metrics.horizontalAdvance(self.text()) if self.text() else 0
        )
        return QSize(width + 2, max(self._box, metrics.height() + 4))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = (self.height() - self._box) / 2
        rect = QRectF(0.75, y + 0.75, self._box - 1.5, self._box - 1.5)
        c = min(float(theme.size("corner_small")), self._box * 0.32)
        on = float(self._on.value)
        painter.save()
        press = float(self._press.value)
        if press:
            centre = rect.center()
            scale = 1.0 - 0.14 * press
            painter.translate(centre)
            painter.scale(scale, scale)
            painter.translate(-centre)
        if on < 1.0:
            hot = self.underMouse() and self.isEnabled()
            painter.setPen(QPen(theme.color("primary" if hot else "hair2"), 1.5))
            painter.setBrush(theme.color("raised"))
            painter.drawRoundedRect(rect, c, c)
        if on > 0.0:
            painter.save()
            painter.setOpacity(min(1.0, on * 1.6))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.color("primary"))
            painter.drawRoundedRect(rect, c, c)
            inner = self._box - 4
            if self._on.target == 1.0 and on < 1.0:
                painter.setOpacity(1.0)
                reveal = max(0.0, (on - 0.25) / 0.75)
                painter.setClipRect(QRectF(0, 0, 2 + inner * reveal, self.height()))
            else:
                painter.setOpacity(on)
            box = rect.width()
            tick = QPainterPath(QPointF(rect.x() + box * 0.25, rect.y() + box * 0.52))
            tick.lineTo(rect.x() + box * 0.43, rect.y() + box * 0.70)
            tick.lineTo(rect.x() + box * 0.76, rect.y() + box * 0.32)
            pen = QPen(theme.color("on_primary"), max(1.6, box * 0.12))
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(tick)
            painter.restore()
        painter.restore()
        if self.text():
            painter.setPen(theme.color("ink" if self.isEnabled() else "ink3"))
            painter.setFont(theme.body_font(self.font()))
            text_rect = QRectF(
                self._box + 8, 0, self.width() - self._box - 8, self.height()
            )
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                self.text(),
            )


# ---------------------------------------------------------------- progress


class Ring(QWidget):
    """平滑抗锯齿环形进度指示器（中间显示完成大字与 ``/ total`` 或副标题）。"""

    def __init__(
        self,
        size: int = 112,
        width: int = 10,
        parent: QWidget | None = None,
        *,
        subtitle: str = "",
    ) -> None:
        super().__init__(parent)
        self._done = 0
        self._total = 0
        self._size = size
        self._width = width
        self._subtitle = subtitle
        self._arc = motion.Tween(self, self.update, 320, 0.0)
        self.setFixedSize(size, size)
        theme.on_theme_changed(self, self.update)

    def set_progress(self, done: int, total: int, subtitle: str | None = None) -> None:
        changed = (done, total) != (self._done, self._total)
        if subtitle is not None and subtitle != self._subtitle:
            self._subtitle = subtitle
            changed = True
        if changed:
            self._done, self._total = done, total
            self._arc.go(
                min(1.0, done / total) if total > 0 and done > 0 else 0.0
            )
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inset = self._width / 2 + 1
        rect = QRectF(inset, inset, self._size - 2 * inset, self._size - 2 * inset)
        full = self._total and self._done >= self._total
        arc = theme.color("ok") if full else theme.color("primary")
        pen = QPen(theme.color("track"), self._width)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.setPen(pen)
        painter.drawEllipse(rect)
        if self._arc.value > 0:
            span = -360.0 * float(self._arc.value)
            pen = QPen(arc, self._width)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            painter.drawArc(rect, 90 * 16, int(span * 16))

        big = QFont(self.font())
        big.setPixelSize(round(self._size * 0.27))
        theme.strong(big, digits=True)
        small = theme.body_font(self.font())
        small.setPixelSize(max(11, round(self._size * 0.12)))
        done_text = str(self._done)
        if self._subtitle:
            painter.setPen(theme.color("ink"))
            painter.setFont(big)
            painter.drawText(
                QRectF(0, 0, self._size, self._size * 0.60),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                done_text,
            )
            painter.setPen(theme.color("ink3"))
            painter.setFont(small)
            painter.drawText(
                QRectF(0, self._size * 0.56, self._size, self._size * 0.34),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                self._subtitle,
            )
            return

        total_text = f"/ {self._total}"
        inner_w = max(24.0, self._size - 2 * self._width - 16)
        big_w = QFontMetrics(big).horizontalAdvance(done_text)
        small_w = QFontMetrics(small).horizontalAdvance(total_text)
        if big_w + small_w + 6 > inner_w:
            painter.setPen(theme.color("ink"))
            painter.setFont(big)
            painter.drawText(
                QRectF(0, 0, self._size, self._size * 0.58),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
                done_text,
            )
            painter.setPen(theme.color("ink3"))
            painter.setFont(small)
            painter.drawText(
                QRectF(0, self._size * 0.57, self._size, self._size * 0.32),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                total_text,
            )
            return
        x = (self._size - big_w - small_w - 4) / 2
        base = self._size / 2 + QFontMetrics(big).capHeight() / 2
        painter.setPen(theme.color("ink"))
        painter.setFont(big)
        painter.drawText(QPointF(x, base), done_text)
        painter.setPen(theme.color("ink3"))
        painter.setFont(small)
        painter.drawText(QPointF(x + big_w + 4, base), total_text)


class ProgressRing(Ring):
    """``Ring`` 兼容别名，支持 ``(diameter, stroke, parent, subtitle=...)`` 调用签名。"""

    def __init__(
        self,
        diameter: int = 118,
        stroke: int = 11,
        parent: QWidget | None = None,
        *,
        subtitle: str = "",
    ) -> None:
        super().__init__(size=diameter, width=stroke, parent=parent, subtitle=subtitle)


class SegBar(QWidget):
    """分段任务进度条：按 done / skip / fail / run / wait 着色并平滑过渡。"""

    def __init__(self, parent: QWidget | None = None, height: int = 8) -> None:
        super().__init__(parent)
        self._states: list[str] = []
        self._before: list[str] = []
        self._fade = motion.Tween(self, self.update, 260, 1.0)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.on_theme_changed(self, self.update)

    def set_states(self, states: list[str]) -> None:
        if states != self._states:
            same_count = len(states) == len(self._states)
            self._before = self._states if same_count else list(states)
            self._states = list(states)
            self._fade.go(0.0, animate=False)
            self._fade.go(1.0, animate=same_count)

    def paintEvent(self, _event) -> None:
        if not self._states:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        gap = 3.0
        count = len(self._states)
        width = (self.width() - gap * (count - 1)) / count
        colours = {
            "done": theme.color("ok"),
            "skip": theme.color("skip"),
            "fail": theme.color("bad"),
            "run": theme.color("accent"),
            "wait": theme.color("track"),
        }
        painter.setPen(Qt.PenStyle.NoPen)
        fade = float(self._fade.value)
        for index, state in enumerate(self._states):
            colour = colours.get(state, colours["wait"])
            before = self._before[index] if index < len(self._before) else state
            if fade < 1.0 and before != state:
                colour = mix(colours.get(before, colours["wait"]), colour, fade)
            painter.setBrush(colour)
            x = index * (width + gap)
            painter.drawRoundedRect(
                QRectF(x, 0, width, self.height()), theme.corner(2), theme.corner(2)
            )


class Bar(QWidget):
    """线性进度条。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        height: int = 8,
        colour: str = "primary",
    ) -> None:
        super().__init__(parent)
        self._value = 0.0
        self._colour = colour
        self._shown = motion.Tween(self, self.update, 320, 0.0)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        theme.on_theme_changed(self, self.update)

    def set_value(self, value: float, colour: str | None = None) -> None:
        val = max(0.0, min(1.0, float(value)))
        if val != self._value or (colour and colour != self._colour):
            self._value = val
            if colour:
                self._colour = colour
            self._shown.go(val)
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.height() / 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("well2"))
        painter.drawRoundedRect(QRectF(0, 0, self.width(), self.height()), r, r)
        shown = float(self._shown.value)
        if shown > 0:
            full = (
                self._colour == "primary" and self._value >= 1.0 and shown >= 0.999
            )
            painter.setBrush(theme.color("ok" if full else self._colour))
            width = max(self.height(), self.width() * shown)
            painter.drawRoundedRect(QRectF(0, 0, width, self.height()), r, r)


class WeekDots(QWidget):
    """最近 7 天打卡方块点阵（从早到晚：绿=完成，红=失败，灰=未运行）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._days: list[bool | None] = [None] * 7
        self.setFixedSize(7 * 12 + 6 * 4, 12)
        theme.on_theme_changed(self, self.update)

    def set_days(self, days: list[bool | None]) -> None:
        if days != self._days:
            self._days = list(days)
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        for index, day in enumerate(self._days[-7:]):
            if day is True:
                painter.setBrush(theme.color("ok"))
            elif day is False:
                painter.setBrush(theme.color("bad"))
            else:
                painter.setBrush(theme.color("track"))
            painter.drawRoundedRect(
                QRectF(index * 16, 0, 12, 12), theme.corner(3), theme.corner(3)
            )


# ---------------------------------------------------------------- pictures


_FITTED: OrderedDict[tuple[Any, ...], QPixmap] = OrderedDict()
_FITTED_MAX = 600


def fitted(pixmap: QPixmap, width: float, height: float, ratio: float) -> QPixmap:
    """按目标逻辑宽高与设备像素比缩放 ``pixmap`` 并缓存。"""
    sz = pixmap.size().scaled(
        QSize(max(1, round(width)), max(1, round(height))),
        Qt.AspectRatioMode.KeepAspectRatio,
    )
    key = (pixmap.cacheKey(), sz.width(), sz.height(), ratio)
    hit = _FITTED.get(key)
    if hit is not None:
        _FITTED.move_to_end(key)
        return hit
    scaled = pixmap.scaled(
        max(1, round(sz.width() * ratio)),
        max(1, round(sz.height() * ratio)),
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    scaled.setDevicePixelRatio(ratio)
    _FITTED[key] = scaled
    if len(_FITTED) > _FITTED_MAX:
        _FITTED.popitem(last=False)
    return scaled


def draw_fitted(
    painter: QPainter, rect: QRectF, pixmap: QPixmap, ratio: float = 1.0
) -> None:
    """在 ``rect`` 内居中保持纵横比绘制 HiDPI 位图（带缓存缩放）。"""
    if pixmap.isNull() or rect.width() <= 0 or rect.height() <= 0:
        return
    scaled = fitted(pixmap, rect.width(), rect.height(), max(1.0, float(ratio)))
    w = scaled.width() / max(1.0, float(ratio))
    h = scaled.height() / max(1.0, float(ratio))
    at = QPointF(rect.x() + (rect.width() - w) / 2, rect.y() + (rect.height() - h) / 2)
    smooth = painter.testRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    if smooth and painter.transform().type() in (
        QTransform.TransformationType.TxNone,
        QTransform.TransformationType.TxTranslate,
    ):
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
        painter.drawPixmap(at, scaled)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        return
    painter.drawPixmap(at, scaled)


def _grey(image: QImage) -> QImage:
    grey = image.convertToFormat(QImage.Format.Format_ARGB32)
    for y in range(grey.height()):
        for x in range(grey.width()):
            pixel = grey.pixelColor(x, y)
            value = round(pixel.red() * 0.3 + pixel.green() * 0.59 + pixel.blue() * 0.11)
            grey.setPixelColor(x, y, QColor(value, value, value, pixel.alpha()))
    return grey


class Picture(QWidget):
    """保持纵横比的图像显示控件（支持圆角裁剪、置灰与点击信号）。"""

    clicked = Signal()

    def __init__(
        self,
        path: str | None = None,
        parent: QWidget | None = None,
        dim: bool = False,
        fixed: QSize | None = None,
        radius: float = 0,
        background: str | None = None,
    ) -> None:
        super().__init__(parent)
        self._pixmap = QPixmap()
        self._grey = QPixmap()
        self._scaled: tuple[tuple[Any, ...], QPixmap] | None = None
        self._dim = dim
        self._radius = radius
        self._background = background
        if fixed is not None:
            self.setFixedSize(fixed)
        if path:
            self.set_path(path)

    def set_path(self, path: str | None) -> None:
        self._pixmap = QPixmap(path) if path else QPixmap()
        self._grey = QPixmap()
        self._scaled = None
        self.update()

    def set_pixmap(self, pixmap: QPixmap) -> None:
        self._pixmap = pixmap
        self._grey = QPixmap()
        self._scaled = None
        self.update()

    def set_dim(self, dim: bool) -> None:
        if dim != self._dim:
            self._dim = dim
            self.update()

    def has_picture(self) -> bool:
        return not self._pixmap.isNull()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if self._radius:
            path = QPainterPath()
            path.addRoundedRect(QRectF(self.rect()), self._radius, self._radius)
            painter.setClipPath(path)
        if self._background:
            painter.fillRect(self.rect(), theme.color(self._background))
        if self._pixmap.isNull():
            return
        source = self._pixmap
        if self._dim:
            if self._grey.isNull():
                self._grey = QPixmap.fromImage(_grey(self._pixmap.toImage()))
            source = self._grey
            painter.setOpacity(0.5)
        sz = source.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        if sz.isEmpty():
            return
        ratio = self.devicePixelRatioF()
        key = (sz.width(), sz.height(), ratio, self._dim)
        if self._scaled is None or self._scaled[0] != key:
            scaled = source.scaled(
                round(sz.width() * ratio),
                round(sz.height() * ratio),
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(ratio)
            self._scaled = (key, scaled)
        x = (self.width() - sz.width()) / 2
        y = (self.height() - sz.height()) / 2
        painter.drawPixmap(round(x), round(y), self._scaled[1])


# ---------------------------------------------------------------- layouts


class FlowLayout(QLayout):
    """自动折行流式布局（纯 QLayout，hasHeightForWidth 支持窄窗自适应折行）。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        alignment: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft,
    ) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._alignment = alignment

    def __del__(self) -> None:
        while self._items:
            self._items.pop()

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        sz = QSize()
        for item in self._items:
            sz = sz.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return sz + QSize(
            margins.left() + margins.right(), margins.top() + margins.bottom()
        )

    def _h_space(self) -> int:
        if self.spacing() >= 0:
            return self.spacing()
        parent = self.parentWidget()
        if parent is None:
            return 6
        return max(
            0,
            parent.style().layoutSpacing(
                QSizePolicy.ControlType.PushButton,
                QSizePolicy.ControlType.PushButton,
                Qt.Orientation.Horizontal,
            ),
        )

    def _v_space(self) -> int:
        if self.spacing() >= 0:
            return self.spacing()
        parent = self.parentWidget()
        if parent is None:
            return 6
        return max(
            0,
            parent.style().layoutSpacing(
                QSizePolicy.ControlType.PushButton,
                QSizePolicy.ControlType.PushButton,
                Qt.Orientation.Vertical,
            ),
        )

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        effective = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        x = effective.x()
        y = effective.y()
        line_height = 0
        h_space = self._h_space()
        v_space = self._v_space()
        line: list[tuple[QLayoutItem, int, int]] = []

        def flush_line(line_y: int, line_h: int) -> None:
            if test_only or not line:
                return
            if self._alignment & Qt.AlignmentFlag.AlignRight:
                line_width = sum(w + h_space for _, w, _ in line) - h_space
                line_x = effective.right() - line_width + 1
            else:
                line_x = effective.x()
            for item, width, height in line:
                item.setGeometry(QRect(line_x, line_y, width, height))
                line_x += width + h_space

        for item in self._items:
            w_ptr = item.widget()
            if w_ptr is not None and w_ptr.isHidden():
                continue
            hint = item.sizeHint()
            width = max(
                item.minimumSize().width(),
                min(hint.width(), max(item.minimumSize().width(), effective.width())),
            )
            height = hint.height()
            if item.hasHeightForWidth():
                height = max(item.minimumSize().height(), item.heightForWidth(width))
            next_x = x + width + h_space
            if line and next_x - h_space > effective.right() + 1 and line_height > 0:
                flush_line(y, line_height)
                y += line_height + v_space
                x = effective.x()
                next_x = x + width + h_space
                line = []
                line_height = 0
            line.append((item, width, height))
            x = next_x
            line_height = max(line_height, height)
        flush_line(y, line_height)
        return y + line_height - rect.y() + margins.bottom()


def flow_container(
    widgets: Iterable[QWidget] = (),
    alignment: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft,
    spacing: int = 8,
) -> tuple[QWidget, FlowLayout]:
    container = QWidget()
    flow = FlowLayout(container, alignment=alignment)
    flow.setSpacing(spacing)
    for widget in widgets:
        flow.addWidget(widget)
    policy = container.sizePolicy()
    policy.setHeightForWidth(True)
    container.setSizePolicy(policy)
    return container, flow


class TileGrid(QLayout):
    """等宽自适应多列网格（CSS ``repeat(auto-fill, minmax())`` 语义）。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        min_width: int = 120,
        spacing: int = 10,
        max_columns: int | None = None,
        row_height: int | None = None,
    ) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._min = min_width
        self._space = spacing
        self._max = max_columns
        self._row_height = row_height
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def move_widget(self, widget: QWidget, index: int) -> bool:
        for position, item in enumerate(self._items):
            if item.widget() is widget:
                self._items.pop(position)
                if index < 0:
                    index = len(self._items) + 1 + index
                self._items.insert(max(0, min(index, len(self._items))), item)
                self.invalidate()
                return True
        return False

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._layout(rect, False)

    def sizeHint(self) -> QSize:
        width = self._min * 3 + self._space * 2
        return QSize(width, self.heightForWidth(width))

    def minimumSize(self) -> QSize:
        margins = self.contentsMargins()
        return QSize(self._min + margins.left() + margins.right(), 0)

    def columns_for(self, width: int) -> int:
        columns = max(1, (width + self._space) // (self._min + self._space))
        if self._max:
            columns = min(columns, self._max)
        return columns

    def _visible(self) -> list[QLayoutItem]:
        return [
            item
            for item in self._items
            if not (item.widget() and item.widget().isHidden())
        ]

    def _layout(self, rect: QRect, test_only: bool) -> int:
        margins = self.contentsMargins()
        area = rect.adjusted(
            margins.left(), margins.top(), -margins.right(), -margins.bottom()
        )
        items = self._visible()
        if not items:
            return margins.top() + margins.bottom()
        columns = self.columns_for(area.width())
        width = (area.width() - self._space * (columns - 1)) / columns
        y = area.y()
        for start in range(0, len(items), columns):
            row = items[start : start + columns]
            heights: list[int] = []
            for item in row:
                if self._row_height:
                    heights.append(max(self._row_height, item.minimumSize().height()))
                elif item.hasHeightForWidth():
                    heights.append(item.heightForWidth(int(width)))
                else:
                    heights.append(item.sizeHint().height())
            height = max(heights)
            if not test_only:
                for index, item in enumerate(row):
                    x = area.x() + index * (width + self._space)
                    item.setGeometry(QRect(round(x), y, round(width), height))
            y += height + self._space
        return y - self._space - rect.y() + margins.bottom()


def grid_container(
    min_width: int,
    spacing: int = 10,
    max_columns: int | None = None,
    row_height: int | None = None,
) -> tuple[QWidget, TileGrid]:
    container = QWidget()
    grid = TileGrid(container, min_width, spacing, max_columns, row_height)
    policy = container.sizePolicy()
    policy.setHeightForWidth(True)
    container.setSizePolicy(policy)
    return container, grid


def clear_layout(layout: QLayout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
        elif item.layout() is not None:
            clear_layout(item.layout())


def fmt_duration(seconds: float | None) -> str:
    """将秒数格式化为 '41 秒' / '3 分 12 秒' / '1 小时 5 分'。"""
    if seconds is None:
        return "-"
    sec_total = max(0, int(round(seconds)))
    if sec_total < 60:
        return tf("{n} 秒", n=sec_total)
    minutes, sec = divmod(sec_total, 60)
    if minutes < 60:
        return (
            tf("{m} 分 {s} 秒", m=minutes, s=sec)
            if sec
            else tf("{m} 分", m=minutes)
        )
    hours, minutes = divmod(minutes, 60)
    return tf("{h} 小时 {m} 分", h=hours, m=minutes)


def fmt_clock(seconds: float | None) -> str:
    """将秒数格式化为 '0:41' / '3:12' / '1:05:00' 计时显示。"""
    if seconds is None:
        return ""
    sec_total = max(0, int(seconds))
    hours, rest = divmod(sec_total, 3600)
    minutes, sec = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{sec:02d}" if hours else f"{minutes}:{sec:02d}"


def fmt_minutes(seconds: float | None) -> str:
    """将秒数近似格式化为 'N 分钟'。"""
    if seconds is None:
        return ""
    minutes = max(1, math.ceil(seconds / 60))
    return tf("{n} 分钟", n=minutes)
