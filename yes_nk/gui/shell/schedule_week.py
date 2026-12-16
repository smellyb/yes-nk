"""定时启动周历与编辑弹窗：7 天 × 24 小时周历、时段编辑、每周计划管理浮窗。

- :class:`WeekView`：自绘 7 天 × 时段网格，支持点击空位新增、点击色块修改、当前时间线，
  并以主题令牌按账号着色（无任何硬编码色值）；
- :class:`SlotEditorDialog`：时间（15 分钟步进或 04:05 每日重置后锚点）、星期胶囊（一二三四五六日）、
  账号选择、可选本时段自定义任务列表与启用开关；
- :class:`ScheduleDialog`：管理总开关、唤醒电脑、桌面分身运行、关闭游戏/关机以及最多 5 个时段。
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QGridLayout,
    QScrollArea,
    QSizePolicy,
    QWidget,
)

from yes_nk.gui import theme
from yes_nk.gui.shell import motion
from yes_nk.gui.shell.floating import Floating, Panel
from yes_nk.gui.shell.run_confirm import HeroIcon
from yes_nk.gui.shell.schedule_ui import (
    KIND_RESET,
    KIND_TIME,
    MAX_SLOTS,
    MINUTE_STEP,
    RESET_HOUR,
    RESET_MINUTE,
    WEEKDAYS,
    Settings,
    Slot,
    account_label,
    account_name,
    settings as load_settings,
    store,
)
from yes_nk.gui.shell.widgets import (
    Button,
    CheckBox,
    Inset,
    Segmented,
    Select,
    Separator,
    Text,
    Toggle,
    flow_container,
    hbox,
    mix,
    t,
    tf,
    vbox,
)
from yes_nk.utils import accounts

AXIS = 42
ROW = 22
BLOCK = ROW - 4
MIN_COL = 48
HOURS = range(24)
MINUTES = range(0, 60, MINUTE_STEP)
ACCOUNT_TOKENS = ("primary", "ok", "warn", "el_water", "el_fire")


def account_colour(account_id: str, known: Iterable[Any]) -> QColor:
    ids = [str(getattr(account, "id", "")) for account in known]
    try:
        index = ids.index(str(account_id))
    except ValueError:
        index = 0
    return theme.color(ACCOUNT_TOKENS[index % len(ACCOUNT_TOKENS)])


def _font(base: QFont, px: int, bold_digits: bool = False) -> QFont:
    font = QFont(base)
    font.setPixelSize(px)
    font.setWeight(theme.body_weight())
    if bold_digits and px >= theme.BOLD_MIN_PX:
        font.setBold(True)
    return font


def _known_accounts() -> list[Any]:
    try:
        return list(accounts.accounts())
    except Exception:
        return []


def _current_account_id() -> str:
    try:
        return accounts.current_id()
    except Exception:
        return ""


class DayChip(QAbstractButton):
    """星期多选胶囊（一 二 三 四 五 六 日）。"""

    SIZE_W = 34
    SIZE_H = 30

    def __init__(self, day: int, on: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.day = int(day)
        self.setText(WEEKDAYS[self.day % 7])
        self.setCheckable(True)
        self.setChecked(bool(on))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setFixedSize(self.SIZE_W, self.SIZE_H)
        self.setToolTip(f"周{WEEKDAYS[self.day % 7]}")
        self._hover = motion.HoverFade(self, self.update)
        theme.on_theme_changed(self, self.update)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        radius = rect.height() / 2
        on = self.isChecked()
        hover = float(self._hover.value)
        if on:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.color("primary"))
        else:
            painter.setPen(QPen(theme.color("primary" if hover > 0.4 else "line2"), 1))
            painter.setBrush(theme.color("card") if hover < 0.4 else theme.color("accent_soft"))
        painter.drawRoundedRect(rect, radius, radius)
        font = _font(self.font(), 12)
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(theme.color("on_primary" if on else "ink2"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self.text())


class WeekCanvas(QWidget):
    """周历绘制画布：24 小时时间轴 + 7 日列 + 可点击色块。"""

    slot_clicked = Signal(object)
    empty_clicked = Signal(int, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.slots: list[Slot] = []
        self.known: list[Any] = []
        self._bad_ids: set[int] = set()
        self._rects: list[tuple[Slot, int, QRectF]] = []
        self._hover_cell: tuple[int, int] | None = None
        self._hover_slot: Slot | None = None
        self.room = True
        self.setFixedHeight(24 * ROW)
        self.setMinimumWidth(AXIS + 7 * MIN_COL)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.on_theme_changed(self, self.update)

    # ------------------------------------------------------------ data

    def column_width(self) -> float:
        return max(1.0, (self.width() - AXIS) / 7.0)

    def set_slots(self, slots: list[Slot], known: list[Any], bad: list[Slot] | None = None) -> None:
        self.slots = list(slots)
        self.known = list(known)
        self._bad_ids = {id(slot) for slot in (bad or [])}
        self._layout_blocks()
        self.update()

    def _layout_blocks(self) -> None:
        width = self.column_width()
        rects: list[tuple[Slot, int, QRectF]] = []
        for slot in self.slots:
            hour, minute = slot.effective_time()
            for day in sorted({int(d) for d in slot.days if 0 <= int(d) <= 6}):
                x = AXIS + width * day + 2
                y = (hour + minute / 60.0) * ROW + 1
                rects.append((slot, day, QRectF(x, y, max(8.0, width - 4), BLOCK)))
        self._rects = rects

    def slot_rects(self) -> list[tuple[Slot, int, QRectF]]:
        return list(self._rects)

    def block_count(self) -> int:
        return len(self._rects)

    def first_hour(self, shown: int) -> int:
        hours = [slot.effective_time()[0] for slot in self.slots]
        if not hours:
            return 7
        shown = max(1, shown)
        starts = range(0, max(1, 25 - shown))
        return max(starts, key=lambda top: (sum(top < h < top + shown - 1 for h in hours), -top))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._layout_blocks()

    # ------------------------------------------------------------ interaction

    def _cell(self, pos: QPointF) -> tuple[int, int] | None:
        if pos.x() < AXIS:
            return None
        width = self.column_width()
        day = int((pos.x() - AXIS) // width)
        hour = int(pos.y() // ROW)
        if 0 <= day < 7 and 0 <= hour < 24:
            return day, hour
        return None

    def _slot_at(self, pos: QPointF) -> Slot | None:
        for slot, _day, rect in reversed(self._rects):
            if rect.contains(pos):
                return slot
        return None

    def _slot_tooltip(self, slot: Slot) -> str:
        name = account_label(slot.account) if slot.account else "当前账号"
        days = "".join(WEEKDAYS[d] for d in sorted(set(slot.days))) or "无"
        count = len(slot.tasks) if slot.tasks is not None else "沿用勾选"
        state = "启用" if slot.on else "停用"
        return f"{slot.time_text()} · 周{days} · {name} · {count} 项任务 · {state}"

    def mouseMoveEvent(self, event) -> None:
        pos = event.position()
        slot = self._slot_at(pos)
        cell = None if slot is not None or not self.room else self._cell(pos)
        changed = slot is not self._hover_slot or cell != self._hover_cell
        if changed:
            self._hover_slot = slot
            self._hover_cell = cell
            if slot is not None:
                self.setToolTip(self._slot_tooltip(slot))
            elif cell is not None:
                self.setToolTip(tf("点击新增 {hour:02d}:00 时段", hour=cell[1]))
            else:
                self.setToolTip("")
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        if self._hover_cell is not None or self._hover_slot is not None:
            self._hover_cell = None
            self._hover_slot = None
            self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position()
            slot = self._slot_at(pos)
            if slot is not None:
                self.slot_clicked.emit(slot)
            elif self.room:
                cell = self._cell(pos)
                if cell is not None:
                    self.empty_clicked.emit(cell[0], cell[1])
        super().mouseReleaseEvent(event)

    # ------------------------------------------------------------ paint

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        width = self.column_width()
        height = float(self.height())
        today = datetime.now().weekday()

        painter.fillRect(
            QRectF(AXIS + width * today, 0, width, height),
            theme.color("primary", 0.045),
        )
        line_colour = theme.color("line")
        painter.setPen(QPen(line_colour, 1.0))
        for day in range(8):
            x = AXIS + width * day
            painter.drawLine(QPointF(x, 0), QPointF(x, height))
        label_font = _font(self.font(), 10)
        for hour in range(24):
            y = hour * ROW
            painter.setPen(QPen(line_colour, 1.0))
            painter.drawLine(QPointF(AXIS, y), QPointF(self.width(), y))
            if hour:
                painter.setFont(label_font)
                painter.setPen(theme.color("ink3"))
                painter.drawText(
                    QRectF(0, y - 8, AXIS - 6, 16),
                    Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                    f"{hour:02d}:00",
                )

        # slot blocks
        known_ids = [str(getattr(account, "id", "")) for account in self.known]
        current_id = _current_account_id()
        block_font = _font(self.font(), 10)
        block_font.setBold(False)
        for slot, _day, rect in self._rects:
            colour = account_colour(slot.account or current_id, self.known)
            dark = theme.is_dark()
            fill = mix(theme.color("card"), colour, (0.26 if dark else 0.16))
            if not slot.on:
                fill.setAlphaF(0.45)
            path = QPainterPath()
            path.addRoundedRect(rect, 5, 5)
            painter.fillPath(path, fill)
            painter.save()
            painter.setClipPath(path)
            painter.fillRect(QRectF(rect.left(), rect.top(), 3, rect.height()), colour)
            painter.restore()
            if slot.tasks is not None and rect.width() > 46:
                # 自定义任务时段：右上角小圆点标记
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(colour)
                painter.drawEllipse(QPointF(rect.right() - 5, rect.top() + 4), 2.0, 2.0)
            if id(slot) in self._bad_ids:
                painter.setPen(QPen(theme.color("bad"), 1.6))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRoundedRect(rect.adjusted(1, 1, -1, -1), 4, 4)
            painter.setFont(block_font)
            painter.setPen(theme.color("ink" if slot.on else "ink3"))
            text_rect = rect.adjusted(7, 0, -3, 0)
            label = slot.time_text()
            if label == f"{RESET_HOUR:02d}:{RESET_MINUTE:02d}":
                label = "重置"
            metrics = QFontMetrics(block_font)
            if metrics.horizontalAdvance(label) <= text_rect.width():
                painter.drawText(
                    text_rect,
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    label,
                )

        if self._hover_cell is not None and self.room:
            day, hour = self._hover_cell
            box = QRectF(AXIS + width * day + 3, hour * ROW + 1, width - 6, BLOCK)
            painter.setBrush(theme.color("primary", 0.07))
            pen = QPen(theme.color("primary"), 1.3)
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawRoundedRect(box, 6, 6)
            painter.setFont(block_font)
            painter.setPen(theme.color("primary"))
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, f"+ {hour:02d}:00")

        now = datetime.now()
        y_now = (now.hour + now.minute / 60.0) * ROW
        if 0 <= y_now <= height:
            x0 = AXIS + width * today
            painter.setPen(QPen(theme.color("bad"), 1.5))
            painter.drawLine(QPointF(x0, y_now), QPointF(x0 + width, y_now))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.color("bad"))
            painter.drawEllipse(QPointF(x0, y_now), 3.0, 3.0)


class _DayHeader(QWidget):
    HEIGHT = 30

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(self.HEIGHT)
        theme.on_theme_changed(self, self.update)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        today = datetime.now().weekday()
        width = max(1.0, (self.width() - AXIS) / 7.0)
        font = _font(self.font(), 12)
        for day, name in enumerate(WEEKDAYS):
            is_today = day == today
            painter.setFont(font)
            painter.setPen(theme.color("primary" if is_today else "ink2"))
            rect = QRectF(AXIS + width * day, 0, width, self.HEIGHT)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, name)
            if is_today:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(theme.color("primary"))
                cx = AXIS + width * day + width / 2
                painter.drawEllipse(QPointF(cx, self.HEIGHT - 5), 2.0, 2.0)


class WeekView(QWidget):
    """7 天 × 24 小时周历卡片（表头固定，小时区可上下滚动）。"""

    RADIUS = 14
    slot_clicked = Signal(object)
    empty_clicked = Signal(int, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._box = vbox(self, (1, 1, 1, 1), 0)
        self.header = _DayHeader(self)
        self._box.addWidget(self.header)
        self.body = self.canvas = WeekCanvas(self)
        self.body.slot_clicked.connect(self.slot_clicked.emit)
        self.body.empty_clicked.connect(self.empty_clicked.emit)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(self.body)
        self._box.addWidget(self.scroll, 1)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(150)
        self.setMaximumHeight(246)
        self._apply_style()
        theme.on_theme_changed(self, self._on_theme)

    def _on_theme(self) -> None:
        self._apply_style()
        self.update()

    def _apply_style(self) -> None:
        tk = theme.tokens()
        self.scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollArea > QWidget > QWidget { background: transparent; }"
            "QScrollBar:vertical { background: transparent; width: 6px; margin: 0px; }"
            f"QScrollBar::handle:vertical {{ background: {tk['line2']}; border-radius: 3px;"
            " min-height: 24px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
        )

    def sizeHint(self) -> QSize:
        return QSize(AXIS + 7 * 72, _DayHeader.HEIGHT + 9 * ROW + 2)

    def minimumSizeHint(self) -> QSize:
        return QSize(AXIS + 7 * MIN_COL, _DayHeader.HEIGHT + 4 * ROW + 2)

    def set_slots(
        self,
        slots: list[Slot],
        known: list[Any] | None = None,
        bad: list[Slot] | None = None,
        room: bool = True,
    ) -> None:
        self.body.room = bool(room)
        self.body.set_slots(slots, list(known or []), bad)
        self.scroll.setWidget(self.body)

    def slot_rects(self) -> list[tuple[Slot, int, QRectF]]:
        return self.body.slot_rects()

    def slot_count(self) -> int:
        return self.body.block_count()

    def slot_blocks(self) -> int:
        return len(self.body.slots)

    def scroll_to_first(self) -> None:
        shown = max(1, self.scroll.viewport().height() // ROW)
        self.scroll.verticalScrollBar().setValue(self.body.first_hour(shown) * ROW)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self.RADIUS, self.RADIUS)
        painter.fillPath(path, theme.color("card"))
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(
            QRectF(rect.left(), rect.top(), rect.width(), _DayHeader.HEIGHT),
            theme.color("inset"),
        )
        painter.restore()
        painter.setPen(QPen(theme.color("line"), 1.0))
        y = rect.top() + _DayHeader.HEIGHT + 0.5
        painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(theme.color("line2"), 1.0))
        painter.drawRoundedRect(rect, self.RADIUS, self.RADIUS)


class SlotEditorDialog(Floating):
    """新增 / 修改单个定时时段。"""

    DESIRED_WIDTH = 540

    def __init__(
        self,
        slot: Slot | None = None,
        parent: QWidget | None = None,
        *,
        others: list[Slot] | None = None,
        known: list[Any] | None = None,
        new: bool = False,
    ) -> None:
        if isinstance(slot, QWidget) and parent is None:
            parent, slot = slot, None
        self.PANEL_WIDTH = self.DESIRED_WIDTH - 2 * Panel.SHADOW
        self.MARGIN = 48
        self.PAD = (24, 18)
        self.SPACING = 10
        super().__init__(parent)
        self._others = list(others or [])
        self._known = list(known) if known is not None else _known_accounts()
        self.deleted = False
        self.slot = (slot.clone() if slot is not None else Slot())
        self._new = bool(new or slot is None)
        self._hour_before_reset = self.slot.hour
        self._minute_before_reset = self.slot.minute

        column = self.column
        head = hbox(None, (0, 0, 0, 0), 10)
        head.addWidget(HeroIcon("clock", 40), 0, Qt.AlignmentFlag.AlignVCenter)
        titles = vbox(None, (0, 0, 0, 0), 1)
        titles.addWidget(Text("新增时段" if self._new else "修改时段", "h2"))
        titles.addWidget(Text("时间到自动启动今日未完成日常", "muted", elide=True))
        head.addLayout(titles, 1)
        self.enabled_toggle = Toggle(self.slot.on, self.panel, small=True)
        self.enabled_toggle.setToolTip(t("启用这个时段"))
        self.enabled_toggle.toggled.connect(lambda _on: self._sync())
        head.addWidget(self.enabled_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        if not self._new:
            self.delete_button = Button(
                "", "ghost", "trash-2", on_click=self._delete
            )
            self.delete_button.setFixedSize(32, 32)
            self.delete_button.setToolTip(t("删除这个时段"))
            head.addWidget(self.delete_button, 0, Qt.AlignmentFlag.AlignVCenter)
        else:
            self.delete_button = None
        column.addLayout(head)

        # ---- time row
        time_row = hbox(None, (0, 2, 0, 0), 8)
        time_row.addWidget(Text("时间", "muted"), 0, Qt.AlignmentFlag.AlignVCenter)
        kind_now = KIND_RESET if self.slot.kind == KIND_RESET else KIND_TIME
        self.kind_switch = Segmented(
            (KIND_TIME, KIND_RESET),
            kind_now,
            self.panel,
            labels={KIND_TIME: "指定时间", KIND_RESET: "每日重置后 04:05"},
            accent=True,
        )
        self.kind_switch.changed.connect(self._kind_changed)
        time_row.addWidget(self.kind_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        time_row.addStretch(1)
        hour, minute = self.slot.effective_time()
        self.hour_select = Select(self.panel)
        for h in HOURS:
            self.hour_select.addItem(f"{h:02d}", userData=h)
        self.hour_select.setCurrentText(f"{hour:02d}")
        self.hour_select.setFixedWidth(72)
        self.hour_select.currentIndexChanged.connect(lambda _i: self._time_changed())
        self.minute_select = Select(self.panel)
        for m in MINUTES:
            self.minute_select.addItem(f"{m:02d}", userData=m)
        nearest = min(MINUTES, key=lambda value: abs(value - minute))
        self.minute_select.setCurrentText(f"{nearest:02d}")
        self.minute_select.setFixedWidth(72)
        self.minute_select.currentIndexChanged.connect(lambda _i: self._time_changed())
        time_row.addWidget(self.hour_select, 0, Qt.AlignmentFlag.AlignVCenter)
        time_row.addWidget(Text(":", "h3"), 0, Qt.AlignmentFlag.AlignVCenter)
        time_row.addWidget(self.minute_select, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(time_row)

        self.time_note = Text("", "muted", wrap=True)
        column.addWidget(self.time_note)

        # ---- days row
        column.addWidget(Text("每周哪几天", "muted"))
        days_row = hbox(None, (0, 0, 0, 0), 6)
        self.day_chips: list[DayChip] = []
        for day in range(7):
            chip = DayChip(day, day in self.slot.days, self.panel)
            chip.toggled.connect(lambda _on: self._days_changed())
            days_row.addWidget(chip)
            self.day_chips.append(chip)
        days_row.addStretch(1)
        column.addLayout(days_row)

        # ---- account row
        account_row = hbox(None, (0, 2, 0, 0), 8)
        account_row.addWidget(Text("运行账号", "muted"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.account_select = Select(self.panel)
        known_ids = [str(account.id) for account in self._known]
        if self._known:
            for account in self._known:
                from yes_nk.gui.shell.accounts_ui import display_name as _display

                self.account_select.addItem(_display(account), userData=str(account.id))
        else:
            self.account_select.addItem("当前账号", userData="")
        desired_account = str(self.slot.account or "")
        if desired_account and desired_account not in known_ids:
            desired_account = known_ids[0] if known_ids else ""
        if not desired_account and known_ids:
            current_id = _current_account_id()
            desired_account = current_id if current_id in known_ids else known_ids[0]
            self.slot.account = desired_account
        if desired_account:
            for idx in range(self.account_select.count()):
                if self.account_select.itemData(idx) == desired_account:
                    self.account_select.setCurrentIndex(idx)
                    break
        self.account_select.currentIndexChanged.connect(lambda _i: self._sync())
        account_row.addWidget(self.account_select, 1)
        column.addLayout(account_row)

        # ---- task overrides
        override_head = hbox(None, (0, 2, 0, 0), 8)
        self.override_toggle = Toggle(self.slot.tasks is not None, self.panel, small=True)
        self.override_toggle.toggled.connect(self._override_changed)
        override_head.addWidget(self.override_toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        override_head.addWidget(Text("本时段自定义任务（可选）", "h3"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.override_count = Text("", "muted", elide=True)
        override_head.addWidget(self.override_count, 1, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(override_head)

        self.tasks_scroll = QScrollArea(self.panel)
        self.tasks_scroll.setWidgetResizable(True)
        self.tasks_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.tasks_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tasks_scroll.setFixedHeight(132)
        holder = QWidget()
        holder.setObjectName("slotTaskHolder")
        grid = QGridLayout(holder)
        grid.setContentsMargins(4, 4, 4, 4)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(4)
        self.task_checkboxes: dict[str, CheckBox] = {}
        tasks: dict[str, str] = {}
        defaults: dict[str, bool] = {}
        try:
            from yes_nk.gui.controller import DEFAULT_DAILY_TOGGLES, get_task_ui_meta

            defaults = dict(DEFAULT_DAILY_TOGGLES)
            for key in defaults:
                tasks[key] = str(get_task_ui_meta(key).get("short_name") or key)
        except Exception:
            tasks = {}
        chosen = set(self.slot.tasks) if self.slot.tasks is not None else {
            key for key, on in defaults.items() if on
        }
        ordered = list(tasks.items())
        rows = max(1, (len(ordered) + 1) // 2)
        for index, (key, label) in enumerate(ordered):
            box = CheckBox(label, key in chosen, holder)
            box.setToolTip(key)
            box.toggled.connect(lambda _on: self._sync_tasks_summary())
            grid.addWidget(box, index % rows, index // rows, Qt.AlignmentFlag.AlignVCenter)
            self.task_checkboxes[key] = box
        grid.setRowStretch(rows, 1)
        self.tasks_scroll.setWidget(holder)
        column.addWidget(self.tasks_scroll)
        self._apply_scroll_style()
        theme.on_theme_changed(self, self._apply_scroll_style)

        self.problem = Text("", "bad", wrap=True)
        self.problem.hide()
        column.addWidget(self.problem)

        buttons = hbox(None, (0, 4, 0, 0), 8)
        buttons.addStretch(1)
        self.cancel_button = Button("取消", "secondary", on_click=self.reject)
        buttons.addWidget(self.cancel_button)
        self.ok_button = Button("确定", "primary", on_click=self._confirm)
        buttons.addWidget(self.ok_button)
        column.addLayout(buttons)

        self._override_changed(self.override_toggle.isChecked())
        self._kind_changed(kind_now)
        self._sync()

    # ------------------------------------------------------------ styling

    def _apply_scroll_style(self) -> None:
        tk = theme.tokens()
        self.tasks_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QWidget#slotTaskHolder { background: transparent; }"
            "QScrollBar:vertical { background: transparent; width: 6px; margin: 0px; }"
            f"QScrollBar::handle:vertical {{ background: {tk['line2']}; border-radius: 3px;"
            " min-height: 20px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
        )

    # ------------------------------------------------------------ controls

    def _kind_changed(self, kind: str) -> None:
        reset = kind == KIND_RESET
        self.hour_select.setEnabled(not reset)
        self.minute_select.setEnabled(not reset)
        for chip in self.day_chips:
            chip.setEnabled(not reset)
        if reset:
            self._hour_before_reset = self.slot.hour
            self._minute_before_reset = self.slot.minute
            for chip in self.day_chips:
                chip.blockSignals(True)
                chip.setChecked(True)
                chip.blockSignals(False)
            self.time_note.set_text("每天 04:05 触发：NIKKE 每日 04:00 重置后留 5 分钟缓冲完成重置弹窗。")
        else:
            self.hour_select.setCurrentText(f"{self._hour_before_reset:02d}")
            nearest = min(MINUTES, key=lambda value: abs(value - self._minute_before_reset))
            self.minute_select.setCurrentText(f"{nearest:02d}")
            self.time_note.set_text("分钟按 15 分钟步进；可选 04:05 每日重置后锚点。")
        self._time_changed()

    def _time_changed(self) -> None:
        self._sync()

    def _days_changed(self) -> None:
        self._sync()

    def _override_changed(self, on: bool) -> None:
        self.tasks_scroll.setVisible(bool(on))
        if not on:
            self.slot.tasks = None
        else:
            self._sync_tasks_summary()
        self._place()

    def _selected_tasks(self) -> list[str]:
        return [key for key, box in self.task_checkboxes.items() if box.isChecked()]

    def _sync_tasks_summary(self) -> None:
        total = len(self.task_checkboxes)
        picked = len(self._selected_tasks())
        if self.override_toggle.isChecked():
            self.override_count.set_text(tf("已选 {n} / {m} 项", n=picked, m=total))
            self.slot.tasks = self._selected_tasks()
        else:
            self.override_count.set_text(t("沿用该账号的日常勾选"))
            self.slot.tasks = None
        self._validate()

    def _sync(self, *_args: Any) -> None:
        kind = str(self.kind_switch.value() or KIND_TIME)
        hour = self.hour_select.currentData()
        minute = self.minute_select.currentData()
        hour = 21 if hour is None else int(hour)
        minute = 0 if minute is None else int(minute)
        if kind == KIND_RESET:
            hour, minute = RESET_HOUR, RESET_MINUTE
        days = [chip.day for chip in self.day_chips if chip.isChecked()]
        account = self.account_select.currentData()
        account = "" if account is None else str(account)
        self.slot.kind = kind
        self.slot.hour = hour
        self.slot.minute = minute
        self.slot.days = days
        self.slot.on = self.enabled_toggle.isChecked()
        self.slot.account = account
        if self.override_toggle.isChecked():
            self.slot.tasks = self._selected_tasks()
        else:
            self.slot.tasks = None
        self._sync_tasks_summary()

    def _validate(self) -> None:
        why = ""
        if not self.slot.days:
            why = t("至少选择一天，否则这个时段永远不会运行")
        self.problem.set_text(why)
        self.problem.setVisible(bool(why))
        self.ok_button.setEnabled(not why)

    def _confirm(self) -> None:
        self._sync()
        if not self.slot.days:
            self._validate()
            return
        self.accept()

    def _delete(self) -> None:
        self.deleted = True
        self.accept()

    def result_slot(self) -> Slot:
        return self.slot.clone()

    def mouseReleaseEvent(self, event) -> None:
        if not self.panel.geometry().contains(event.position().toPoint()):
            self.reject()
        super().mouseReleaseEvent(event)


# 兼容别名（对齐 YES-BD2 命名）
SlotEditor = SlotEditorDialog


class ScheduleDialog(Floating):
    """定时启动计划管理浮窗。"""

    DESIRED_WIDTH = 808

    def __init__(self, parent: QWidget | None = None) -> None:
        self.PANEL_WIDTH = self.DESIRED_WIDTH - 2 * Panel.SHADOW
        self.MARGIN = 40
        self.PAD = (22, 18)
        self.SPACING = 10
        super().__init__(parent)
        self.working = load_settings().clone()
        self.known = _known_accounts()
        column = self.column

        head = hbox(None, (0, 0, 0, 0), 12)
        head.addWidget(HeroIcon("calendar-check", 42), 0, Qt.AlignmentFlag.AlignVCenter)
        titles = vbox(None, (0, 0, 0, 0), 2)
        titles.addWidget(Text("定时启动", "h1"))
        self.subtitle = Text(
            "时间到自动打开游戏并运行今日未完成日常。点击日程空格或右上角「新增时段」，点击色块修改。",
            "sub",
            wrap=True,
        )
        titles.addWidget(self.subtitle)
        head.addLayout(titles, 1)
        self.master = self.master_toggle = Toggle(self.working.enabled, self.panel)
        self.master.setToolTip(t("总开关：关闭后保存的时段全部停用，不参与自动启动"))
        self.master.toggled.connect(self._master_changed)
        head.addWidget(self.master, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(head)

        self.body = QWidget(self.panel)
        body_layout = vbox(self.body, (0, 0, 0, 0), 8)
        top_row = hbox(None, (0, 0, 0, 0), 8)
        self.count_label = Text("", "muted")
        top_row.addWidget(self.count_label, 1, Qt.AlignmentFlag.AlignVCenter)
        self.add_button = Button(
            "新增时段", "primary", "plus", "sm", on_click=self._add_now
        )
        top_row.addWidget(self.add_button, 0, Qt.AlignmentFlag.AlignVCenter)
        body_layout.addLayout(top_row)

        self.week = WeekView(self.body)
        self.calendar = self.week
        self.week.slot_clicked.connect(self._edit)
        self.week.empty_clicked.connect(self._add)
        body_layout.addWidget(self.week)

        self.problem_label = self.message = Text("", "bad", wrap=True)
        self.problem_label.hide()
        body_layout.addWidget(self.problem_label)

        self.in_clone = CheckBox("在桌面分身跑", self.working.in_clone)
        self.in_clone.setToolTip(t("定时启动时在桌面分身运行，不占用主桌面键鼠"))
        self.wake = CheckBox("电脑睡着时叫醒它", self.working.wake)
        self.wake.setToolTip(t("睡眠中会被叫醒；完全关机的电脑叫不醒"))
        self.close_game = CheckBox("做完关闭游戏", self.working.close_game)
        self.shutdown = CheckBox("做完关机", self.working.shutdown)
        self.shutdown.setToolTip(t("定时启动跑的那次完成后关机，请谨慎开启"))
        for box in (self.in_clone, self.wake, self.close_game, self.shutdown):
            box.toggled.connect(lambda _on: self._sync_options())
        self.wake_toggle = self.wake
        self.in_clone_toggle = self.in_clone
        self.close_game_toggle = self.close_game
        self.shutdown_toggle = self.shutdown
        self.option_box, _flow = flow_container(
            [self.in_clone, self.wake, self.close_game, self.shutdown],
            spacing=18,
        )
        body_layout.addWidget(self.option_box)
        column.addWidget(self.body, 1)

        buttons = hbox(None, (0, 4, 0, 0), 8)
        buttons.addStretch(1)
        self.cancel_button = Button("取消", "secondary", on_click=self.reject)
        buttons.addWidget(self.cancel_button)
        self.save_button = Button("保存", "primary", on_click=self._save)
        buttons.addWidget(self.save_button)
        column.addLayout(buttons)

        self._master_changed(self.working.enabled)
        self._refresh_week()
        QTimer.singleShot(0, self.week.scroll_to_first)

    # ------------------------------------------------------------ state

    @property
    def slots(self) -> list[Slot]:
        return self.working.slots

    def _sync_options(self, *_args: Any) -> None:
        self.working.wake = self.wake.isChecked()
        self.working.in_clone = self.in_clone.isChecked()
        self.working.close_game = self.close_game.isChecked()
        self.working.shutdown = self.shutdown.isChecked()

    def _master_changed(self, on: bool) -> None:
        self.working.enabled = bool(on)
        self.body.setEnabled(bool(on))
        self._refresh_week()

    def _refresh_week(self) -> None:
        total = len(self.working.slots)
        room = self.working.enabled and total < MAX_SLOTS
        self.week.set_slots(self.working.slots, self.known, bad=None, room=room)
        self.count_label.set_text(
            tf("已设定 {n} / {m} 个时段", n=total, m=MAX_SLOTS)
        )
        self.add_button.setEnabled(room)
        if total >= MAX_SLOTS:
            self.add_button.setToolTip(tf("最多 {n} 个时段", n=MAX_SLOTS))
            self.add_button.set_label("已达上限")
        else:
            self.add_button.setToolTip(t("新增时段"))
            self.add_button.set_label("新增时段")
        self._validate()

    def _validate(self) -> None:
        why = ""
        if any(not slot.days for slot in self.working.slots):
            why = "有时段没有选择星期，请点开色块补选后再保存。"
        self.problem_label.set_text(why)
        self.problem_label.setVisible(bool(why))
        self.save_button.setEnabled(not why)

    def _suggest_time(self) -> tuple[int, int]:
        used = {slot.effective_time() for slot in self.working.slots}
        if (21, 0) not in used:
            return 21, 0
        for step in range(0, 24 * 60, MINUTE_STEP):
            hour, minute = divmod(step, 60)
            if (hour, minute) not in used:
                return hour, minute
        return 21, 0

    def _add_now(self) -> None:
        if len(self.working.slots) >= MAX_SLOTS or not self.working.enabled:
            return
        hour, minute = self._suggest_time()
        self._add(datetime.now().weekday(), hour, minute)

    def _add(self, day: int, hour: int, minute: int = 0) -> None:
        if len(self.working.slots) >= MAX_SLOTS or not self.working.enabled:
            return
        nearest = min(MINUTES, key=lambda value: abs(value - minute))
        current_id = _current_account_id()
        slot = Slot(
            hour=int(hour) % 24,
            minute=int(nearest),
            days=[int(day) % 7],
            on=True,
            account=current_id if current_id else "",
        )
        editor = SlotEditorDialog(
            slot, self.window(), others=list(self.working.slots), known=self.known, new=True
        )
        if not editor.exec() or editor.deleted:
            return
        if len(self.working.slots) >= MAX_SLOTS:
            return
        self.working.slots.append(editor.result_slot())
        self._refresh_week()

    def _edit(self, slot: Slot) -> None:
        index = next((i for i, item in enumerate(self.working.slots) if item is slot), None)
        if index is None:
            return
        others = [item for item in self.working.slots if item is not slot]
        editor = SlotEditorDialog(slot, self.window(), others=others, known=self.known)
        if not editor.exec():
            return
        if editor.deleted:
            self.working.slots.pop(index)
        else:
            self.working.slots[index] = editor.result_slot()
        self._refresh_week()

    def _save(self) -> None:
        self._sync_options()
        self.working.enabled = self.master.isChecked()
        why = store(self.working)
        if why:
            self.problem_label.set_text(why)
            self.problem_label.setVisible(True)
            self._place()
            return
        self.accept()

    def mouseReleaseEvent(self, event) -> None:
        if not self.panel.geometry().contains(event.position().toPoint()):
            self.reject()
        super().mouseReleaseEvent(event)


__all__ = [
    "DayChip",
    "ScheduleDialog",
    "SlotEditor",
    "SlotEditorDialog",
    "WeekView",
]
