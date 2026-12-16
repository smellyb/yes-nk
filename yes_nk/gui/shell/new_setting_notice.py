"""每版本仅展示一次的新特性高亮提示卡与定时引导调度器（Theme / HUD / Schedule / Problem Image）。"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QPainter, QPainterPath, QPen, QRegion
from PySide6.QtWidgets import QFrame, QWidget

from yes_nk import __version__
from yes_nk.compat.safe_json import write_text_atomic
from yes_nk.config import PROJECT_ROOT
from yes_nk.gui import theme
from yes_nk.gui.shell import cover, data
from yes_nk.gui.shell.floating import Floating, Panel
from yes_nk.gui.shell.page import pill
from yes_nk.gui.shell.safe import guarded
from yes_nk.gui.shell.widgets import (
    Button,
    Card,
    IconTile,
    Inset,
    Text,
    grid_container,
    hbox,
    vbox,
)

NOTICE_FILE = PROJECT_ROOT / "configs" / "new_setting_notice.json"
RETRY_MS = 30_000

FEATURES: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "sun-moon",
        "claim",
        "淡紫 / 深色双主题",
        "侧边栏底部一键切换主题，附带 550ms 圆形扩散揭示动效。",
        "home",
    ),
    (
        "monitor",
        "trade",
        "游戏内悬浮状态条",
        "实时显示执行进度与耗时，自动排除截图遮挡，不干扰识别。",
        "settings",
    ),
    (
        "calendar-check",
        "grow",
        "定时自动日常",
        "支持按时段自动启动日常流水线，挂机清体力更省心。",
        "home",
    ),
    (
        "bug",
        "fight",
        "820px @2x 问题诊断长图",
        "失败自动留存前 5 帧与读数，在「问题回报」一键复制或打包 GitHub。",
        "problem",
    ),
)


def _version_key(version: str | None = None) -> str:
    ver = str(version or __version__).strip().lstrip("vV") or "0.1.0"
    return f"seen_v{ver}"


def should_show(version: str | None = None, path: Path | None = None) -> bool:
    """检查当前版本的新特性提示卡是否尚未展示过。"""
    target = path or NOTICE_FILE
    key = _version_key(version)
    try:
        saved = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            return not bool(saved.get(key))
    except (OSError, ValueError):
        pass
    return True


def mark_seen(version: str | None = None, path: Path | None = None) -> None:
    """原子写入当前版本的已读标记。"""
    target = path or NOTICE_FILE
    key = _version_key(version)
    try:
        try:
            saved = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        saved[key] = True
        target.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(target, json.dumps(saved, ensure_ascii=False, indent=2))
    except OSError:
        pass


class NewSettingNoticeCard(Card):
    """一次性的版本新特性高亮卡片，可直接嵌入首页或浮窗显示。"""

    dismissed = Signal()

    def __init__(
        self,
        navigate: Callable[[str], None] | None = None,
        version: str | None = None,
        seen_file: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._navigate = navigate
        self._version = str(version or __version__).strip().lstrip("vV") or __version__
        self._seen_file = seen_file

        column = vbox(self, (18, 14, 18, 14), 12)
        head = hbox(None, (0, 0, 0, 0), 10)
        head.addWidget(IconTile("sparkles", 34, 18, kind="claim"), 0, Qt.AlignmentFlag.AlignVCenter)
        titles = vbox(None, (0, 0, 0, 0), 1)
        title_line = hbox(None, (0, 0, 0, 0), 8)
        title_line.addWidget(Text("新版本功能亮点", "h2"))
        title_line.addWidget(pill(f"v{self._version}", "run"), 0, Qt.AlignmentFlag.AlignVCenter)
        title_line.addStretch(1)
        titles.addLayout(title_line)
        titles.addWidget(Text("本次更新为你带来了全新视觉界面与 4 项实用能力", "muted", wrap=True))
        head.addLayout(titles, 1)
        self.close_btn = Button("", "ghost", "x", "sm", on_click=self.dismiss)
        self.close_btn.setFixedSize(28, 28)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        column.addLayout(head)

        grid_box, grid = grid_container(220, spacing=8, max_columns=2)
        for icon_name, kind, title, desc, nav_key in FEATURES:
            item = Inset()
            row = hbox(item, (12, 10, 12, 10), 10)
            row.addWidget(IconTile(icon_name, 30, 16, kind=kind), 0, Qt.AlignmentFlag.AlignTop)
            txt = vbox(None, (0, 0, 0, 0), 2)
            txt.addWidget(Text(title, "h3", elide=True))
            txt.addWidget(Text(desc, "muted", wrap=True))
            row.addLayout(txt, 1)
            if callable(self._navigate):
                item.setCursor(Qt.CursorShape.PointingHandCursor)
                item.mouseReleaseEvent = (  # type: ignore[method-assign]
                    lambda event, k=nav_key: self._jump(event, k)
                )
            grid.addWidget(item)
        column.addWidget(grid_box)

        footer = hbox(None, (0, 2, 0, 0), 8)
        footer.addStretch(1)
        self.ack_btn = Button("知道了", "primary", "check", "sm", on_click=self.dismiss)
        footer.addWidget(self.ack_btn)
        column.addLayout(footer)

    def _jump(self, event: Any, key: str) -> None:
        if event.button() == Qt.MouseButton.LeftButton and callable(self._navigate):
            self.dismiss()
            self._navigate(key)

    def dismiss(self) -> None:
        mark_seen(self._version, self._seen_file)
        self.hide()
        self.dismissed.emit()


class NewSettingNoticeDialog(Floating):
    """居中浮窗形态的新特性提示（当宿主没有内联横幅槽位时使用）。"""

    PANEL_WIDTH = 620 - 2 * Panel.SHADOW

    def __init__(
        self,
        parent: QWidget | None,
        navigate: Callable[[str], None] | None = None,
        version: str | None = None,
        seen_file: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.card = NewSettingNoticeCard(navigate, version, seen_file, self)
        self.card.dismissed.connect(self.accept)
        self.column.addWidget(self.card)


@dataclass
class Step:
    target: Callable[[], QWidget | None]
    title: str
    body: str
    before: Callable[[], None] | None = None


class _TourCard(QFrame):
    CARD_WIDTH = 300

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedWidth(self.CARD_WIDTH)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        corner = float(theme.radius()) + 4
        painter.setPen(QPen(theme.color("line2"), 1))
        painter.setBrush(theme.color("card"))
        painter.drawRoundedRect(
            QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), corner, corner
        )


class CoachMarks(QWidget):
    """高亮指定控件的轻量交互导览遮罩。"""

    HOLE_PAD = 8
    GAP = 14
    RING = 3

    def __init__(
        self,
        window: QWidget,
        steps: list[Step],
        on_done: Callable[[], None] = lambda: None,
    ) -> None:
        super().__init__(window)
        self._window = window
        self._steps = steps
        self._on_done = on_done
        self._index = 0
        self._hole = QRect()
        self._area = QRect()
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setStyleSheet(theme.style_sheet())

        self.card = _TourCard(self)
        column = vbox(self.card, (18, 14, 18, 14), 8)
        self.count = Text("", "muted")
        column.addWidget(self.count)
        self.title = Text("", "h2", wrap=True)
        column.addWidget(self.title)
        self.body = Text("", "sub", wrap=True)
        column.addWidget(self.body)
        row = hbox(None, (0, 6, 0, 0), 8)
        self.skip = Button("跳过", "ghost", size="sm", on_click=self.finish)
        row.addWidget(self.skip)
        row.addStretch(1)
        self.back = Button("上一步", "secondary", size="sm", on_click=lambda: self.go(-1))
        row.addWidget(self.back)
        self.next = Button("下一步", "primary", size="sm", on_click=lambda: self.go(1))
        row.addWidget(self.next)
        column.addLayout(row)

        self._follow = QTimer(self)
        self._follow.timeout.connect(guarded("coach marks", self._tick))
        self._cover: Any = None

    def start(self) -> None:
        self._cover = cover.follow(self, self._window, guarded("coach marks", self._place))
        self.show()
        self.raise_()
        self._show_step()
        self._follow.start(120)

    def go(self, delta: int) -> None:
        index = self._index + delta
        if index >= len(self._steps):
            self.finish()
            return
        self._index = max(0, index)
        self._show_step()

    def _show_step(self) -> None:
        step = self._steps[self._index]
        if step.before is not None:
            step.before()
        last = self._index == len(self._steps) - 1
        self.count.set_text(f"{self._index + 1} / {len(self._steps)}")
        self.title.set_text(step.title)
        self.body.set_text(step.body)
        self.back.setVisible(self._index > 0)
        self.next.set_label("知道了" if last else "下一步")
        self.skip.setVisible(not last)
        self._place()

    def finish(self) -> None:
        self._follow.stop()
        self.hide()
        self.deleteLater()
        self._on_done()

    def _tick(self) -> None:
        if self._cover is None or not self._cover.sync():
            self._place()

    def _target_rect(self) -> QRect:
        target = self._steps[self._index].target()
        if target is None or not target.isVisible():
            return QRect()
        top_left = target.mapTo(self._window, QPoint(0, 0))
        return QRect(top_left, target.size()).adjusted(
            -self.HOLE_PAD, -self.HOLE_PAD, self.HOLE_PAD, self.HOLE_PAD
        )

    def _place(self) -> None:
        hole = self._target_rect()
        lay = self.card.layout()
        if lay is not None:
            lay.activate()
            height = lay.heightForWidth(_TourCard.CARD_WIDTH)
            self.card.setFixedHeight(height if height > 0 else self.card.sizeHint().height())
        card = self.card.size()
        area = self.rect()
        if hole.isNull():
            x, y = (area.width() - card.width()) // 2, (area.height() - card.height()) // 2
        elif hole.right() + self.GAP + card.width() <= area.right() - self.GAP:
            x, y = hole.right() + self.GAP, hole.top()
        else:
            x, y = hole.left(), hole.bottom() + self.GAP
            if y + card.height() > area.bottom() - self.GAP:
                y = hole.top() - self.GAP - card.height()
        x = min(max(self.GAP, x), max(self.GAP, area.width() - card.width() - self.GAP))
        y = min(max(self.GAP, y), max(self.GAP, area.height() - card.height() - self.GAP))
        self.card.move(x, y)
        if hole != self._hole or area != self._area:
            self._hole = hole
            self._area = QRect(area)
            mask = QRegion(area)
            if not hole.isNull():
                mask = mask.subtracted(QRegion(hole, QRegion.RegionType.Rectangle))
            self.setMask(mask)
            self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        shade = QPainterPath()
        shade.addRect(QRectF(self.rect()))
        corner = 8.0
        ring = QRectF(self._hole).adjusted(-self.RING, -self.RING, self.RING, self.RING)
        if not self._hole.isNull():
            hole = QPainterPath()
            hole.addRoundedRect(ring, corner, corner)
            shade = shade.subtracted(hole)
        painter.fillPath(shade, theme.color("shot", 0.62 if theme.is_dark() else 0.42))
        if not self._hole.isNull():
            painter.setPen(QPen(theme.color("primary"), self.RING))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            half = self.RING / 2
            painter.drawRoundedRect(ring.adjusted(half, half, -half, -half), corner, corner)

    def mousePressEvent(self, event) -> None:
        event.accept()


def show_notice(
    shell: Any,
    *,
    version: str | None = None,
    seen_file: Path | None = None,
) -> NewSettingNoticeCard | NewSettingNoticeDialog | None:
    """若当前版本尚未展示过新特性提示，则展示一次并持久化已读标记。"""
    if not should_show(version, seen_file):
        return None
    navigate = getattr(shell, "navigate", None)
    slot = getattr(shell, "show_notice_card", None)
    if callable(slot):
        card = NewSettingNoticeCard(navigate, version, seen_file)
        slot(card)
        return card
    parent = getattr(shell, "window", None) or getattr(shell, "root_widget", None)
    if isinstance(shell, QWidget) and parent is None:
        parent = shell
    dlg = NewSettingNoticeDialog(parent, navigate, version, seen_file)
    dlg.open()
    return dlg


def schedule(
    shell: Any,
    delay_ms: int = 2500,
    *,
    version: str | None = None,
    seen_file: Path | None = None,
) -> QTimer | None:
    """在非定时启动且空闲时，延迟弹出每版本一次的新特性高亮提示卡。"""
    try:
        from yes_nk.compat.quiet_scheduled_open import scheduled

        if scheduled():
            return None
    except Exception:
        pass
    if not should_show(version, seen_file):
        return None

    parent = getattr(shell, "window", None) or getattr(shell, "root_widget", None)
    timer = QTimer(parent if isinstance(parent, QWidget) else None)
    timer.setSingleShot(True)

    def check() -> None:
        if data.busy():
            timer.start(RETRY_MS)
            return
        show_notice(shell, version=version, seen_file=seen_file)

    timer.timeout.connect(guarded("new setting notice", check))
    timer.start(max(0, int(delay_ms)))
    return timer
