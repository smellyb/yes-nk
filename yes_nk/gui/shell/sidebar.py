"""左侧悬浮导航栏：品牌标识、分组导航、320ms OutBack 滑动高亮胶囊、主题切换与状态脚。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import (
    QEasingCurve,
    QElapsedTimer,
    QEvent,
    QMetaMethod,
    QObject,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QAbstractButton, QFrame, QSizePolicy, QWidget

from yes_nk import __version__
from yes_nk.config import RESOURCE_ROOT
from yes_nk.gui import theme
from yes_nk.gui.shell import clone_flow, data, icons, motion
from yes_nk.gui.shell.safe import guarded
from yes_nk.gui.shell.widgets import (
    Bar,
    Segmented,
    Separator,
    Spinner,
    StateIcon,
    Text,
    draw_fitted,
    hbox,
    mix,
    t,
    tf,
    vbox,
)

ICON_FILE = RESOURCE_ROOT / "assets" / "icon.png"
SIDE_WIDTH = int(theme.shape("side_width"))
THEME_LABELS = {"light": "淡紫", "dark": "深色"}

SLIDE_MS = 320
SLIDE_BOUNCE = 1.2
PILL_TAIL = 14
SLIDE_MAX_STEP_MS = 20
SLIDE_FRAME_MS = 8


def _between(a: QRectF, b: QRectF, amount: float) -> QRectF:
    return QRectF(
        a.x() + (b.x() - a.x()) * amount,
        a.y() + (b.y() - a.y()) * amount,
        a.width() + (b.width() - a.width()) * amount,
        a.height() + (b.height() - a.height()) * amount,
    )


class _Slide(QObject):
    """0 -> 1 在 320ms 内按 OutBack 曲线帧驱动，落位带轻微回弹。"""

    def __init__(self, owner: QWidget, on_change: Callable[[], None]) -> None:
        super().__init__(owner)
        self._owner = owner
        self._on_change = on_change
        self._progress = 1.0
        self.value = 1.0
        self._clock = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(SLIDE_FRAME_MS)
        self._timer.timeout.connect(self._tick)

    def running(self) -> bool:
        return self._timer.isActive()

    def start(self) -> None:
        if motion.reduced_motion() or not self._owner.isVisible():
            self.finish()
            return
        self._progress = 0.0
        self.value = 0.0
        self._clock.start()
        self._timer.start()
        self._on_change()

    def finish(self) -> None:
        self._timer.stop()
        self._progress = 1.0
        self.value = 1.0
        self._on_change()

    def stop(self) -> None:
        self._timer.stop()

    def _tick(self) -> None:
        step = min(self._clock.restart(), SLIDE_MAX_STEP_MS)
        self._progress = min(1.0, self._progress + step / SLIDE_MS)
        rest = self._progress - 1.0
        self.value = 1.0 + (SLIDE_BOUNCE + 1.0) * rest**3 + SLIDE_BOUNCE * rest**2
        if self._progress >= 1.0:
            self._timer.stop()
        self._on_change()


class NavItem(QAbstractButton):
    """侧栏导航项：圆底 Lucide 图标 + 文本 + 右侧语义徽标，颜色随滑动胶囊连续混合。"""

    def __init__(
        self,
        key: str,
        label: str,
        icon_name: str,
        parent: QWidget | None = None,
        strong: bool = False,
    ) -> None:
        super().__init__(parent)
        self.key = key
        self._label = t(label)
        self._strong = strong
        self._icon = icon_name
        self._selected = False
        self._on = 0.0
        self._hover = 0.0
        self._hover_anim = QVariantAnimation(self)
        self._hover_anim.setDuration(140)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._hover_anim.valueChanged.connect(self._set_hover)
        self._badge = ""
        self._badge_kind = ""
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedHeight(36)
        self._spin = Spinner(12, self, colour="badge_run_ink")
        self._spin.hide()

    def is_selected(self) -> bool:
        return self._selected

    def set_selected(self, selected: bool) -> None:
        if selected != self._selected:
            self._selected = selected
            self.update()

    def set_on(self, amount: float) -> None:
        amount = min(1.0, max(0.0, amount))
        if abs(amount - self._on) > 0.004:
            self._on = amount
            self.update()

    def badge_text(self) -> str:
        return self._badge

    def set_badge(self, text: str, kind: str = "") -> None:
        cleaned = t(str(text or ""))
        if (cleaned, kind) != (self._badge, self._badge_kind):
            self._badge, self._badge_kind = cleaned, kind
            self._place_spinner()
            self.update()

    def _label_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(theme.size("text_md"))
        font.setWeight(theme.body_weight())
        return font

    def pill_width(self) -> float:
        """高亮胶囊贴合图标与文字宽度，而非拉满整行。"""
        words = QFontMetrics(self._label_font()).horizontalAdvance(self._label)
        return min(float(self.width()), 40 + words + PILL_TAIL)

    def sizeHint(self) -> QSize:
        inset = int(theme.shape("side_inset"))
        return QSize(max(120, SIDE_WIDTH - 24 - 2 * inset), 36)

    def enterEvent(self, event) -> None:
        self._fade_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._fade_hover(0.0)
        super().leaveEvent(event)

    def _fade_hover(self, target: float) -> None:
        self._hover_anim.stop()
        if motion.reduced_motion() or not self.isVisible():
            self._hover = target
            self.update()
            return
        self._hover_anim.setStartValue(self._hover)
        self._hover_anim.setEndValue(target)
        self._hover_anim.start()

    def _set_hover(self, value: Any) -> None:
        self._hover = float(value)
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_spinner()

    def _badge_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(theme.size("text_xs"))
        return theme.strong(font, digits=self._badge.replace("/", "").isdigit())

    def _badge_rect(self) -> QRectF:
        metrics = QFontMetrics(self._badge_font())
        text_w = metrics.horizontalAdvance(self._badge) if self._badge else 0
        spin_w = 14 if self._badge_kind == "run" else 0
        width = max(22, text_w + spin_w + 12)
        return QRectF(self.width() - 6 - width, (self.height() - 18) / 2, width, 18)

    def _place_spinner(self) -> None:
        running = self._badge_kind == "run"
        self._spin.setVisible(running)
        if running:
            rect = self._badge_rect()
            self._spin.move(round(rect.x() + 5), round(rect.y() + 3))
            self._spin.raise_()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        box = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        round_icons = bool(theme.shape("round_icons"))
        corner = box.height() / 2 if round_icons else float(theme.radius())
        on = self._on
        hover = self._hover * (1.0 - on)
        if hover > 0:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.color("ink", 0.05 * hover))
            shade = QRectF(box.x(), box.y(), max(box.height(), self.pill_width() - 1.0), box.height())
            painter.drawRoundedRect(shade, corner, corner)
        fg = mix(theme.color("ink"), theme.color("nav_on_ink"), on)
        icon_col = mix(theme.color("nav_icon"), theme.color("nav_on_icon"), on)
        grow = hover
        if round_icons:
            side = 28 + 1.5 * grow
            circle = QRectF(18 - side / 2, (self.height() - side) / 2, side, side)
            ring = theme.color("ring")
            ring.setAlphaF(ring.alphaF() * (1.0 - on))
            painter.setPen(QPen(ring, 1.2) if on < 1 else Qt.PenStyle.NoPen)
            painter.setBrush(mix(theme.color("card"), theme.color("nav_on_circle"), on))
            painter.drawEllipse(circle.adjusted(0.6, 0.6, -0.6, -0.6))
            pad = 6.5 - 0.5 * grow
            icons.paint(painter, circle.adjusted(pad, pad, -pad, -pad), self._icon, icon_col, 1.9)
        else:
            side = 18 + 2.5 * grow
            icons.paint(
                painter,
                QRectF(21 - side / 2, (self.height() - side) / 2, side, side),
                self._icon,
                icon_col,
                1.9,
            )

        has_badge = bool(self._badge or self._badge_kind == "run")
        right_reserve = (self._badge_rect().width() + 10) if has_badge else 8
        text_width = max(10.0, self.width() - 40 - right_reserve)
        font = self._label_font()
        shown = QFontMetrics(font).elidedText(self._label, Qt.TextElideMode.ElideRight, int(text_width))
        painter.setFont(font)
        painter.setPen(fg)
        painter.drawText(
            QRectF(40, 0, text_width, self.height()),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            shown,
        )

        if not has_badge:
            return
        rect = self._badge_rect()
        if self._badge_kind == "run":
            bg, ink = theme.color("badge_run"), theme.color("badge_run_ink")
        elif self._badge_kind == "ok":
            bg, ink = theme.color("badge_ok"), theme.color("ok")
        elif self._badge_kind == "must":
            bg, ink = theme.color("badge_must"), theme.color("badge_must_ink")
        elif self._on >= 0.5:
            bg, ink = theme.color("badge_on"), theme.color("badge_on_ink")
        else:
            bg, ink = theme.color("badge"), theme.color("badge_ink")
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(rect, theme.corner(4, 9), theme.corner(4, 9))
        if self._badge_kind == "ok" and self._badge == "✓":
            icons.paint(
                painter,
                QRectF(rect.center().x() - 6, rect.y() + 3, 12, 12),
                "check",
                ink,
                2.6,
            )
            return
        painter.setPen(ink)
        painter.setFont(self._badge_font())
        offset = 14 if self._badge_kind == "run" else 0
        painter.drawText(rect.adjusted(offset, 0, 0, 0), Qt.AlignmentFlag.AlignCenter, self._badge)


class _StatusFooter(QFrame):
    """侧栏底部状态卡片：空闲时显示游戏连接与分辨率，运行时显示 Spinner + 细进度条 + n/m。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("box", True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = vbox(self, (12, 10, 12, 10), 3)
        top = hbox(None, (0, 0, 0, 0), 7)
        self.dot = StateIcon("off", 12)
        self.spin = Spinner(13)
        self.spin.hide()
        self.headline = Text("未连接游戏", "h3", elide=True)
        top.addWidget(self.dot)
        top.addWidget(self.spin)
        top.addWidget(self.headline, 1)
        layout.addLayout(top)
        self.bar = Bar(height=4)
        self.bar.hide()
        layout.addWidget(self.bar)
        self.line1 = Text("开始时会自动连接", "muted", elide=True)
        self.line2 = Text("未连接", "muted", elide=True)
        layout.addWidget(self.line1)
        layout.addWidget(self.line2)
        self.on_click: Callable[[], None] | None = None
        self._manual = False
        theme.on_theme_changed(self, self.update)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and callable(self.on_click):
            self.on_click()
        super().mouseReleaseEvent(event)

    def set_status(
        self,
        connected: bool,
        title: str = "",
        detail: str = "",
        *,
        running: bool = False,
        done: int = 0,
        total: int = 0,
        current_step: str = "",
    ) -> None:
        self._manual = True
        if running:
            self.dot.hide()
            self.spin.show()
            self.bar.show()
            self.headline.set_text(title or "正在运行")
            ratio = (done / max(1, total)) if total > 0 else 0.0
            self.bar.set_value(ratio, "run_bar")
            self.line1.set_text(current_step or detail or "执行中")
            counter = f"{done}/{total}" if total > 0 else detail
            self.line2.set_text(counter)
            self.line2.setVisible(bool(counter))
            return

        self.spin.hide()
        self.dot.show()
        self.bar.hide()
        if connected:
            self.dot.set_state("done")
            self.headline.set_text("已连接游戏")
            self.line1.set_text(title or "nikke.exe")
            self.line2.set_text(detail)
            self.line2.setVisible(bool(detail))
        else:
            self.dot.set_state("off")
            self.headline.set_text(title or "未连接游戏")
            self.line1.set_text(detail or "未连接")
            self.line2.hide()

    def refresh(self) -> None:
        report, current = clone_flow.active_run()
        if report is not None and report.get("rows"):
            rows = report["rows"]
            finished = sum(1 for row in rows if row.get("state") in ("done", "skip", "fail"))
            paused = bool(getattr(current, "paused", False))
            name = next(
                (row.get("name") for row in rows if row.get("key") == report.get("current")),
                "",
            )
            self.set_status(
                True,
                "已暂停" if paused else "正在跑",
                "",
                running=True,
                done=finished,
                total=len(rows),
                current_step=str(name or report.get("label") or ""),
            )
            self._manual = False
            return
        if current is not None:
            paused = bool(getattr(current, "paused", False))
            self.set_status(
                True,
                "已暂停" if paused else "正在跑",
                "",
                running=True,
                done=0,
                total=0,
                current_step=str(getattr(current, "name", "") or "运行中"),
            )
            self._manual = False
            return
        if self._manual:
            return
        status = data.game_connection_status()
        if status.get("connected"):
            self.set_status(
                True,
                str(status.get("line1") or "nikke.exe"),
                str(status.get("resolution") or "1920×1080"),
            )
        else:
            self.set_status(False, "未连接游戏", "未连接")
        self._manual = False


class Sidebar(QWidget):
    """悬浮圆角侧边栏：品牌头 + TOP/BOTTOM 分组 + 320ms 滑动胶囊 + 主题切换 + 状态脚。"""

    navigate = Signal(str)
    theme_requested = Signal(str, object)

    TOP: tuple[tuple[str, str, str], ...] = (
        ("home", "首页", "house"),
        ("tasks", "任务设定", "list-checks"),
        ("report", "今日报表", "file-text"),
    )
    BOTTOM: tuple[tuple[str, str, str], ...] = (
        ("guide", "使用说明", "book-open"),
        ("problem", "问题回报", "bug"),
        ("clone", "桌面分身", "monitor"),
        ("debug", "调试工具", "stethoscope"),
        ("settings", "设置", "settings"),
        ("about", "关于", "info"),
    )

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("shellSide")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setFixedWidth(SIDE_WIDTH)
        layout = vbox(self, (12, 14, 12, 12), 2)
        self._layout = layout

        brand = QWidget(self)
        brand_row = hbox(brand, (4, 0, 0, 0), 8)
        logo = QWidget(brand)
        logo.setFixedSize(30, 30)
        self._logo_pixmap = QPixmap(str(ICON_FILE)) if ICON_FILE.exists() else QPixmap()
        logo.paintEvent = lambda _e, w=logo: self._paint_logo(w)  # type: ignore[method-assign]
        brand_row.addWidget(logo)
        names = vbox(None, (0, 0, 0, 0), 1)
        names.addWidget(Text("YES-NK", "h3"))
        sub_row = hbox(None, (0, 0, 0, 0), 6)
        self.version_tag = Text(f"v{__version__}", "tag")
        self.version_tag.setSizePolicy(
            QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed
        )
        sub_row.addWidget(self.version_tag, 0, Qt.AlignmentFlag.AlignVCenter)
        sub_row.addWidget(Text("NIKKE 日常", "muted", elide=True), 1)
        names.addLayout(sub_row)
        brand_row.addLayout(names, 1)
        brand.setFixedHeight(44)
        layout.addWidget(brand)
        layout.addSpacing(8)

        self.items: dict[str, NavItem] = {}
        self._manual_badges: set[str] = set()
        self._selected: str | None = None
        self._slide_from: QRectF | None = None
        self._drawn_pill: QRectF | None = None
        self._slide = _Slide(self, self._slide_step)

        for key, label, icon_name in self.TOP:
            layout.addWidget(self._item(key, label, icon_name))
        layout.addSpacing(6)
        layout.addWidget(Separator(self))
        layout.addSpacing(6)
        for key, label, icon_name in self.BOTTOM:
            layout.addWidget(self._item(key, label, icon_name))
        layout.addStretch(1)
        layout.addSpacing(6)

        self.theme_switch = Segmented(
            THEME_LABELS,
            self._theme_now(),
            self,
            labels=THEME_LABELS,
        )
        self.theme_switch.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.theme_switch.changed.connect(self._switch_theme)
        layout.addWidget(self.theme_switch)
        layout.addSpacing(8)

        self.footer = _StatusFooter(self)
        layout.addWidget(self.footer)

        # 使用说明默认标记为玫瑰色「必看」，阅读后自动清除
        try:
            from yes_nk.gui.shell import guide_page

            if not guide_page.seen():
                self.items["guide"].set_badge("必看", "must")
        except Exception:
            self.items["guide"].set_badge("必看", "must")

        self._timer = QTimer(self)
        self._timer.setInterval(1500)
        self.refresh = guarded("sidebar refresh", self._refresh_now, self._timer.stop)
        self._timer.timeout.connect(self.refresh)
        self.apply_style()
        theme.on_theme_changed(self, self.apply_style)

    @staticmethod
    def _theme_now() -> str:
        return "dark" if theme.is_dark() else "light"

    def set_theme_mode(self, mode: str) -> None:
        normalized = "dark" if mode == "dark" else "light"
        self.theme_switch.blockSignals(True)
        self.theme_switch.set_value(normalized)
        self.theme_switch.blockSignals(False)

    def _switch_theme(self, mode: str) -> None:
        btn = self.theme_switch.button(mode)
        origin = (
            btn.mapToGlobal(btn.rect().center())
            if btn is not None
            else self.theme_switch.mapToGlobal(self.theme_switch.rect().center())
        )
        connected = False
        try:
            connected = self.isSignalConnected(QMetaMethod.fromSignal(self.theme_requested))
        except Exception:
            connected = False
        self.theme_requested.emit(mode, origin)
        if not connected:
            motion.switch_theme(mode, btn)
            self.set_theme_mode(self._theme_now())

    def _item(self, key: str, label: str, icon_name: str) -> NavItem:
        item = NavItem(key, label, icon_name, self, strong=(key == "guide"))
        item.clicked.connect(lambda *_a, k=key: self.navigate.emit(k))
        item.installEventFilter(self)
        self.items[key] = item
        return item

    def _paint_logo(self, widget: QWidget) -> None:
        painter = QPainter(widget)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        if not self._logo_pixmap.isNull():
            draw_fitted(
                painter, QRectF(widget.rect()), self._logo_pixmap, widget.devicePixelRatioF()
            )
            return
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("primary"))
        painter.drawRoundedRect(QRectF(widget.rect()), 9, 9)
        icons.paint(
            painter,
            QRectF(widget.rect()).adjusted(6, 6, -6, -6),
            "sparkles",
            theme.color("on_primary"),
            2.0,
        )

    def apply_style(self) -> None:
        self.setStyleSheet(theme.style_sheet())
        self.set_theme_mode(self._theme_now())
        inset = int(theme.shape("side_inset"))
        self.setFixedWidth(SIDE_WIDTH)
        self._layout.setContentsMargins(12 + inset, 14 + inset, 12 + inset, 12 + inset)
        for item in self.items.values():
            item.update()
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        inset = int(theme.shape("side_inset"))
        if inset:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.color("side"))
            panel = QRectF(self.rect()).adjusted(inset, inset, -inset / 2, -inset)
            painter.drawRoundedRect(panel, 22, 22)
        self._paint_pill(painter)

    def select(self, key: str | None) -> None:
        current = self._pill_rect()
        self._selected = key if key in self.items else None
        for item_key, item in self.items.items():
            item.set_selected(item_key == key)
        if current is None or self._selected is None:
            self._slide_from = None
            self._slide.finish()
            return
        self._slide_from = current
        self._slide.start()

    def set_badge(self, key: str, text: str, kind: str = "") -> None:
        item = self.items.get(key)
        if item is None:
            return
        self._manual_badges.add(key)
        item.set_badge(text, kind)

    def update_status(
        self,
        connected: bool,
        title: str = "",
        detail: str = "",
        running: bool = False,
        done: int = 0,
        total: int = 0,
        current_step: str = "",
    ) -> None:
        self.footer.set_status(
            connected,
            title,
            detail,
            running=running,
            done=done,
            total=total,
            current_step=current_step,
        )

    def _target_rect(self) -> QRectF | None:
        item = self.items.get(self._selected) if self._selected else None
        if item is None or item.isHidden():
            return None
        row = QRectF(item.geometry())
        return QRectF(row.x(), row.y(), item.pill_width(), row.height()).adjusted(
            0.5, 0.5, -0.5, -0.5
        )

    def _pill_rect(self) -> QRectF | None:
        target = self._target_rect()
        if target is None:
            return None
        start, amount = self._slide_from, float(self._slide.value)
        if start is None or amount >= 1.0:
            return target
        return _between(start, target, amount)

    def _slide_step(self) -> None:
        rect = self._pill_rect()
        dirty = rect if rect is not None else QRectF()
        if self._drawn_pill is not None:
            dirty = dirty.united(self._drawn_pill)
        self._drawn_pill = rect
        for item in self.items.values():
            if rect is None:
                item.set_on(0.0)
                continue
            box = QRectF(item.geometry()).adjusted(0.5, 0.5, -0.5, -0.5)
            overlap = min(box.bottom(), rect.bottom()) - max(box.top(), rect.top())
            item.set_on(overlap / box.height() if box.height() > 0 else 0.0)
        if not dirty.isEmpty():
            self.update(dirty.adjusted(-2, -2, 2, 2).toAlignedRect())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in (
            QEvent.Type.Move,
            QEvent.Type.Resize,
            QEvent.Type.Show,
            QEvent.Type.Hide,
        ):
            self._slide_step()
        return False

    def _paint_pill(self, painter: QPainter) -> None:
        rect = self._pill_rect()
        if rect is None:
            return
        corner = rect.height() / 2 if theme.shape("round_icons") else float(theme.radius())
        painter.setPen(QPen(theme.color("nav_on_line"), 1))
        painter.setBrush(theme.color("nav_on"))
        painter.drawRoundedRect(rect, corner, corner)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def _refresh_now(self) -> None:
        win = self.window()
        if win is not None and win.isMinimized():
            return
        self._refresh_badges()
        self.footer.refresh()

    def _refresh_badges(self) -> None:
        report, _current = clone_flow.active_run()
        if "tasks" not in self._manual_badges:
            if report is not None and report.get("rows"):
                rows = report["rows"]
                finished = sum(
                    1 for row in rows if row.get("state") in ("done", "skip", "fail")
                )
                self.items["tasks"].set_badge(f"{finished}/{len(rows)}", "run")
            else:
                daily = data.daily_task()
                cfg = getattr(daily, "config", None) or {}
                if cfg:
                    toggles = {k: bool(v) for k, v in cfg.items() if isinstance(v, bool)}
                    if toggles:
                        enabled = sum(1 for v in toggles.values() if v)
                        self.items["tasks"].set_badge(f"{enabled}/{len(toggles)}")

        if "report" not in self._manual_badges and report is not None and report.get("rows"):
            rows = report["rows"]
            done_n = sum(1 for row in rows if row.get("state") == "done")
            fail_n = sum(1 for row in rows if row.get("state") == "fail")
            if fail_n > 0:
                self.items["report"].set_badge(f"{done_n}/{fail_n}!", "must")
            elif done_n > 0:
                self.items["report"].set_badge(f"{done_n}/{len(rows)}", "ok")

        if "guide" not in self._manual_badges:
            try:
                from yes_nk.gui.shell import guide_page

                if guide_page.seen():
                    self.items["guide"].set_badge("")
                else:
                    self.items["guide"].set_badge("必看", "must")
            except Exception:
                pass
