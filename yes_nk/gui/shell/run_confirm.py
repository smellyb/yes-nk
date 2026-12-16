"""运行前居中确认浮窗：模式切换、耗时预估、可临时微调的 PickTile 网格与键鼠风控提示。"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import inspect
from typing import Any

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QFrame, QScrollArea, QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell import icons, motion
from yes_nk.gui.shell.floating import Floating, Panel
from yes_nk.gui.shell.page import pill, set_pill
from yes_nk.gui.shell.widgets import (
    Alert,
    Button,
    CheckBox,
    IconTile,
    Segmented,
    StateIcon,
    Text,
    fmt_minutes,
    grid_container,
    hbox,
    mix,
    tf,
    vbox,
)

MODE_INCOMPLETE = "incomplete"
MODE_ALL = "all"

PANEL_WIDTH = 740
WINDOW_GAP = 32

_CATEGORY_ICON = {
    "启动与奖励": ("sparkles", "claim"),
    "商店相关": ("shopping-cart", "trade"),
    "日常养成": ("heart", "grow"),
    "副本挑战": ("swords", "fight"),
    "联盟与活动": ("users-round", "week"),
}


class TaskPickItem:
    """标准化确认浮窗内的单个待执行任务项。"""

    def __init__(self, raw: Any) -> None:
        if isinstance(raw, str):
            self.key = raw
            self.name = raw
            self.short = raw
            self.category = ""
            self.icon = "sparkles"
            self.kind = "plain"
            self.included = True
            self.done = False
            self.done_text = ""
            self.duration = 0.0
            return

        if isinstance(raw, tuple) and len(raw) >= 2:
            self.key = str(raw[0])
            self.name = str(raw[1])
            self.short = self.name
            self.category = str(raw[2]) if len(raw) > 2 else ""
            default_icon, default_kind = _CATEGORY_ICON.get(self.category, ("sparkles", "plain"))
            self.icon = default_icon
            self.kind = default_kind
            self.included = bool(raw[3]) if len(raw) > 3 else True
            self.done = bool(raw[4]) if len(raw) > 4 else False
            self.done_text = ""
            self.duration = 0.0
            return

        getter = raw.get if isinstance(raw, dict) else lambda k, d=None: getattr(raw, k, d)
        self.key = str(getter("key", "") or getter("name", ""))
        self.name = str(getter("name", self.key) or self.key)
        self.short = str(getter("short", self.name) or self.name)
        self.category = str(getter("category", "") or "")
        default_icon, default_kind = _CATEGORY_ICON.get(self.category, ("sparkles", "plain"))
        self.icon = str(getter("icon", "") or default_icon)
        self.kind = str(getter("kind", "") or default_kind)
        self.included = bool(getter("included", True))
        self.done = bool(getter("done", False))
        self.done_text = str(getter("done_text", "") or "")
        try:
            self.duration = max(0.0, float(getter("duration", 0.0) or 0.0))
        except (TypeError, ValueError):
            self.duration = 0.0


def default_mode(items: list[TaskPickItem]) -> str:
    """有已勾选且今日未完成项时默认「跑没跑完的」，否则「全部重跑」。"""
    has_left = any(item.included and not item.done for item in items)
    return MODE_INCOMPLETE if has_left else MODE_ALL


def will_run(
    ticks: dict[str, bool],
    done: dict[str, bool],
    mode: str,
) -> list[str]:
    return [
        key
        for key, on in ticks.items()
        if on and not (mode == MODE_INCOMPLETE and done.get(key))
    ]


class HeroIcon(QWidget):
    """顶部圆形淡紫渐变主图标徽章。"""

    def __init__(self, icon_name: str, size: int = 44, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._icon = icon_name
        self.setFixedSize(size, size)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = float(self.width())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("primary", 0.16))
        painter.drawEllipse(QRectF(0, 0, side, side))
        inner = QRectF(5, 5, side - 10, side - 10)
        gradient = QLinearGradient(inner.topLeft(), inner.bottomRight())
        gradient.setColorAt(0.0, mix(theme.color("primary"), theme.color("on_primary"), 0.18))
        gradient.setColorAt(1.0, theme.color("primary"))
        painter.setBrush(gradient)
        painter.drawEllipse(inner)
        pad = side * 0.3
        icons.paint(
            painter,
            QRectF(pad, pad, side - 2 * pad, side - 2 * pad),
            self._icon,
            theme.color("on_primary"),
            2.1,
        )


class PickTile(QWidget):
    """单个可执行任务瓷砖：点击切换临时勾选状态，今日已完成附带绿色柔和底。"""

    def __init__(
        self,
        item: TaskPickItem,
        on_toggle: Callable[[str, bool], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.item = item
        self._on_toggle = on_toggle
        self._locked = False
        self._on = item.included
        self._done = item.done
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hover = motion.HoverFade(self, self.update)
        self._lit = motion.Tween(self, self.update, 180, 1.0 if item.included else 0.0)

        layout = vbox(self, (12, 11, 10, 10), 0)
        top = hbox(None, (0, 0, 0, 0), 0)
        self.tile = IconTile(item.icon, 30, 16, kind=item.kind)
        self.tile.follow_hover(self)
        top.addWidget(self.tile)
        top.addStretch(1)
        self.check = CheckBox("", item.included)
        self.check.setFixedSize(24, 24)
        self.check.toggled.connect(self._toggled)
        top.addWidget(self.check, 0, Qt.AlignmentFlag.AlignTop)
        layout.addLayout(top)
        layout.addSpacing(8)
        self.name = Text(item.short, "h3", elide=True)
        layout.addWidget(self.name)
        layout.addSpacing(2)
        state = hbox(None, (0, 0, 0, 0), 4)
        self.mark = StateIcon("done", 12)
        self.state = Text("", "muted", elide=True)
        state.addWidget(self.mark)
        state.addWidget(self.state, 1)
        layout.addLayout(state)
        layout.addStretch(1)
        theme.on_theme_changed(self, self.update)

    def _toggled(self, on: bool) -> None:
        self._on = on
        self._lit.go(1.0 if on else 0.0)
        self._on_toggle(self.item.key, on)

    def show_state(self, ticked: bool, done: bool, done_text: str, locked: bool) -> None:
        self._locked = locked
        self._done = done
        self._on = ticked and not locked
        self._lit.go(1.0 if self._on else 0.0)
        self.check.set_checked_quietly(self._on)
        self.check.setVisible(not locked)
        self.setCursor(
            Qt.CursorShape.ArrowCursor if locked else Qt.CursorShape.PointingHandCursor
        )
        self.mark.setVisible(done)
        if done:
            self.mark.set_state("done")
        self.state.set_text((done_text or "已完成") if done else "未完成")
        self.state.set_role("ok" if done else "muted")
        off = not self._on
        self.tile.set_off(off)
        self.name.set_role("muted" if off else "h3")
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        corner = float(theme.radius()) - 2
        lit = float(self._lit.value)
        hover = 0.0 if self._locked else float(self._hover.value)
        if self._locked:
            painter.setPen(QPen(theme.color("ok" if self._done else "line"), 1))
            painter.setBrush(theme.color("ok_soft" if self._done else "inset"))
            painter.drawRoundedRect(body, corner, corner)
            return
        base = theme.color("ok_soft") if self._done else theme.color("card")
        wash = mix(base, theme.color("primary"), 0.07 * lit)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("shadow", 0.06 + 0.04 * hover))
        painter.drawRoundedRect(body.adjusted(0, 2, 0, 2), corner, corner)
        painter.setBrush(wash)
        rest_edge = theme.color("ok") if self._done else theme.color("line2")
        edge = mix(rest_edge, theme.color("primary"), max(lit, 0.5 * hover))
        painter.setPen(QPen(edge, 1.0 + 0.6 * lit))
        painter.drawRoundedRect(body, corner, corner)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._locked:
            self.check.setChecked(not self.check.isChecked())
        super().mouseReleaseEvent(event)


def _invoke_callback(cb: Callable[..., Any] | None, *args: Any) -> None:
    if cb is None:
        return
    try:
        sig = inspect.signature(cb)
        pos_params = [
            p
            for p in sig.parameters.values()
            if p.kind
            in (
                inspect.Parameter.POSITIONAL_ONLY,
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
            )
        ]
        has_varargs = any(
            p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values()
        )
        if not pos_params and not has_varargs:
            cb()
        else:
            cb(*args[: len(pos_params) if not has_varargs else len(args)])
    except (TypeError, ValueError):
        cb(*args)


class RunConfirm(Floating):
    """运行前居中模态确认浮窗：支持模式切换、临时选关、预计耗时与键鼠提醒。"""

    PANEL_WIDTH = PANEL_WIDTH - 2 * Panel.SHADOW
    MARGIN = 2 * WINDOW_GAP
    SPACING = 14

    def __init__(
        self,
        parent: QWidget | None,
        items: Iterable[Any],
        *,
        mode: str = MODE_INCOMPLETE,
        in_clone: bool = False,
        eta_seconds: float = 0,
        on_confirm: Callable[..., Any] | None = None,
        on_cancel: Callable[..., Any] | None = None,
    ) -> None:
        super().__init__(parent)
        self._items = [TaskPickItem(it) for it in items]
        self._in_clone = bool(in_clone)
        self._eta_seconds = max(0.0, float(eta_seconds or 0.0))
        self._on_confirm = on_confirm
        self._on_cancel = on_cancel
        self._callback_fired = False
        self.result: dict[str, Any] | None = None

        self._done = {item.key: item.done for item in self._items}
        self._done_text = {item.key: item.done_text for item in self._items}
        self.ticks = {item.key: item.included for item in self._items}
        if mode in (MODE_INCOMPLETE, MODE_ALL):
            self.mode = mode
        else:
            self.mode = default_mode(self._items)

        column = self.column

        head = hbox(None, (0, 0, 0, 0), 12)
        head.addWidget(HeroIcon("monitor" if self._in_clone else "play"))
        titles = vbox(None, (0, 0, 0, 0), 2)
        title_line = hbox(None, (0, 0, 0, 0), 8)
        title_line.addWidget(
            Text("在桌面分身运行" if self._in_clone else "一键完成日常", "h1")
        )
        self.target_pill = pill(
            "桌面分身" if self._in_clone else "本机窗口",
            "run" if self._in_clone else None,
        )
        title_line.addWidget(self.target_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        title_line.addStretch(1)
        titles.addLayout(title_line)
        self.subtitle = Text("", "sub", elide=True)
        titles.addWidget(self.subtitle)
        head.addLayout(titles, 1)
        self.close_button = Button("", "ghost", "x", on_click=self.reject)
        self.close_button.setFixedSize(32, 32)
        head.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignTop)
        column.addLayout(head)

        modes = hbox(None, (0, 0, 0, 0), 10)
        self.mode_switch = Segmented(
            (MODE_INCOMPLETE, MODE_ALL),
            self.mode,
            labels={MODE_INCOMPLETE: "跑没跑完的", MODE_ALL: "全部重跑"},
            accent=True,
        )
        self.mode_switch.changed.connect(self._set_mode)
        modes.addWidget(self.mode_switch)
        self.eta_pill = pill("")
        modes.addWidget(self.eta_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        modes.addStretch(1)
        self.select_all = CheckBox("全选", False)
        self.select_all.toggled.connect(self._select_all)
        modes.addWidget(self.select_all, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(modes)

        body = QWidget()
        lists = vbox(body, (2, 2, 6, 2), 10)
        self.tiles: dict[str, PickTile] = {}
        box, grid = grid_container(146, spacing=10, row_height=96)
        for item in self._items:
            tile = PickTile(item, self._toggle)
            grid.addWidget(tile)
            self.tiles[item.key] = tile
        lists.addWidget(box)
        lists.addStretch(1)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setWidget(body)
        self._apply_scroll_style()
        theme.on_theme_changed(self, self._apply_scroll_style)
        column.addWidget(self.scroll, 1)

        if self._in_clone:
            self.alert = Alert(
                "info",
                text="游戏在桌面分身窗口里运行，主桌面键盘和鼠标照常使用，不会被抢占。",
                icon_name="monitor",
            )
        else:
            self.alert = Alert(
                "warn",
                text="执行期间请不要移动鼠标或按键盘，一旦检测到操作会自动安全让权停下。",
                icon_name="mouse",
            )
        column.addWidget(self.alert)

        footer = hbox(None, (0, 2, 0, 0), 10)
        self.close_game = CheckBox("跑完关闭游戏", False)
        self.continue_on_failure = CheckBox("失败也继续后续项", False)
        footer.addWidget(self.close_game, 0, Qt.AlignmentFlag.AlignVCenter)
        footer.addWidget(self.continue_on_failure, 0, Qt.AlignmentFlag.AlignVCenter)
        footer.addStretch(1)
        self.cancel_button = Button("取消", "secondary", on_click=self.reject)
        self.confirm_button = Button("开始执行", "primary", "play", "lg", on_click=self.accept)
        footer.addWidget(self.cancel_button)
        footer.addWidget(self.confirm_button)
        column.addLayout(footer)

        self._refresh()

    def _apply_scroll_style(self) -> None:
        line = theme.tokens()["line2"]
        self.scroll.setStyleSheet(
            "QScrollArea, QScrollArea > QWidget > QWidget { background: transparent; }"
            " QScrollBar:vertical { background: transparent; width: 6px; margin: 0; }"
            f" QScrollBar::handle:vertical {{ background: {line}; border-radius: 3px;"
            " min-height: 28px; }"
            " QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
            " QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }"
        )

    def _set_mode(self, mode: str) -> None:
        self.mode = mode
        self._refresh()

    def _toggle(self, key: str, on: bool) -> None:
        self.ticks[key] = on
        self._refresh()

    def _select_all(self, on: bool) -> None:
        for key, tile in self.tiles.items():
            if not tile._locked:
                self.ticks[key] = on
        self._refresh()

    def run_keys(self) -> list[str]:
        return will_run(self.ticks, self._done, self.mode)

    def _estimated_seconds(self, keys: list[str]) -> float:
        if not keys:
            return 0.0
        selected_set = set(keys)
        item_total = sum(
            item.duration for item in self._items if item.key in selected_set and item.duration > 0
        )
        if item_total > 0:
            return item_total
        if self._eta_seconds > 0 and self._items:
            enabled_count = max(1, sum(1 for item in self._items if item.included))
            return self._eta_seconds * (len(keys) / enabled_count)
        return self._eta_seconds

    def _refresh(self) -> None:
        for item in self._items:
            done = bool(self._done.get(item.key))
            self.tiles[item.key].show_state(
                self.ticks[item.key],
                done,
                self._done_text.get(item.key, "已完成"),
                self.mode == MODE_INCOMPLETE and done,
            )
        keys = self.run_keys()
        count = len(keys)
        open_keys = [key for key, tile in self.tiles.items() if not tile._locked]
        self.select_all.set_checked_quietly(
            bool(open_keys) and all(self.ticks[key] for key in open_keys)
        )
        if self.mode == MODE_INCOMPLETE:
            self.subtitle.set_text("做完的会自动跳过，未勾选的不会运行")
        else:
            self.subtitle.set_text("勾选的项目全部重跑，今日已完成的也会再跑一次")

        eta = self._estimated_seconds(keys)
        if eta > 0:
            set_pill(self.eta_pill, tf("预计耗时约 {dur}", dur=fmt_minutes(eta)))
        else:
            set_pill(self.eta_pill, "")

        self.confirm_button.set_label(tf("开始执行（{n} 项）", n=count))
        self.confirm_button.setEnabled(count > 0)

    def build_result(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "ticks": dict(self.ticks),
            "run_keys": self.run_keys(),
            "in_clone": self._in_clone,
            "close_game": self.close_game.isChecked(),
            "continue_on_failure": self.continue_on_failure.isChecked(),
        }

    def accept(self) -> None:
        self.result = self.build_result()
        super().accept()
        if not self._callback_fired:
            self._callback_fired = True
            _invoke_callback(self._on_confirm, self.result)

    def reject(self) -> None:
        self.result = None
        super().reject()
        if not self._callback_fired:
            self._callback_fired = True
            _invoke_callback(self._on_cancel)

    def content_height(self, width: int) -> int:
        need = super().content_height(width)
        inner = max(120, width - 2 * Panel.SHADOW - 2 * self.PAD[0] - 12)
        lay = self.scroll.widget().layout()
        lists = lay.heightForWidth(inner) if lay is not None and lay.hasHeightForWidth() else 180
        return max(300, need - self.scroll.sizeHint().height() + min(lists + 8, 360))

    def mouseReleaseEvent(self, event) -> None:
        if not self.panel.geometry().contains(event.position().toPoint()):
            self.reject()
        super().mouseReleaseEvent(event)
