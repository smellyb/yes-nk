"""3 态首页（日常仪表盘 / 运行时驾驶舱 / 战报结算台），对齐 YES-BD2 ``home.py``。

- View 0 ``idle``：顶部提示条堆栈（崩溃恢复 / FPS 提示 / 玩家呼救）+ Hero 卡片（ProgressRing +
  主行动按钮）+ 定时启动与游戏窗口 2 卡行 + 自适应多列任务面板（今日日常 / 本周与限时活动）；
- View 1 ``running``：顶部 SegBar 进度 + 实时画面（本机帧或桌面分身 LIVE_FILE）+ 实时日志 +
  可滚动执行时间线，支持暂停 / 继续 / 停止；
- View 2 ``summary``：4 张 KPI 卡 + ReportBanner（失败直达报表 / 问题回报）+ 截图缩略图 +
  执行明细；支持当天多次运行的历史切换与「返回上次战报」。
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
import time
from typing import Any, Callable

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QWidget,
)

from yes_nk.gui import theme
from yes_nk.gui.shell import clone_flow, data, icons, motion, schedule_ui
from yes_nk.gui.shell.page import Page, pill, set_pill
from yes_nk.gui.shell.widgets import (
    Alert,
    Button,
    Card,
    IconTile,
    Inset,
    Picture,
    ProgressRing,
    SegBar,
    Segmented,
    Separator,
    StateIcon,
    Text,
    Toggle,
    WeekDots,
    card_body,
    clear_layout,
    draw_fitted,
    flow_container,
    fmt_clock,
    fmt_minutes,
    grid_container,
    hbox,
    mix,
    set_prop,
    t,
    tf,
    vbox,
)

WEEKDAYS = "一二三四五六日"
DEFAULT_TASK_SECONDS = 45.0
MAX_LOGS = 5
GAME_RATIO_TOLERANCE = 0.015
MESSAGE_SECONDS = 8.0


def _lazy(dotted: str) -> Any:
    try:
        import importlib

        return importlib.import_module(dotted)
    except Exception:
        return None


_STATE_ALIASES = {
    "ok": "done",
    "completed": "done",
    "success": "done",
    "passed": "done",
    "error": "fail",
    "failed": "fail",
    "pending": "wait",
}


def _in_desktop_clone() -> bool:
    """当前进程是否运行在桌面分身子会话内（惰性导入，异常按 False）。"""
    try:
        from yes_nk.utils import desktop_clone

        return bool(desktop_clone.in_clone())
    except Exception:
        return False


def _normalise_state(state: Any) -> str:
    raw = str(state or "wait").strip().lower()
    return _STATE_ALIASES.get(raw, raw or "wait")


# ---------------------------------------------------------------- shared cards


class ClickableCard(Card):
    """可点击卡片：悬停时边缘平滑染上淡紫，点击触发回调。"""

    edge_fades = True

    def __init__(
        self,
        parent: QWidget | None = None,
        tone: str | None = None,
        on_click: Callable[[], Any] | None = None,
    ) -> None:
        super().__init__(parent, tone)
        self._on_click = on_click
        self.hover: motion.HoverFade | None = None
        if on_click is not None:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.hover = motion.HoverFade(self, self.update)

    def edge_colour(self):
        base = super().edge_colour()
        if self.hover is None or self.hover.value <= 0:
            return base
        return mix(base, theme.color("primary"), 0.45 * float(self.hover.value))

    def mouseReleaseEvent(self, event) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._on_click is not None
            and self.rect().contains(event.position().toPoint())
        ):
            self._on_click()
        super().mouseReleaseEvent(event)


def _recent_seven_days(record: dict[str, Any] | None) -> list[bool | None]:
    days_map = (record or {}).get("days")
    if not isinstance(days_map, dict):
        return [None] * 7
    try:
        from yes_nk.tasks import run_history

        today_str = run_history.game_day_key()
        today_date = datetime.strptime(today_str, "%Y-%m-%d").date()
    except Exception:
        today_date = datetime.now().date()
    out: list[bool | None] = []
    for offset in range(6, -1, -1):
        key = (today_date - timedelta(days=offset)).isoformat()
        out.append(bool(days_map[key]) if key in days_map else None)
    return out


def _clock_of(ts: Any) -> str:
    if not isinstance(ts, (int, float)) or ts <= 0:
        return ""
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%H:%M")
    except Exception:
        return ""


def _date_clock_of(ts: Any) -> str:
    if not isinstance(ts, (int, float)) or ts <= 0:
        return ""
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%m-%d %H:%M")
    except Exception:
        return ""


def _task_state_meta(key: str) -> dict[str, Any]:
    try:
        from yes_nk.gui.controller import get_task_ui_meta

        return get_task_ui_meta(key)
    except Exception:
        return {
            "key": key,
            "short_name": key,
            "icon": "sparkles",
            "kind": "plain",
            "frequency": "daily",
            "category": "",
        }


def _default_toggles() -> dict[str, bool]:
    try:
        from yes_nk.gui.controller import DEFAULT_DAILY_TOGGLES

        return dict(DEFAULT_DAILY_TOGGLES)
    except Exception:
        return {}


def _task_done_today(key: str) -> bool:
    try:
        return bool(data.done_today(key))
    except Exception:
        try:
            from yes_nk.tasks import run_history

            return bool(run_history.default_store().done_today(key))
        except Exception:
            return False


def _task_record(key: str) -> dict[str, Any] | None:
    try:
        from yes_nk.tasks import run_history

        return run_history.default_store().get(key)
    except Exception:
        return None


class BoardTile(ClickableCard):
    """任务面板瓷砖：图标 + 短名 + 今日状态 + 7 日健康点阵 + 右上角参数齿轮。"""

    def __init__(
        self,
        key: str,
        meta: dict[str, Any],
        included: bool,
        done: bool,
        record: dict[str, Any] | None,
        on_toggle: Callable[[str, bool], None],
        on_open: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        self.key = key
        self.meta = dict(meta)
        self._included = bool(included)
        self._done = bool(done)
        self._record = dict(record) if isinstance(record, dict) else None
        self._state_sig: tuple[Any, ...] | None = None
        super().__init__(parent, on_click=lambda: self._toggle())
        self._on_toggle = on_toggle
        self._on_open = on_open

        layout = vbox(self, (12, 8, 12, 6), 4)
        top = hbox(None, (0, 0, 0, 0), 4)
        self.tile = IconTile(
            str(meta.get("icon") or "sparkles"),
            28,
            15,
            kind=str(meta.get("kind") or "plain"),
        )
        self.tile.follow_hover(self)
        top.addWidget(self.tile, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        self.mark = StateIcon("done", 15)
        self.mark.setVisible(bool(done))
        top.addWidget(self.mark, 0, Qt.AlignmentFlag.AlignVCenter)
        self.gear = Button(
            "", "flat", "settings", "sm", self, on_click=lambda: self._on_open(self.key)
        )
        self.gear.setFixedSize(24, 24)
        self.gear.setToolTip(t("打开任务参数设置"))
        top.addWidget(self.gear, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(top)

        self.name = Text(str(meta.get("short_name") or key), "h3", elide=True)
        self.name.setToolTip(key)
        layout.addWidget(self.name)

        bottom = hbox(None, (0, 0, 0, 0), 6)
        self.dots = WeekDots()
        bottom.addWidget(self.dots, 0, Qt.AlignmentFlag.AlignVCenter)
        self.state_label = Text("", "muted", elide=True)
        bottom.addWidget(self.state_label, 1, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(bottom)
        layout.addStretch(1)
        self.set_state(self._included, self._done, self._record)

    # ------------------------------------------------------------ state

    @property
    def included(self) -> bool:
        return self._included

    @property
    def done(self) -> bool:
        return self._done

    def set_state(
        self,
        included: bool,
        done: bool,
        record: dict[str, Any] | None = None,
    ) -> None:
        self._included = bool(included)
        self._done = bool(done)
        if record is not None:
            self._record = dict(record)
        days = _recent_seven_days(self._record)
        name_role = "muted" if not self._included else "h3"
        if self._done:
            finished = (self._record or {}).get("finished")
            when = _clock_of(finished)
            state_text = f"今天 {when}" if when else "今日已完成"
            state_role = "ok"
        elif not self._included:
            state_text = "已关闭 · 点击开启"
            state_role = "muted"
        elif self._record:
            finished = self._record.get("finished")
            when = _date_clock_of(finished)
            ok = bool(self._record.get("ok", True))
            state_text = f"上次{'成功' if ok else '失败'} {when}".strip()
            state_role = "muted" if ok else "warn"
        else:
            state_text = "今日未完成"
            state_role = "muted"
        sig = (self._included, self._done, tuple(days), name_role, state_text, state_role)
        if sig == self._state_sig:
            return
        self._state_sig = sig
        self.mark.setVisible(self._done)
        if self._done:
            self.mark.set_state("done")
        self.tile.set_off(not self._included)
        self.name.set_role(name_role)
        self.dots.set_days(list(days))
        self.state_label.set_text(state_text)
        self.state_label.set_role(state_role)
        self.update()

    def _toggle(self) -> None:
        self._on_toggle(self.key, not self._included)

    def edge_colour(self):
        base = super().edge_colour()
        if self._done:
            return mix(base, theme.color("ok"), 0.45)
        return base

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self._done:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = card_body(QRectF(self.rect()))
        corner = float(theme.radius()) - 1
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("ok_soft", 0.82))
        painter.drawRoundedRect(body.adjusted(1, 1, -1, -1), corner, corner)


class ScheduleCard(ClickableCard):
    """首页「定时启动」卡片：显示下一次触发时间 / 自动运行状态与总开关，点击打开日程弹窗。"""

    def __init__(self, parent: QWidget | None = None, controller: Any = None) -> None:
        self._controller = controller
        super().__init__(parent, on_click=self._open)
        layout = vbox(self, (16, 12, 16, 10), 6)
        head = hbox(None, (0, 0, 0, 0), 8)
        tile = IconTile("clock", 28, 15, kind="plain")
        tile.follow_hover(self)
        head.addWidget(tile, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(Text("定时启动", "sub"), 1, Qt.AlignmentFlag.AlignVCenter)
        self.toggle = Toggle(False, self, small=True)
        self.toggle.setToolTip(t("关掉后保存的时段全部停用，不参与自动启动"))
        self.toggle.toggled.connect(self._switched)
        head.addWidget(self.toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(head)

        value_row = hbox(None, (0, 0, 0, 0), 6)
        self.value = Text("关", "big", digits=True)
        self.value.animate_changes()
        self.unit = Text("", "muted", elide=True)
        value_row.addWidget(self.value, 0, Qt.AlignmentFlag.AlignBottom)
        value_row.addWidget(self.unit, 1, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(value_row)

        self.foot = Text("", "muted", elide=True)
        layout.addWidget(self.foot)
        layout.addStretch(1)
        self.refresh()

    def refresh(self) -> None:
        try:
            plan = schedule_ui.settings()
            clock, day = schedule_ui.next_text(current=plan)
            problem_text = schedule_ui.problem
        except Exception:
            plan = None
            clock, day, problem_text = "", "", ""
        enabled = bool(getattr(plan, "enabled", False))
        self.toggle.set_checked_quietly(enabled)
        count = len(plan.active_slots()) if plan is not None else 0
        if not enabled:
            state = getattr(self._controller, "state", None) if self._controller is not None else None
            if bool(getattr(state, "autorun_enabled", False)):
                self.value.set_text("自动")
                self.unit.set_text("打开即跑")
                self.foot.set_text(t("定时启动未开启 · 点这里设定定时"))
                self.foot.set_role("muted")
                return
            self.value.set_text("关")
            self.unit.set_text("")
            self.foot.set_text(t("点这里设定几点自动跑"))
            self.foot.set_role("muted")
            return
        if not clock:
            self.value.set_text("—")
            self.unit.set_text("")
            self.foot.set_text(t("没有开着的时段，点这里设定"))
            self.foot.set_role("muted")
            return
        self.value.set_text(clock)
        self.unit.set_text(day)
        self.foot.set_text(tf("{n} 个时段，点这里设定", n=count))
        if problem_text:
            self.foot.set_text(problem_text)
            self.foot.set_role("warn")
        else:
            self.foot.set_role("muted")

    def _switched(self, on: bool) -> None:
        why = ""
        try:
            why = schedule_ui.set_enabled(bool(on))
        except Exception as exc:
            why = str(exc)
        if why:
            self.toggle.set_checked_quietly(not on)
            self.foot.set_text(why)
            self.foot.set_role("warn")
            return
        self.refresh()

    def _open(self) -> None:
        try:
            dialog = schedule_ui.ScheduleDialog(self.window())
            dialog.exec()
        except Exception:
            pass
        self.refresh()


class GameSizeCard(Card):
    """首页「游戏窗口大小」卡片：实时检测 NIKKE 客户区并一键校准 16:9。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.live_size: tuple[int, int] | None = None
        self._message = ""
        self._message_at = 0.0
        self._live_at = 0.0
        self._live_probe_key: Any = None

        column = vbox(self, (16, 12, 16, 12), 8)
        top = hbox(None, (0, 0, 0, 0), 10)
        top.addWidget(IconTile("monitor", 30, 16), 0, Qt.AlignmentFlag.AlignTop)
        texts = vbox(None, (0, 0, 0, 0), 2)
        head_row = hbox(None, (0, 0, 0, 0), 6)
        head_row.addWidget(Text("游戏窗口大小", "h3"), 1)
        self.state_icon = StateIcon("off", 15)
        head_row.addWidget(self.state_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        texts.addLayout(head_row)
        self.status = Text("", "muted", wrap=True)
        texts.addWidget(self.status)
        top.addLayout(texts, 1)
        column.addLayout(top)

        row = hbox(None, (0, 0, 0, 0), 8)
        self.hint = Text("", "muted", elide=True)
        row.addWidget(self.hint, 1, Qt.AlignmentFlag.AlignVCenter)
        self.calibrate_button = Button(
            "一键校准 16:9", "secondary", "maximize-2", "sm", on_click=self.calibrate
        )
        row.addWidget(self.calibrate_button, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(row)
        self.refresh()

    def _probe_window(self) -> tuple[int, int, int] | None:
        try:
            from yes_nk.utils.window_1080p import find_nikke_hwnd, get_window_client_size

            hwnd = int(find_nikke_hwnd())
            if hwnd <= 0:
                return None
            size = get_window_client_size(hwnd)
            if not size or size[0] <= 0 or size[1] <= 0:
                return None
            return hwnd, int(size[0]), int(size[1])
        except Exception:
            return None

    def refresh(self) -> None:
        if self._message and time.monotonic() - self._message_at < MESSAGE_SECONDS:
            return
        self._message = ""
        now = time.monotonic()
        probe_key = getattr(self._probe_window, "__func__", None) or self._probe_window
        # 未检测到窗口（live_size is None）时 5 秒节流，避免空闲首页每秒调 find_nikke_hwnd；
        # 探测函数被切换（测试替身/热替换）时立即重新探测。
        if (
            self.live_size is None
            and probe_key is self._live_probe_key
            and now - self._live_at < 5.0
        ):
            return
        self._live_at = now
        self._live_probe_key = probe_key
        self._refresh_live()

    def _refresh_live(self) -> None:
        probed = self._probe_window()
        if probed is None:
            self.live_size = None
            self.status.set_text(t("未运行 · 未检测到 NIKKE 窗口"))
            self.status.set_role("muted")
            self.state_icon.set_state("off")
            self.hint.set_text(t("启动游戏后可一键校准"))
            return
        _hwnd, width, height = probed
        self.live_size = (width, height)
        ratio = width / float(max(1, height))
        valid = abs(ratio - 16.0 / 9.0) <= GAME_RATIO_TOLERANCE
        if valid:
            self.status.set_text(tf("当前 {w}×{h}（16:9 正常）", w=width, h=height))
            self.status.set_role("ok")
            self.state_icon.set_state("done")
            self.hint.set_text(t("比例正常"))
        else:
            self.status.set_text(tf("当前 {w}×{h}（非 16:9 告警）", w=width, h=height))
            self.status.set_role("warn")
            self.state_icon.set_state("warn")
            self.hint.set_text(t("比例异常，建议立即校准"))

    def set_status(self, text: str) -> None:
        self._message = str(text or "")
        self._message_at = time.monotonic()
        self.status.set_text(self._message)

    def calibrate(self) -> bool:
        probed = self._probe_window()
        if probed is None:
            self.live_size = None
            self.set_status(t("未检测到 NIKKE 窗口，请先启动游戏后再校准"))
            self.state_icon.set_state("off")
            self.hint.set_text(t("未找到游戏窗口"))
            return False
        hwnd, width, height = probed
        if height >= 1080:
            target = (1920, 1080)
        elif height >= 900:
            target = (1600, 900)
        else:
            target = (1280, 720)
        try:
            from yes_nk.utils.window_1080p import resize_client_to_16_9

            ok = bool(resize_client_to_16_9(hwnd, target_width=target[0], target_height=target[1]))
        except Exception:
            ok = False
        if ok:
            self.live_size = target
            self._message = ""
            self._refresh_live()
            self.set_status(tf("已校准为 {w}×{h}", w=target[0], h=target[1]))
            return True
        self._message = ""
        self._refresh_live()
        self.set_status(t("校准失败（游戏可能为独占全屏或拒绝调整），请切回窗口化后重试"))
        return False


class StatCard(ClickableCard):
    """可选统计卡（保留给扩展使用）。"""

    def __init__(
        self,
        icon_name: str,
        label: str,
        kind: str = "plain",
        on_click: Callable[[], Any] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, on_click=on_click)
        layout = vbox(self, (16, 12, 16, 12), 6)
        head = hbox(None, (0, 0, 0, 0), 8)
        tile = IconTile(icon_name, 28, 16, kind=kind)
        tile.follow_hover(self)
        head.addWidget(tile)
        head.addWidget(Text(label, "sub"), 1)
        layout.addLayout(head)
        self.value = Text("", "big", digits=True)
        self.value.animate_changes()
        layout.addWidget(self.value)
        self.foot = Text("", "muted", elide=True)
        layout.addWidget(self.foot)

    def set(self, value: str, foot: str = "") -> None:
        self.value.set_text(value)
        self.foot.set_text(foot)


# ---------------------------------------------------------------- running widgets


class LiveView(QWidget):
    """运行时画面缩略图：优先显示桌面分身 LIVE_FILE（250ms 轮询），否则本机任务帧或占位插画。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._image: QImage | None = None
        self._pixmap: QPixmap | None = None
        self._scaled: tuple[tuple[Any, ...], QPixmap] | None = None
        self._placeholder = "正在准备游戏画面…"
        self._remote_path: Path | None = None
        self._remote_stamp: float | None = None
        self._remote_active = False
        self._tag = "实时画面"
        self.setMinimumHeight(186)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._remote_timer = QTimer(self)
        self._remote_timer.setInterval(250)
        self._remote_timer.timeout.connect(self._load_remote)
        self._local_timer = QTimer(self)
        self._local_timer.setInterval(500)
        self._local_timer.timeout.connect(self._load_local)
        theme.on_theme_changed(self, self.update)

    # ------------------------------------------------------------ data

    def has_frame(self) -> bool:
        return self._image is not None and not self._image.isNull()

    def set_image(self, image: QImage | None) -> None:
        if image is None or image.isNull():
            self._image = None
            self._pixmap = None
        else:
            self._image = image
            self._pixmap = QPixmap.fromImage(image)
        self._scaled = None
        self.update()

    def set_frame(self, image: QImage | None) -> None:
        self.set_image(image)

    def show_frame(self, image: QImage | None) -> None:
        self.set_image(image)

    def set_placeholder(self, text: str) -> None:
        self._placeholder = str(text or "") or "正在准备游戏画面…"
        self.update()

    def set_remote(self, path: Any) -> None:
        if path is None:
            # 幂等：HomePage 每秒 refresh 都会调用 set_remote(None)，模式未变时
            # 不清空画面、不重启本地定时器，避免本地预览每秒闪烁一次占位图。
            if not self._remote_active and self._remote_path is None:
                return
            self._remote_active = False
            self._remote_timer.stop()
            self._remote_path = None
            self._remote_stamp = None
            self._tag = "实时画面"
            self.set_image(None)
            # 分身进程内不再启动 500ms 本地预览（游戏就在分身桌面旁，重复绘制只会
            # 白耗 CPU 与 RDP 编码带宽）。
            if (
                self.isVisible()
                and not self._local_timer.isActive()
                and not _in_desktop_clone()
            ):
                self._local_timer.start()
            self.update()
            return
        target = Path(path)
        if self._remote_active and self._remote_path == target:
            # 幂等：路径未变时不重置 _remote_stamp、不重复同步解码 JPEG。
            return
        self._remote_active = True
        self._remote_path = target
        self._tag = "桌面分身画面"
        self._remote_stamp = None
        self._local_timer.stop()
        if not self._remote_timer.isActive():
            self._remote_timer.start()
        self._load_remote()

    def _hidden_or_minimised(self) -> bool:
        if not self.isVisible():
            return True
        win = self.window()
        return win is not None and win.isMinimized()

    def _load_remote(self) -> None:
        path = self._remote_path
        if path is None or self._hidden_or_minimised():
            return
        try:
            stamp = path.stat().st_mtime
        except OSError:
            return
        if stamp == self._remote_stamp:
            return
        image = QImage(str(path))
        if not image.isNull():
            self._remote_stamp = stamp
            self.set_image(image)

    def _load_local(self) -> None:
        if _in_desktop_clone():
            # 分身进程内禁用本地预览：每 500ms 拷贝整帧 1080p BGR 并转 QImage 重绘
            # 在分身桌面里毫无意义（游戏本身就画在分身桌面上）。
            self._local_timer.stop()
            return
        if self._remote_path is not None or self._hidden_or_minimised():
            return
        try:
            from yes_nk.gui.live_screenshot import _recent_executor_frame

            frame = _recent_executor_frame(0.6)
            if frame is None:
                return
            height, width = frame.shape[:2]
            if width <= 0 or height <= 0:
                return
            image = QImage(
                frame.data,
                width,
                height,
                int(frame.strides[0]),
                QImage.Format.Format_BGR888,
            ).copy()
            if not image.isNull():
                self.set_image(image)
        except Exception:
            return

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._remote_path is not None:
            if not self._remote_timer.isActive():
                self._remote_timer.start()
        elif _in_desktop_clone():
            # 分身内停用 _local_timer；主桌面看分身画面的 _remote_timer 不受影响。
            self._local_timer.stop()
        elif not self._local_timer.isActive():
            self._local_timer.start()

    def hideEvent(self, event) -> None:
        self._remote_timer.stop()
        self._local_timer.stop()
        super().hideEvent(event)

    # ------------------------------------------------------------ paint

    def _fitted_pixmap(self, width: float, height: float, ratio: float) -> QPixmap | None:
        """按 (pixmap.cacheKey, 目标尺寸, dpr) 缓存预缩放的 QPixmap，避免每次 repaint 重新 Smooth 缩放。"""
        pixmap = self._pixmap
        if pixmap is None or pixmap.isNull() or width <= 0 or height <= 0:
            return None
        size = pixmap.size().scaled(
            QSize(max(1, round(width)), max(1, round(height))),
            Qt.AspectRatioMode.KeepAspectRatio,
        )
        key = (pixmap.cacheKey(), size.width(), size.height(), ratio)
        cached = self._scaled
        if cached is not None and cached[0] == key:
            return cached[1]
        scaled = pixmap.scaled(
            max(1, round(size.width() * ratio)),
            max(1, round(size.height() * ratio)),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(ratio)
        self._scaled = (key, scaled)
        return scaled

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect())
        corner = float(theme.size("corner_small")) + 4
        path = QPainterPath()
        path.addRoundedRect(rect, corner, corner)
        painter.fillPath(path, theme.color("shot"))
        if self._pixmap is not None and not self._pixmap.isNull():
            painter.save()
            painter.setClipPath(path)
            target = rect.adjusted(2, 2, -2, -2)
            dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
            scaled = self._fitted_pixmap(target.width(), target.height(), dpr)
            if scaled is not None and not scaled.isNull():
                w = scaled.width() / dpr
                h = scaled.height() / dpr
                at = QPointF(
                    target.x() + (target.width() - w) / 2.0,
                    target.y() + (target.height() - h) / 2.0,
                )
                # 已是 1:1 预缩放位图，关闭平滑重采样直接贴图。
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                painter.drawPixmap(at, scaled)
            painter.restore()
        else:
            centre_icon = 38.0
            icon_rect = QRectF(
                rect.center().x() - centre_icon / 2,
                rect.center().y() - centre_icon * 0.9,
                centre_icon,
                centre_icon,
            )
            icons.paint(
                painter,
                icon_rect,
                "monitor",
                theme.color("on_primary", 0.45),
                1.9,
            )
            font = QFont(self.font())
            font.setPixelSize(12)
            font.setBold(False)
            painter.setFont(font)
            painter.setPen(theme.color("on_primary", 0.62))
            painter.drawText(
                QRectF(12, rect.center().y() + centre_icon * 0.35, rect.width() - 24, 24),
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
                self._placeholder,
            )

        tag_font = QFont(self.font())
        tag_font.setPixelSize(10)
        tag_font.setBold(False)
        metrics = QFontMetrics(tag_font)
        tag_w = metrics.horizontalAdvance(self._tag) + 16
        tag_rect = QRectF(10, 10, tag_w, 20)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("shot", 0.72))
        painter.drawRoundedRect(tag_rect, 6, 6)
        painter.setFont(tag_font)
        painter.setPen(theme.color("on_primary", 0.88))
        painter.drawText(tag_rect, Qt.AlignmentFlag.AlignCenter, self._tag)


class RunRow(QWidget):
    """执行时间线单行：状态图标 + 任务名 + 说明 + 耗时；运行中高亮。"""

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = "wait"
        self._sig: tuple[Any, ...] | None = None
        layout = hbox(self, (8, 6, 8, 6), 10)
        self.icon = StateIcon("wait", 17)
        layout.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        texts = vbox(None, (0, 0, 0, 0), 1)
        self.name = Text(name, "h3", elide=True)
        self.note = Text("", "muted", wrap=True)
        self.note.hide()
        texts.addWidget(self.name)
        texts.addWidget(self.note)
        layout.addLayout(texts, 1)
        self.time = Text("", "muted")
        layout.addWidget(self.time, 0, Qt.AlignmentFlag.AlignTop)

    def set(self, state: str, note: str, time_text: str) -> None:
        sig = (state, note, time_text)
        if sig == self._sig:
            return
        self._sig = sig
        if state != self._state:
            self._state = state
            self.update()
        self.icon.set_state(state)
        self.name.set_role("muted" if state == "wait" else "h3")
        self.note.set_text(note)
        self.note.setVisible(bool(note))
        self.note.set_role("bad" if state == "fail" else "muted")
        self.time.set_text(time_text)

    def paintEvent(self, _event) -> None:
        if self._state != "run":
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("row_on"))
        painter.drawRoundedRect(QRectF(self.rect()), theme.corner(5), theme.corner(5))


class Timeline(Card):
    """执行时间线卡片：支持内嵌可滚动区域，自动高亮当前执行行。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        title: str = "执行时间线",
        scroll_height: int | None = None,
    ) -> None:
        super().__init__(parent)
        self._keys: list[str] = []
        self._rows: dict[str, RunRow] = {}
        outer = vbox(self, (14, 10, 14, 10), 6)

        head = hbox(None, (0, 0, 0, 0), 8)
        self.title_label = Text(title, "h3", elide=True)
        head.addWidget(self.title_label, 1)
        self.count_label = Text("", "muted")
        head.addWidget(self.count_label, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addLayout(head)

        self._body = QWidget(self)
        self._body.setObjectName("timelineBody")
        self.layout_ = vbox(self._body, (0, 0, 4, 0), 0)
        self._empty = Text("暂无执行记录", "muted")
        self.layout_.addWidget(self._empty)
        if scroll_height:
            self.scroll: QScrollArea | None = QScrollArea(self)
            self.scroll.setWidgetResizable(True)
            self.scroll.setFrameShape(QFrame.Shape.NoFrame)
            self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self.scroll.setFixedHeight(int(scroll_height))
            self.scroll.setWidget(self._body)
            self._apply_scroll_style()
            theme.on_theme_changed(self, self._apply_scroll_style)
            outer.addWidget(self.scroll, 1)
        else:
            self.scroll = None
            outer.addWidget(self._body, 1)
        self._update_count()

    def _apply_scroll_style(self) -> None:
        if self.scroll is None:
            return
        tk = theme.tokens()
        self.scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QWidget#timelineBody { background: transparent; }"
            "QScrollBar:vertical { background: transparent; width: 6px; margin: 0px; }"
            f"QScrollBar::handle:vertical {{ background: {tk['line2']}; border-radius: 3px;"
            " min-height: 24px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
        )

    def has_rows(self) -> bool:
        return bool(self._keys)

    def row_count(self) -> int:
        return len(self._keys)

    def set_rows(self, rows: list[dict[str, Any]], now: float | None = None) -> None:
        rows = [row for row in (rows or []) if isinstance(row, dict)]
        keys = [str(row.get("key") or row.get("name") or index) for index, row in enumerate(rows)]
        if keys != self._keys:
            clear_layout(self.layout_)
            self._rows = {}
            if not rows:
                self._empty = Text("暂无执行记录", "muted")
                self.layout_.addWidget(self._empty)
            else:
                self._empty = None  # type: ignore[assignment]
            for index, row in enumerate(rows):
                if index:
                    self.layout_.addWidget(Separator())
                widget = RunRow(str(row.get("name") or row.get("key") or ""))
                self._rows[keys[index]] = widget
                self.layout_.addWidget(widget)
            self._keys = keys
            self._update_count()
        now_ts = time.time() if now is None else float(now)
        for index, row in enumerate(rows):
            widget = self._rows.get(keys[index])
            if widget is None:
                continue
            state = _normalise_state(row.get("state"))
            started = row.get("started")
            if state == "run" and started:
                time_text = fmt_clock(now_ts - float(started))
            elif row.get("duration") is not None:
                try:
                    time_text = fmt_clock(float(row["duration"]))
                except (TypeError, ValueError):
                    time_text = ""
            else:
                time_text = ""
            widget.set(state, str(row.get("note") or ""), time_text)

    def _update_count(self) -> None:
        self.count_label.set_text(tf("{n} 项", n=len(self._keys)) if self._keys else "")


class ReportBanner(Alert):
    """战报结算横幅：失败时醒目展示数量与快捷入口；全部成功时庆祝。"""

    def __init__(
        self,
        on_report: Callable[[], Any],
        on_problem: Callable[[], Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("ok", parent)
        row = hbox(self, (14, 10, 12, 10), 10)
        self.icon = StateIcon("done", 18)
        row.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        self.message_label = Text("", "sub", wrap=True)
        row.addWidget(self.message_label, 1, Qt.AlignmentFlag.AlignVCenter)
        self.report_button = Button(
            "查看今日报表", "secondary", "file-text", "sm", on_click=on_report
        )
        self.problem_button = Button(
            "一键问题回报", "secondary", "bug", "sm", on_click=on_problem
        )
        row.addWidget(self.report_button, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.problem_button, 0, Qt.AlignmentFlag.AlignVCenter)

    def set_result(self, failures: int, total: int, ended: str = "") -> None:
        if failures > 0 or ended in ("failed", "error"):
            tone = "bad"
            self.icon.set_state("fail")
            message = tf(
                "本次有 {n} 项失败（共 {total} 项），可查看今日报表定位原因或一键回报问题。",
                n=max(1, int(failures)) if failures else 1,
                total=max(1, int(total)),
            )
            self.problem_button.show()
        else:
            tone = "ok"
            self.icon.set_state("done")
            message = "本次日常全部完成，没有失败项，干得漂亮！"
            self.problem_button.hide()
        set_prop(self, "alert", tone)
        self.message_label.set_role("bad" if tone == "bad" else "ok")
        self.message_label.set_text(message)
        self.report_button.show()


# ---------------------------------------------------------------- HomePage


class HomePage(Page):
    """三态首页：日常仪表盘 / 运行时驾驶舱 / 战报结算台。"""

    interval = 1000

    def __init__(
        self,
        open_task: Callable[..., Any] | None = None,
        navigate: Callable[[str], Any] | None = None,
        controller: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("shellHome", "今天", "", parent)
        self._open_task = open_task or (lambda *_args: None)
        self._navigate = navigate or (lambda _key: None)
        if controller is None:
            try:
                from yes_nk.gui.controller import DesktopClientController

                controller = DesktopClientController()
            except Exception:
                controller = None
        self.controller = controller

        self._mode = "idle"
        self._summary: dict[str, Any] | None = None
        self._last_summary: dict[str, Any] | None = None
        self._summary_label: str | None = None
        self._crashed_report: dict[str, Any] | None = None
        self._active_report: dict[str, Any] | None = None
        self._active_task: Any = None
        self._was_active = False
        self._logs: deque[tuple[str, str]] = deque(maxlen=MAX_LOGS)
        self._last_log = ""
        self._tile_keys: list[str] = []
        self._tiles: dict[str, BoardTile] = {}
        self._idle_sub = ""
        self._summary_switch_labels: tuple[str, ...] = ()
        self._saved_reports: dict[str, dict[str, Any]] = {}
        self._shown_summary_key: Any = None
        self._fps_checked_at = 0.0
        self._last_action_message = ""

        self.home_button = self.add_action(
            Button("回到日常面板", "primary", "house", on_click=self.leave_summary)
        )
        self.home_button.hide()

        self._stack_host = QWidget(self.view)
        host_layout = QGridLayout(self._stack_host)
        host_layout.setContentsMargins(0, 0, 0, 0)
        host_layout.setSpacing(0)
        self.stack = QStackedWidget(self._stack_host)
        host_layout.addWidget(self.stack, 0, 0)
        self.body.addWidget(self._stack_host, 1)
        self.idle = QWidget(self.stack)
        self.running = QWidget(self.stack)
        self.summary = QWidget(self.stack)
        self.stack.addWidget(self.idle)
        self.stack.addWidget(self.running)
        self.stack.addWidget(self.summary)
        self.idle_view = self.idle
        self.running_view = self.running
        self.summary_view = self.summary
        self._build_idle()
        self._build_running()
        self._build_summary()
        self.live = self.live_view
        self.timeline = self.run_timeline
        self.fps_notice = self.fps_banner
        self.player_call = self.player_call_banner
        self.crashed_report_banner = self.crashed_banner
        self._apply_view_header()
        self.refresh()

    # ================================================================ idle

    def _build_idle(self) -> None:
        layout = vbox(self.idle, (0, 0, 0, 0), 14)

        self.banners = QWidget(self.idle)
        banners_col = vbox(self.banners, (0, 0, 0, 0), 8)
        self._build_crashed_banner(banners_col)
        self.fps_banner: Any = None
        fps_mod = _lazy("yes_nk.gui.shell.fps_notice")
        if fps_mod is not None and hasattr(fps_mod, "FpsBanner"):
            try:
                self.fps_banner = fps_mod.FpsBanner(
                    on_navigate=lambda key: self._navigate(key),
                    parent=self.banners,
                )
                banners_col.addWidget(self.fps_banner)
            except Exception:
                self.fps_banner = None
        self.player_call_banner: Any = None
        call_mod = _lazy("yes_nk.gui.shell.player_call_card")
        if call_mod is not None and hasattr(call_mod, "PlayerCallBanner"):
            try:
                self.player_call_banner = call_mod.PlayerCallBanner(
                    parent=self.banners
                )
                banners_col.addWidget(self.player_call_banner)
            except Exception:
                self.player_call_banner = None
        layout.addWidget(self.banners)

        # ---- Hero
        self.hero = Card(self.idle)
        hero = hbox(self.hero, (22, 18, 22, 18), 20)
        self.ring = ProgressRing(118, 11, self.hero)
        hero.addWidget(self.ring, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = vbox(None, (0, 0, 0, 0), 4)
        texts.addStretch(1)
        self.hero_eyebrow = Text("今日日常", "eyebrow")
        texts.addWidget(self.hero_eyebrow)
        self.hero_title = Text("", "huge", wrap=True)
        texts.addWidget(self.hero_title)
        self.hero_sub = Text("", "sub", wrap=True)
        texts.addWidget(self.hero_sub)
        pill_row = hbox(None, (0, 6, 0, 0), 8)
        self.eta_pill = pill("")
        pill_row.addWidget(self.eta_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self.report_button = Button(
            "看今日报表",
            "ghost",
            "list-checks",
            "sm",
            on_click=lambda: self._navigate("report"),
        )
        pill_row.addWidget(self.report_button, 0, Qt.AlignmentFlag.AlignVCenter)
        pill_row.addStretch(1)
        texts.addLayout(pill_row)
        texts.addStretch(1)
        hero.addLayout(texts, 1)

        buttons = vbox(None, (0, 0, 0, 0), 8)
        buttons.addStretch(1)
        self.resume_summary_button = Button(
            "返回上次战报",
            "ghost",
            "history",
            "sm",
            on_click=self._resume_summary,
        )
        self.resume_summary_button.hide()
        buttons.addWidget(
            self.resume_summary_button, 0, Qt.AlignmentFlag.AlignHCenter
        )
        self.start_daily_button = self.start_all = Button(
            "一键完成日常",
            "primary",
            "play",
            "lg",
            on_click=self._on_start_daily,
        )
        buttons.addWidget(self.start_daily_button, 0, Qt.AlignmentFlag.AlignHCenter)
        self.start_clone_button = Button(
            "在桌面分身跑",
            "secondary",
            "monitor",
            "lg",
            on_click=self._on_start_in_clone,
        )
        self.start_clone_button.setToolTip(
            t("纯后台执行：游戏在独立分身窗口里跑，缩小也照跑；主桌面鼠标键盘照常使用")
        )
        buttons.addWidget(self.start_clone_button, 0, Qt.AlignmentFlag.AlignHCenter)
        buttons.addStretch(1)
        hero.addLayout(buttons)
        layout.addWidget(self.hero)

        # ---- 2 卡工具行
        utility_box, utility_grid = grid_container(
            268, spacing=12, max_columns=2, row_height=128
        )
        self.schedule_card = ScheduleCard(utility_box, controller=self.controller)
        self.game_size_card = GameSizeCard(utility_box)
        utility_grid.addWidget(self.schedule_card)
        utility_grid.addWidget(self.game_size_card)
        self.utility_box = utility_box
        layout.addWidget(utility_box)

        # ---- 今日日常
        head = hbox(None, (0, 4, 0, 0), 12)
        head.addWidget(Text("今日日常", "h2"))
        self.today_count_label = Text("", "muted")
        head.addWidget(self.today_count_label, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        for state, label in (
            ("done", "已完成"),
            ("wait", "未完成"),
            ("off", "已关闭"),
        ):
            head.addWidget(StateIcon(state, 13), 0, Qt.AlignmentFlag.AlignVCenter)
            head.addWidget(Text(label, "muted"), 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(head)
        self.tiles_box, self.tiles_grid = grid_container(
            176, spacing=10, max_columns=4, row_height=104
        )
        layout.addWidget(self.tiles_box)

        # ---- 本周与限时活动
        self.week_head = QWidget(self.idle)
        week_head_row = hbox(self.week_head, (0, 4, 0, 0), 12)
        week_head_row.addWidget(Text("本周与限时活动", "h2"))
        self.week_count_label = Text("", "muted")
        week_head_row.addWidget(self.week_count_label, 0, Qt.AlignmentFlag.AlignVCenter)
        week_head_row.addStretch(1)
        layout.addWidget(self.week_head)
        self.week_box, self.week_grid = grid_container(
            176, spacing=10, max_columns=4, row_height=104
        )
        layout.addWidget(self.week_box)
        layout.addStretch(1)

    def _build_crashed_banner(self, banners_col) -> None:
        self.crashed_banner = Alert("warn", self.banners)
        row = hbox(self.crashed_banner, (14, 10, 10, 10), 10)
        row.addWidget(StateIcon("warn", 18), 0, Qt.AlignmentFlag.AlignTop)
        self.crashed_text = Text("", "sub", wrap=True)
        row.addWidget(self.crashed_text, 1, Qt.AlignmentFlag.AlignVCenter)
        self.crashed_view_button = Button(
            "查看战报", "secondary", "file-text", "sm", on_click=self._open_crashed_report
        )
        row.addWidget(self.crashed_view_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.crashed_dismiss_button = Button(
            "忽略", "flat", "x", "sm", on_click=self._dismiss_crashed
        )
        row.addWidget(self.crashed_dismiss_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.crashed_banner.hide()
        banners_col.addWidget(self.crashed_banner)

    @property
    def tiles(self) -> dict[str, "BoardTile"]:
        return self._tiles

    @property
    def board_tiles(self) -> dict[str, "BoardTile"]:
        return self._tiles

    # ------------------------------------------------------------ idle refresh

    def _toggles(self) -> dict[str, bool]:
        state = getattr(self.controller, "state", None)
        toggles = getattr(state, "daily_toggles", None)
        defaults = _default_toggles()
        if not isinstance(toggles, dict):
            toggles = defaults
            if state is not None:
                try:
                    state.daily_toggles = toggles
                except Exception:
                    pass
        if not toggles:
            return dict(defaults)
        merged = dict(defaults)
        for key, value in toggles.items():
            if key in merged:
                merged[key] = bool(value)
            else:
                merged.setdefault(key, bool(value))
        return merged

    def _today_title(self) -> str:
        now = datetime.now()
        return tf(
            "{m}月{d}日 周{weekday}",
            m=now.month,
            d=now.day,
            weekday=WEEKDAYS[now.weekday()],
        )

    def _refresh_idle(self) -> None:
        self.set_eyebrow("")
        self.set_title("今天")
        sub = tf("{today} · NIKKE 每日 04:00 重置（UTC+8）", today=self._today_title())
        if self._last_action_message:
            sub = f"{sub} · {self._last_action_message}"
        self._idle_sub = sub
        self.set_sub(sub)
        self.hero_eyebrow.set_text(
            tf("{today} · 今日日常", today=self._today_title())
        )

        try:
            self.schedule_card.refresh()
        except Exception:
            pass
        try:
            self.game_size_card.refresh()
        except Exception:
            pass
        self._refresh_fps_banner()

        toggles = self._toggles()
        entries: list[tuple[str, dict[str, Any], bool, bool, dict[str, Any] | None]] = []
        for key, included in toggles.items():
            meta = _task_state_meta(key)
            done = _task_done_today(key)
            record = _task_record(key)
            entries.append((key, meta, bool(included), done, record))
        keys = [entry[0] for entry in entries]
        if keys != self._tile_keys:
            for tile in self._tiles.values():
                tile.setParent(None)
                tile.deleteLater()
            self._tiles = {}
            for key, meta, included, done, record in entries:
                tile = BoardTile(
                    key,
                    meta,
                    included,
                    done,
                    record,
                    on_toggle=self._set_included,
                    on_open=self._open_task_settings,
                    parent=self.tiles_box,
                )
                daily = str(meta.get("frequency") or "daily") not in ("weekly", "event")
                if daily:
                    self.tiles_grid.addWidget(tile)
                else:
                    self.week_grid.addWidget(tile)
                self._tiles[key] = tile
            self._tile_keys = keys

        enabled = [entry for entry in entries if entry[2]]
        done_count = sum(1 for entry in enabled if entry[3])
        remaining = [entry for entry in enabled if not entry[3]]
        daily_total = sum(
            1 for entry in entries if str(entry[1].get("frequency") or "daily") not in ("weekly", "event")
        )
        week_total = len(entries) - daily_total
        self.today_count_label.set_text(
            tf("已开启 {n} / {total}", n=sum(1 for e in entries if e[2] and str(e[1].get("frequency") or "daily") not in ("weekly", "event")), total=daily_total)
        )
        self.week_count_label.set_text(
            tf("已开启 {n} / {total}", n=sum(1 for e in entries if e[2] and str(e[1].get("frequency") or "daily") in ("weekly", "event")), total=week_total)
        )
        self.week_head.setVisible(week_total > 0)
        self.week_box.setVisible(week_total > 0)

        for key, _meta, included, done, record in entries:
            tile = self._tiles.get(key)
            if tile is not None:
                tile.set_state(included, done, record)

        self.ring.set_progress(done_count, len(enabled))
        if not enabled:
            self.hero_title.set_text("还没有开启日常任务")
            self.hero_sub.set_text("到「任务设定」勾选要自动执行的项目，再回来一键完成日常")
            set_pill(self.eta_pill, "")
        elif remaining:
            self.hero_title.set_text(tf("还剩 {n} 项", n=len(remaining)))
            estimate = self._estimate_seconds([entry[0] for entry in remaining])
            set_pill(
                self.eta_pill,
                tf("预计约 {time}", time=fmt_minutes(estimate)) if estimate > 0 else "",
                "run" if estimate > 0 else None,
            )
            self.hero_sub.set_text(
                tf(
                    "今日已完成 {done} / {total} 项，合理分配挂机时间即可",
                    done=done_count,
                    total=len(enabled),
                )
            )
        else:
            self.hero_title.set_text("今天的日常都做完了")
            self.hero_sub.set_text(f"共完成 {done_count} 项 · 每日 04:00 重置后可再来一轮")
            set_pill(self.eta_pill, "")

        busy = False
        try:
            busy = bool(data.busy())
        except Exception:
            busy = False
        clone_busy = False
        try:
            clone_busy = bool(clone_flow.busy_in_clone())
        except Exception:
            clone_busy = False
        self.start_daily_button.setEnabled(not busy and not clone_busy)
        self.start_clone_button.setEnabled(not busy and not clone_busy)
        if busy or clone_busy:
            self.hero_sub.set_text("已有任务正在运行，可在运行时驾驶舱查看进度或停止")

        self.resume_summary_button.setVisible(
            self._mode == "idle" and self._last_summary is not None
        )

    def _refresh_fps_banner(self) -> None:
        banner = self.fps_banner
        if banner is None:
            return
        now = time.monotonic()
        if now - self._fps_checked_at < 10.0:
            return
        self._fps_checked_at = now
        try:
            banner.detect_and_update(auto_detect=True)
        except Exception:
            pass

    def _estimate_seconds(self, keys: list[str]) -> float:
        total = 0.0
        for key in keys:
            record = _task_record(key)
            duration = (record or {}).get("duration")
            if isinstance(duration, (int, float)) and duration > 0:
                total += float(duration)
            else:
                total += DEFAULT_TASK_SECONDS
        return total

    def _set_included(self, key: str, on: bool) -> None:
        toggles = self._toggles()
        toggles[key] = bool(on)
        state = getattr(self.controller, "state", None)
        if state is not None:
            try:
                state.daily_toggles = toggles
            except Exception:
                pass
        try:
            data.sync_toggles_to_daily_task({key: bool(on)})
        except Exception:
            pass
        save = getattr(self.controller, "save_state", None)
        if callable(save):
            try:
                save()
            except Exception:
                pass
        self._refresh_idle()

    def _open_task_settings(self, key: str) -> None:
        try:
            self._open_task("tasks", key)
        except TypeError:
            try:
                self._open_task(key)
            except Exception:
                pass
        except Exception:
            pass

    # ------------------------------------------------------------ start actions

    def _items_for_confirm(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        metadata: dict[str, dict[str, Any]] = {}
        try:
            from yes_nk.gui.controller import TASK_UI_META

            metadata = TASK_UI_META
        except Exception:
            metadata = {}
        toggles = self._toggles()
        for key, included in toggles.items():
            meta = _task_state_meta(key)
            record = _task_record(key) or {}
            duration = record.get("duration")
            if not isinstance(duration, (int, float)) or duration <= 0:
                duration = DEFAULT_TASK_SECONDS
            done = _task_done_today(key)
            items.append(
                {
                    "key": key,
                    "name": key,
                    "short": str(meta.get("short_name") or key),
                    "category": str((metadata.get(key) or {}).get("category") or ""),
                    "icon": str(meta.get("icon") or "sparkles"),
                    "kind": str(meta.get("kind") or "plain"),
                    "included": bool(included),
                    "done": bool(done),
                    "done_text": "今日已完成" if done else "",
                    "duration": float(duration),
                }
            )
        return items

    def _open_confirm(self, in_clone: bool) -> None:
        items = self._items_for_confirm()
        eta = self._estimate_seconds([item["key"] for item in items if item["included"]])
        module = _lazy("yes_nk.gui.shell.run_confirm")
        if module is None or not hasattr(module, "RunConfirm"):
            self._start_run(
                "incomplete" if in_clone else "incomplete",
                in_clone=in_clone,
            )
            return
        try:
            has_left = any(item.get("included") and not item.get("done") for item in items)
            mode = "incomplete" if has_left else "all"
            dialog = module.RunConfirm(
                self.window(),
                items,
                mode=mode,
                in_clone=in_clone,
                eta_seconds=eta,
                on_confirm=self._confirmed_run,
                on_cancel=lambda: self.refresh(),
            )
            dialog.exec()
        except Exception as exc:
            self._record_action_message(f"打开运行确认失败：{exc}")
        self.refresh()

    def _on_start_daily(self) -> None:
        if self._is_running():
            self.refresh()
            return
        self._open_confirm(in_clone=False)

    def _on_start_in_clone(self) -> None:
        if self._is_running():
            self.refresh()
            return
        self._open_confirm(in_clone=True)

    def _is_running(self) -> bool:
        try:
            if data.busy() or clone_flow.busy_in_clone():
                return True
        except Exception:
            pass
        return self._active_report is not None or self._active_task is not None

    def _confirmed_run(self, result: dict[str, Any] | None) -> None:
        if not isinstance(result, dict):
            return
        ticks = result.get("ticks")
        toggles = self._toggles()
        if isinstance(ticks, dict):
            for key, on in ticks.items():
                if key in toggles:
                    toggles[key] = bool(on)
            state = getattr(self.controller, "state", None)
            if state is not None:
                try:
                    state.daily_toggles = toggles
                except Exception:
                    pass
            save = getattr(self.controller, "save_state", None)
            if callable(save):
                try:
                    save()
                except Exception:
                    pass
        mode = str(result.get("mode") or "incomplete")
        run_mode = "all" if mode == "all" else "incomplete"
        in_clone = bool(result.get("in_clone", False))
        self._start_run(run_mode, in_clone=in_clone, toggles=toggles)

    def _start_run(
        self,
        run_mode: str = "incomplete",
        *,
        in_clone: bool = False,
        toggles: dict[str, bool] | None = None,
    ) -> tuple[bool, str]:
        ok = False
        message = ""
        if in_clone:
            try:
                from yes_nk.gui.shell import clone_flow as flow

                ok, message = flow.open_clone_for_task(
                    data.DAILY_TASK_NAME, run_mode=run_mode
                )
            except Exception as exc:
                ok, message = False, str(exc)
        else:
            try:
                from yes_nk.gui.shell import actions

                ok, message = actions.start(
                    data.daily_task(),
                    run_mode=run_mode,
                    toggles=dict(toggles) if isinstance(toggles, dict) else None,
                )
            except Exception as exc:
                ok, message = False, str(exc)
        self.append_log(f"[启动] {message}")
        self._record_action_message(message)
        self.refresh()
        return ok, message

    def _record_action_message(self, message: str) -> None:
        self._last_action_message = str(message or "").strip()

    # ================================================================ running

    def _build_running(self) -> None:
        layout = vbox(self.running, (0, 0, 0, 0), 14)

        progress = Card(self.running)
        column = vbox(progress, (18, 14, 18, 12), 10)
        top = hbox(None, (0, 0, 0, 0), 10)
        self.run_state_icon = StateIcon("run", 20)
        top.addWidget(self.run_state_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        self.run_title = Text("正在准备", "h2", elide=True)
        top.addWidget(self.run_title, 1, Qt.AlignmentFlag.AlignVCenter)
        self.run_elapsed = Text("", "sub", digits=True)
        top.addWidget(self.run_elapsed, 0, Qt.AlignmentFlag.AlignVCenter)
        self.run_eta = Text("", "sub")
        top.addWidget(self.run_eta, 0, Qt.AlignmentFlag.AlignVCenter)
        self.pause_button = Button(
            "暂停", "secondary", "pause", "sm", on_click=lambda: self._pause("ui")
        )
        top.addWidget(self.pause_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.stop_button = Button(
            "停止", "danger", "square", "sm", on_click=lambda: self._stop("ui")
        )
        top.addWidget(self.stop_button, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(top)

        self.seg_bar = SegBar(height=10)
        self.seg_bar.hide()
        column.addWidget(self.seg_bar)

        count_row = hbox(None, (0, 0, 0, 0), 8)
        self.run_count = Text("", "sub", elide=True)
        count_row.addWidget(self.run_count, 1, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(count_row)
        layout.addWidget(progress)

        split = hbox(None, (0, 0, 0, 0), 14)
        live_card = Card(self.running)
        live_layout = vbox(live_card, (12, 10, 12, 10), 8)
        self.live_view = LiveView(live_card)
        live_layout.addWidget(self.live_view, 1)
        split.addWidget(live_card, 3)

        self.log_inset = Inset(self.running)
        self.log_inset.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding
        )
        log_col = vbox(self.log_inset, (14, 12, 14, 12), 8)
        log_head = hbox(None, (0, 0, 0, 0), 8)
        log_head.addWidget(Text("实时日志", "h3"), 1, Qt.AlignmentFlag.AlignVCenter)
        self.step_pill = self.run_step_pill = pill("")
        log_head.addWidget(self.step_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        log_col.addLayout(log_head)
        self.log_lines = [Text("", "muted", elide=True) for _ in range(MAX_LOGS)]
        for label in self.log_lines:
            log_col.addWidget(label)
        log_col.addStretch(1)
        split.addWidget(self.log_inset, 2)
        layout.addLayout(split)

        self.run_timeline = Timeline(self.running, title="执行时间线", scroll_height=196)
        layout.addWidget(self.run_timeline)
        layout.addStretch(1)

    def _update_running(
        self,
        report: dict[str, Any] | None,
        task: Any = None,
    ) -> None:
        now = time.time()
        self.set_eyebrow("")
        if report is not None:
            rows = report.get("rows") or []
            current_key = report.get("current")
            current_row = next(
                (row for row in rows if isinstance(row, dict) and row.get("key") == current_key),
                None,
            )
            name = str((current_row or {}).get("name") or "")
            label = str(report.get("label") or "")
            self.set_eyebrow(tf("运行中 · {label}", label=label) if label else "运行中")
            states = [_normalise_state(row.get("state")) for row in rows if isinstance(row, dict)]
            if states:
                self.seg_bar.set_states(states)
                self.seg_bar.show()
            else:
                self.seg_bar.hide()
            done = sum(1 for state in states if state == "done")
            skipped = sum(1 for state in states if state == "skip")
            failed = sum(1 for state in states if state == "fail")
            parts = [tf("{done} / {total} 完成", done=done, total=len(states))]
            if skipped:
                parts.append(tf("{n} 项跳过", n=skipped))
            if failed:
                parts.append(tf("{n} 项失败", n=failed))
            self.run_count.set_text(" · ".join(parts) if states else (name or label or "准备中"))
            started = report.get("started") or now
            try:
                elapsed = max(0.0, now - float(started))
            except (TypeError, ValueError):
                elapsed = 0.0
            self.run_elapsed.set_text(tf("已用时 {time}", time=fmt_clock(elapsed)))
            left = self._remaining_estimate(rows, now)
            self.run_eta.set_text(
                tf("预计还需 {time}", time=fmt_minutes(left)) if left else ""
            )
            self.run_title.set_text(name or "正在准备")
            self.run_state_icon.set_state("run")
            set_pill(self.step_pill, name or "运行中", "run")
            self.run_timeline.set_rows(rows, now)
            paused = bool(report.get("paused", False) or getattr(task, "paused", False))
            self._apply_pause_state(paused)
            self._set_running_titles(name, paused)
            self._update_logs_from_task(task, report)
        elif task is not None:
            name = str(getattr(task, "name", "") or "")
            remote = bool(getattr(task, "remote", False))
            self.set_eyebrow("桌面分身 · 单独运行" if remote else "单独运行")
            self.seg_bar.hide()
            started = getattr(task, "start_time", None) or None
            elapsed = max(0.0, now - float(started)) if started else 0.0
            self.run_count.set_text(name or "准备中")
            self.run_elapsed.set_text(
                tf("已用时 {time}", time=fmt_clock(elapsed)) if started else ""
            )
            self.run_eta.set_text("")
            self.run_title.set_text(name or "正在准备")
            self.run_state_icon.set_state("run")
            set_pill(self.step_pill, name or "运行中", "run")
            self.run_timeline.set_rows(
                [{"key": name or "task", "name": name, "state": "run", "started": started}],
                now,
            )
            paused = bool(getattr(task, "paused", False))
            self._apply_pause_state(paused)
            self._set_running_titles(name, paused)
            self._update_logs_from_task(task, None)
        else:
            if not self.run_timeline.has_rows():
                self.set_eyebrow("")
                self.set_title("正在准备")
                self.set_sub("等待任务启动…")
                self.seg_bar.hide()
                self.run_title.set_text("正在准备")
                self.run_count.set_text("")
                self.run_elapsed.set_text("")
                self.run_eta.set_text("")
                set_pill(self.step_pill, "")
                self._apply_pause_state(False)
                self.pause_button.setEnabled(False)
                self.stop_button.setEnabled(False)
                return
            paused = False
        self.pause_button.setEnabled(True)
        self.stop_button.setEnabled(True)

        remote = False
        try:
            remote = bool(getattr(task, "remote", False))
        except Exception:
            remote = False
        try:
            from yes_nk.utils import desktop_clone

            self.live_view.set_remote(desktop_clone.LIVE_FILE if remote else None)
        except Exception:
            pass

    def _apply_pause_state(self, paused: bool) -> None:
        self.pause_button.set_label("继续" if paused else "暂停")
        self.pause_button.set_icon_name("play" if paused else "pause")
        if paused:
            self.run_state_icon.set_state("warn")
        else:
            self.run_state_icon.set_state("run")

    def _set_running_titles(self, name: str, paused: bool) -> None:
        if paused:
            self.set_title(tf("已暂停：{name}", name=name) if name else "已暂停")
        else:
            self.set_title(tf("正在跑：{name}", name=name) if name else "正在准备")
        self.set_sub("实时画面与日志会自动更新；可随时暂停或停止，热键可在设置中配置")

    def _remaining_estimate(self, rows: list[Any], now: float) -> float:
        total = 0.0
        for row in rows:
            if not isinstance(row, dict):
                continue
            state = str(row.get("state") or "wait")
            if state not in ("wait", "run"):
                continue
            name = str(row.get("key") or row.get("name") or "")
            record = _task_record(name) if name else None
            duration = (record or {}).get("duration")
            if not isinstance(duration, (int, float)) or duration <= 0:
                duration = DEFAULT_TASK_SECONDS
            if state == "run" and row.get("started"):
                try:
                    total += max(0.0, float(duration) - (now - float(row["started"])))
                except (TypeError, ValueError):
                    total += float(duration)
            else:
                total += float(duration)
        return total

    # ------------------------------------------------------------ logs

    def append_log(self, text: str, at: str | None = None) -> None:
        message = str(text or "").strip()
        if not message:
            return
        stamp = at if at is not None else time.strftime("%H:%M:%S")
        self._logs.append((stamp, message))
        self._update_log_labels()

    def set_logs(self, entries: list[Any]) -> None:
        self._logs.clear()
        for item in entries or []:
            if isinstance(item, (tuple, list)) and len(item) >= 2:
                self._logs.append((str(item[0]), str(item[1])))
            else:
                self._logs.append(("", str(item)))
        self._update_log_labels()

    def logs(self) -> list[tuple[str, str]]:
        return list(self._logs)

    def _update_log_labels(self) -> None:
        lines = list(self._logs)
        for index, label in enumerate(self.log_lines):
            if index < len(lines):
                stamp, text = lines[index]
                label.set_text(f"{stamp}  {text}" if stamp else text)
            else:
                label.set_text("")

    def _update_logs_from_task(
        self, task: Any, report: dict[str, Any] | None = None
    ) -> None:
        if isinstance(report, dict):
            entries = report.get("logs")
            if isinstance(entries, list) and entries:
                newest = entries[-1]
                text = (
                    str(newest.get("text") or "") if isinstance(newest, dict) else str(newest)
                ).strip()
                if text and text != self._last_log:
                    self._last_log = text
                    self.append_log(text)
                return
        if task is None:
            return
        text = ""
        for attr in ("log_text", "last_log", "log"):
            value = getattr(task, attr, None)
            if callable(value):
                try:
                    value = value()
                except Exception:
                    value = None
            if isinstance(value, str) and value.strip():
                text = value.strip()
                break
        if text and text != self._last_log:
            self._last_log = text
            self.append_log(text)

    def set_timeline(self, rows: list[dict[str, Any]], now: float | None = None) -> None:
        self.run_timeline.set_rows(rows or [], now)

    def set_running_state(
        self, report: dict[str, Any] | None, task: Any = None
    ) -> None:
        """直接渲染一份运行状态（供测试 / 预览使用）。"""
        self._update_running(report, task)
        if report is not None or task is not None:
            self._set_view("running")

    # ------------------------------------------------------------ control

    def _pause(self, source: str = "ui") -> bool:
        task = self._active_task
        if task is None:
            try:
                task = data.current_task() if data.busy() else None
            except Exception:
                task = None
        remote = bool(getattr(task, "remote", False))
        ok = False
        message = ""
        try:
            from yes_nk.gui.shell import actions

            ok, message = actions.toggle_pause(None if remote else task)
        except Exception as exc:
            ok, message = False, str(exc)
        self.append_log(f"[暂停/继续 · {source}] {message}" if message else "")
        self._record_action_message(message)
        self.refresh()
        return ok

    def _stop(self, source: str = "ui") -> bool:
        task = self._active_task
        if task is None:
            try:
                task = data.current_task() if data.busy() else None
            except Exception:
                task = None
        remote = bool(getattr(task, "remote", False))
        ok = False
        message = ""
        try:
            from yes_nk.gui.shell import actions

            ok, message = actions.stop(None if remote else task)
        except Exception as exc:
            ok, message = False, str(exc)
        self.append_log(f"[停止 · {source}] {message}" if message else "")
        self._record_action_message(message)
        self.refresh()
        return ok

    # ================================================================ summary

    def _build_summary(self) -> None:
        layout = vbox(self.summary, (0, 0, 0, 0), 14)
        self.summary_switch_row = hbox(None, (0, 0, 0, 0), 0)
        self.summary_switch: Segmented | None = None
        layout.addLayout(self.summary_switch_row)

        self.sum_boxes, kpi_grid = grid_container(
            130, spacing=12, max_columns=4, row_height=94
        )
        self.sum_time = self._sum_box(kpi_grid, "总耗时")
        self.sum_done = self._sum_box(kpi_grid, "完成", "ok")
        self.sum_skip = self._sum_box(kpi_grid, "跳过")
        self.sum_fail = self._sum_box(kpi_grid, "失败", "bad")
        layout.addWidget(self.sum_boxes)

        self.report_banner = ReportBanner(
            lambda: self._navigate("report"),
            lambda: self._navigate("problem"),
            self.summary,
        )
        self.view_report_button = self.report_banner.report_button
        self.problem_report_button = self.report_banner.problem_button
        layout.addWidget(self.report_banner)

        self.shots_card = Card(self.summary)
        shots_col = vbox(self.shots_card, (16, 12, 16, 12), 8)
        shots_head = hbox(None, (0, 0, 0, 0), 8)
        shots_head.addWidget(Text("本次截图", "h3"), 1)
        self.shots_count = Text("", "muted")
        shots_head.addWidget(self.shots_count, 0, Qt.AlignmentFlag.AlignVCenter)
        shots_col.addLayout(shots_head)
        self._shots_flow_box, self._shots_flow = flow_container(spacing=8)
        shots_col.addWidget(self._shots_flow_box)
        self.shots_card.hide()
        layout.addWidget(self.shots_card)

        self.summary_timeline = Timeline(self.summary, title="执行明细", scroll_height=None)
        layout.addWidget(self.summary_timeline)
        layout.addStretch(1)

    @staticmethod
    def _sum_box(grid, label: str, tone: str = "") -> Text:
        card = Card()
        column = vbox(card, (16, 12, 16, 12), 3)
        column.addWidget(Text(label, "muted"))
        value = Text("0", "big", digits=True)
        value.animate_changes()
        if tone:
            value.setProperty("tone", tone)
        column.addWidget(value)
        grid.addWidget(card)
        return value

    def _report_images(self, report: dict[str, Any]) -> list[str]:
        found: list[str] = []
        images = report.get("images")
        if isinstance(images, dict):
            for paths in images.values():
                if isinstance(paths, (list, tuple)):
                    found.extend(str(path) for path in paths if path)
        elif isinstance(images, (list, tuple)):
            found.extend(str(path) for path in images if path)
        screenshots = report.get("screenshots")
        if isinstance(screenshots, (list, tuple)):
            found.extend(str(path) for path in screenshots if path)
        result: list[str] = []
        seen: set[str] = set()
        for raw in found:
            if raw in seen:
                continue
            seen.add(raw)
            try:
                if Path(raw).is_file():
                    result.append(raw)
            except OSError:
                continue
        return result

    def _read_saved_reports(self) -> dict[str, dict[str, Any]]:
        try:
            from yes_nk.tasks import run_report

            path_getter = getattr(run_report, "_report_path", None)
            if callable(path_getter):
                path = path_getter()
            else:
                from yes_nk.config import PROJECT_ROOT

                path = PROJECT_ROOT / "configs" / run_report.REPORT_FILENAME
            import json

            payload = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                return {}
            return {
                str(label): report
                for label, report in payload.items()
                if isinstance(report, dict) and report.get("finished")
            }
        except Exception:
            return {}

    def _summary_switch_labels_for(
        self, report: dict[str, Any]
    ) -> tuple[tuple[str, ...], dict[str, dict[str, Any]]]:
        saved = self._read_saved_reports()
        current_label = str(report.get("label") or "")
        finished = report.get("finished")
        day_key = ""
        if isinstance(finished, (int, float)) and finished > 0:
            try:
                from yes_nk.utils.game_day import game_day_key

                day_key = game_day_key(float(finished))
            except Exception:
                day_key = ""
        today: dict[str, dict[str, Any]] = {}
        for label, entry in saved.items():
            entry_finished = entry.get("finished")
            same_day = True
            if day_key and isinstance(entry_finished, (int, float)) and entry_finished > 0:
                try:
                    same_day = game_day_key(float(entry_finished)) == day_key
                except Exception:
                    same_day = True
            if same_day:
                today[label] = entry
        if current_label:
            today[current_label] = report
        labels = tuple(today.keys())
        return labels, today

    def _refresh_summary_switch(self, report: dict[str, Any]) -> None:
        labels, saved = self._summary_switch_labels_for(report)
        self._saved_reports = saved
        current = str(report.get("label") or "")
        if labels != self._summary_switch_labels:
            self._summary_switch_labels = labels
            if self.summary_switch is not None:
                self.summary_switch.setParent(None)
                self.summary_switch.deleteLater()
                self.summary_switch = None
            while self.summary_switch_row.count():
                item = self.summary_switch_row.takeAt(0)
                widget = item.widget() if item is not None else None
                if widget is not None and widget is not self.summary_switch:
                    widget.setParent(None)
                    widget.deleteLater()
            if len(labels) > 1:
                self.summary_switch = Segmented(
                    labels,
                    current,
                    self.summary,
                    labels={label: label or "运行结果" for label in labels},
                )
                self.summary_switch.changed.connect(self._show_saved_report)
                self.summary_switch_row.addWidget(self.summary_switch)
                self.summary_switch_row.addStretch(1)
        if self.summary_switch is not None:
            self.summary_switch.set_value(current)

    def _show_saved_report(self, label: str) -> None:
        report = self._saved_reports.get(label)
        if report is not None:
            self._summary = report
            self._summary_label = label
            self._refresh_summary()

    def _refresh_summary(self) -> None:
        report = self._summary or {}
        rows = [row for row in (report.get("rows") or []) if isinstance(row, dict)]
        ended = str(report.get("ended") or "")
        finished = report.get("finished")
        started = report.get("started")
        label = str(report.get("label") or "")

        done_n = sum(1 for row in rows if str(row.get("state") or "") == "done")
        skip_n = sum(1 for row in rows if str(row.get("state") or "") == "skip")
        fail_n = sum(1 for row in rows if str(row.get("state") or "") == "fail")
        failures = fail_n + (
            1 if ended in ("failed", "error") and fail_n == 0 and rows else 0
        )
        all_ok = failures == 0 and ended not in ("failed", "error")
        completed = failures == 0 and ended in ("", "done", "completed")

        when = ""
        if isinstance(finished, (int, float)) and finished > 0:
            try:
                when = datetime.fromtimestamp(float(finished)).strftime("%m/%d %H:%M")
            except Exception:
                when = ""
        self.set_eyebrow(
            tf("{label} · {when} 结束", label=label, when=when)
            if label and when
            else (label or "战报结算")
        )
        self.set_title("本次日常已完成" if completed else "运行已结束")
        notice = str(report.get("notice") or "")
        if ended == "stopped":
            self.set_sub(notice or "已手动停止，已完成的项目不会再跑")
        elif notice:
            self.set_sub(notice)
        else:
            self.set_sub("")

        if isinstance(started, (int, float)) and isinstance(finished, (int, float)):
            elapsed = max(0.0, float(finished) - float(started))
        else:
            elapsed = 0.0
        self.sum_time.set_text(fmt_clock(elapsed) if elapsed else "-")
        self.sum_done.set_text(str(done_n))
        self.sum_skip.set_text(str(skip_n))
        self.sum_fail.set_text(str(fail_n))

        self.report_banner.set_result(failures, len(rows), ended)
        self.summary_timeline.set_rows(rows, float(finished) if isinstance(finished, (int, float)) else None)
        self._refresh_summary_switch(report)

        key = (label, finished, id(report))
        if key != self._shown_summary_key:
            self._shown_summary_key = key
            self._fill_shots(self._report_images(report))
        self.resume_summary_button.setVisible(
            self._mode == "idle" and self._last_summary is not None
        )

    def _fill_shots(self, paths: list[str]) -> None:
        clear_layout(self._shots_flow)
        if not paths:
            self.shots_card.hide()
            self.shots_count.set_text("")
            return
        for path in paths:
            try:
                picture = Picture(
                    path,
                    self._shots_flow_box,
                    fixed=QSize(168, 94),
                    radius=float(theme.size("corner_small")),
                    background="shot",
                )
                if not picture.has_picture():
                    picture.setParent(None)
                    picture.deleteLater()
                    continue
                picture.setToolTip(path)
                self._shots_flow.addWidget(picture)
            except Exception:
                continue
        if self._shots_flow.count():
            self.shots_count.set_text(tf("{n} 张 · 点击可忽略", n=self._shots_flow.count()))
            self.shots_card.show()
        else:
            self.shots_card.hide()

    def show_report(self, report: dict[str, Any]) -> None:
        """展示一份战报；若带有崩溃/未完成标记则改为顶部恢复横幅。"""
        if not isinstance(report, dict):
            return
        crashed = bool(
            report.get("crashed")
            or report.get("unfinished")
            or report.get("ended") == "crashed"
        )
        if crashed:
            self.show_crashed_report(report)
            return
        self._summary = report
        self._last_summary = report
        self._crashed_banner_hide()
        self._set_view("summary")
        self.refresh()

    def show_crashed_report(self, report: dict[str, Any]) -> None:
        """显示崩溃恢复横幅，提示上次运行未正常结束。"""
        if not isinstance(report, dict):
            return
        self._crashed_report = report
        label = str(report.get("label") or "上次日常")
        finished = report.get("finished")
        when = _date_clock_of(finished)
        text = tf(
            "上次「{label}」运行没有正常结束（可能游戏闪退或工具被意外关闭）。",
            label=label,
        )
        if when:
            text += tf(" 最后记录：{when}。", when=when)
        self.crashed_text.set_text(text + " 可点击「查看战报」查看已保存结果。")
        self.crashed_banner.show()
        if self._mode != "running":
            self._set_view("idle")
            self._refresh_idle()

    def _open_crashed_report(self) -> None:
        report = self._crashed_report
        if not isinstance(report, dict):
            return
        self._crashed_banner_hide()
        self._crashed_report = None
        payload = dict(report)
        payload.pop("crashed", None)
        payload.pop("unfinished", None)
        if payload.get("ended") == "crashed":
            payload["ended"] = "error"
        self._summary = payload
        self._last_summary = payload
        self._set_view("summary")
        self.refresh()

    def _dismiss_crashed(self) -> None:
        self._crashed_report = None
        self._crashed_banner_hide()

    def _crashed_banner_hide(self) -> None:
        self.crashed_banner.hide()

    def _resume_summary(self) -> None:
        if self._last_summary is None:
            return
        self._summary = self._last_summary
        self._set_view("summary")
        self.refresh()

    def leave_summary(self) -> None:
        """从战报回到日常面板（保留上次战报入口）。"""
        if self._summary is not None:
            self._last_summary = self._summary
        self._summary = None
        if self._active_report is not None or self._active_task is not None:
            self._set_view("running")
        else:
            self._set_view("idle")
        self.refresh()

    # ================================================================ state

    def set_view(self, mode: str) -> None:
        """切换三种主视图：``idle`` / ``running`` / ``summary``。"""
        alias = {"run": "running", "running": "running", "summary": "summary", "idle": "idle"}
        target = alias.get(str(mode or "idle").strip().lower())
        if target is None:
            return
        if target == "summary" and self._summary is None:
            self._summary = {}
        self._set_view(target)
        if target == "idle":
            self._refresh_idle()
        elif target == "summary":
            self._refresh_summary()
        elif target == "running" and (self._active_report is not None or self._active_task is not None):
            self._update_running(self._active_report, self._active_task)

    def _set_view(self, mode: str) -> None:
        self._mode = mode
        widget = {"idle": self.idle, "running": self.running, "summary": self.summary}.get(
            mode, self.idle
        )
        if self.stack.currentWidget() is not widget:
            self.stack.setCurrentWidget(widget)
        self._apply_view_header()

    def _apply_view_header(self) -> None:
        self.home_button.setVisible(self._mode == "summary")
        if self._mode == "idle":
            self.set_eyebrow("")
            self.set_title("今天")
            if self._idle_sub:
                self.set_sub(self._idle_sub)
        elif self._mode == "running":
            self.set_eyebrow("运行中")
            if not self.run_title.full_text() or self.run_title.full_text() == "正在准备":
                self.set_title("正在准备")
                self.set_sub("等待任务启动…")
        elif self._mode == "summary":
            self.set_title("运行已结束")
            if self._summary is None:
                self.set_sub("")

    def current_view(self) -> str:
        return self._mode

    def refresh(self) -> None:
        report: dict[str, Any] | None = None
        task: Any = None
        try:
            report, task = clone_flow.active_run()
        except Exception:
            report, task = None, None
        if report is None and task is None:
            try:
                from yes_nk.tasks import run_report

                report = run_report.active()
            except Exception:
                report = None
            try:
                task = data.current_task() if data.busy() else None
            except Exception:
                task = None
        active = report is not None or task is not None
        self._active_report = report
        self._active_task = task
        if active:
            self._was_active = True
            if self._mode != "running":
                self._set_view("running")
            self._update_running(report, task)
            return
        if self._was_active:
            self._was_active = False
            finished: dict[str, Any] | None = None
            try:
                from yes_nk.tasks import run_report

                finished = run_report.latest()
            except Exception:
                finished = None
            if isinstance(finished, dict):
                self._summary = finished
                self._last_summary = finished
                self._set_view("summary")
                self._refresh_summary()
                return
            if self._mode == "running":
                self._set_view("idle")
        if self._mode == "idle":
            self._refresh_idle()
        elif self._mode == "summary":
            self._refresh_summary()
        elif self._mode == "running":
            self._update_running(None, None)


# 兼容别名：保留 running 视图对 run_report 常量的引用
WAIT, RUN, DONE, SKIP, FAIL = "wait", "run", "done", "skip", "fail"

__all__ = [
    "BoardTile",
    "ClickableCard",
    "GameSizeCard",
    "HomePage",
    "LiveView",
    "ReportBanner",
    "RunRow",
    "ScheduleCard",
    "StatCard",
    "Timeline",
]
