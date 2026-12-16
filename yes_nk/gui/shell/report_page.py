"""今日报表页面：4 KPI 卡片 + 分组 RunDot 纵向时间线 + 历史切换 + 截图灯箱 + 差异守卫。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QGridLayout, QWidget

from yes_nk.config import PROJECT_ROOT
from yes_nk.gui import theme
from yes_nk.gui.shell.floating import Floating
from yes_nk.gui.shell.page import Page, pill
from yes_nk.gui.shell.widgets import (
    Button,
    Card,
    EmptyState,
    Picture,
    Select,
    Separator,
    StateIcon,
    Text,
    clear_layout,
    fmt_clock,
    fmt_duration,
    grid_container,
    hbox,
    vbox,
)
from yes_nk.tasks import run_log, run_report
from yes_nk.utils.game_day import DAILY_REFRESH_HOUR

STATE_TEXT = {
    run_log.DONE: "完成",
    run_log.FAIL: "失败",
    run_log.SKIP: "跳过",
    run_report.RUN: "运行中",
}
WEEKDAYS = "一二三四五六日"


def _via_badge(via: str) -> str:
    raw = str(via or "").strip()
    if not raw or raw == run_log.SINGLE:
        return "单独执行"
    if "分身" in raw:
        return "桌面分身"
    if "定时" in raw:
        return "定时启动"
    if "日常" in raw or "一条龙" in raw:
        return "一键日常"
    return raw


def _clock_text(ts: Any) -> str:
    if not isinstance(ts, (int, float)) or ts <= 0:
        return "--:--"
    try:
        return datetime.fromtimestamp(float(ts)).astimezone().strftime("%H:%M")
    except Exception:
        return "--:--"


def _day_title(day_key: str) -> str:
    today = run_log.day_key()
    if day_key == today:
        now = datetime.now()
        return f"{now.month}月{now.day}日 周{WEEKDAYS[now.weekday()]}"
    return day_key


def _task_state(runs: list[dict[str, Any]]) -> str:
    states = [str(run.get("state") or "") for run in runs]
    if run_report.RUN in states:
        return run_report.RUN
    if run_log.DONE in states:
        return run_log.DONE
    if run_log.FAIL in states:
        return run_log.FAIL
    return states[-1] if states else run_log.SKIP


def _extract_images(run: dict[str, Any]) -> list[str]:
    imgs = run.get("images")
    found: list[str] = []
    if isinstance(imgs, dict):
        for paths in imgs.values():
            if isinstance(paths, list):
                found.extend(str(p) for p in paths if p)
    elif isinstance(imgs, list):
        found.extend(str(p) for p in imgs if p)
    return [p for p in found if Path(p).is_file()]


def _open_logs_folder(folder: Path | None = None) -> bool:
    target = folder or (PROJECT_ROOT / "logs")
    try:
        target.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(target))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(target)])
        return True
    except Exception:
        return False


class _PictureDialog(Floating):
    """居中模态大图灯箱。"""

    PANEL_WIDTH = 760

    def __init__(self, path: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        head = hbox(None, (0, 0, 0, 0), 8)
        head.addWidget(Text(Path(path).name, "h2", elide=True), 1)
        head.addWidget(Button("", "icon", "x", "sm", on_click=self.accept))
        self.column.addLayout(head)
        pic = Picture(path, self, radius=theme.size("corner_small"), background="shot")
        pic.setMinimumSize(640, 360)
        self.column.addWidget(pic)


class RunDot(QWidget):
    """纵向时间线节点：``ok`` / ``bad`` / ``skip`` / ``run`` 状态圆点与连接线。"""

    COLOURS = {
        run_log.DONE: ("ok", "ok_soft"),
        run_log.FAIL: ("bad", "bad_soft"),
        run_report.RUN: ("run", "pill_run"),
        run_log.SKIP: ("skip", "inset"),
    }
    SIZE = 22

    def __init__(self, state: str, last: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state = state
        self._last = last
        self.setFixedWidth(self.SIZE)
        self.setMinimumHeight(self.SIZE)
        theme.on_theme_changed(self, self.update)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        centre = QPointF(self.SIZE / 2, self.SIZE / 2)
        if not self._last:
            painter.fillRect(
                QRectF(self.SIZE / 2 - 0.5, self.SIZE / 2 + 8, 1, max(0, self.height())),
                theme.color("hair2"),
            )
        dot_tok, ring_tok = self.COLOURS.get(self._state, ("warn", "warn_soft"))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color(ring_tok))
        painter.drawEllipse(centre, 8.5, 8.5)
        painter.setBrush(theme.color(dot_tok))
        painter.drawEllipse(centre, 4.5, 4.5)


class TaskRuns(QWidget):
    """按任务聚合的运行记录卡区：左侧总体状态，右侧为该任务各次执行的 RunDot 纵向时间线。"""

    def __init__(
        self,
        name: str,
        runs: list[dict[str, Any]],
        *,
        on_open_problem: Callable[[str], None] | None = None,
        on_zoom_image: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        overall = _task_state(runs)
        state_icon_key = {
            run_log.DONE: "done",
            run_log.FAIL: "fail",
            run_report.RUN: "run",
            run_log.SKIP: "skip",
        }.get(overall, "wait")

        layout = hbox(self, (8, 8, 8, 8), 10)
        layout.addWidget(StateIcon(state_icon_key, 17, self), 0, Qt.AlignmentFlag.AlignTop)

        texts = vbox(None, (0, 0, 0, 0), 6)
        head = hbox(None, (0, 0, 0, 0), 8)
        head.addWidget(Text(name, "h3", elide=True), 1)
        if len(runs) > 1:
            head.addWidget(Text(f"跑了 {len(runs)} 次", "muted"))
        texts.addLayout(head)

        lines = QGridLayout()
        lines.setContentsMargins(0, 0, 0, 0)
        lines.setHorizontalSpacing(8)
        lines.setVerticalSpacing(0)
        lines.setColumnStretch(2, 1)

        for index, run in enumerate(runs):
            state = str(run.get("state") or run_log.SKIP)
            when = Text(_clock_text(run.get("finished") or run.get("started")), "muted")
            when.setFixedSize(max(62, when.sizeHint().width() + 4), RunDot.SIZE)
            lines.addWidget(when, index, 0, Qt.AlignmentFlag.AlignTop)
            lines.addWidget(RunDot(state, index == len(runs) - 1, self), index, 1)

            detail = vbox(None, (0, 0, 0, 10 if index < len(runs) - 1 else 0), 4)
            meta_row = hbox(None, (0, 0, 0, 0), 8)
            via_pill = pill(_via_badge(str(run.get("via") or "")))
            meta_row.addWidget(via_pill)
            state_lbl = Text(STATE_TEXT.get(state, "跳过"), "ok" if state == run_log.DONE else ("bad" if state == run_log.FAIL else "muted"))
            meta_row.addWidget(state_lbl)
            meta_row.addStretch(1)
            detail.addLayout(meta_row)

            note = str(run.get("note") or "").strip()
            if note:
                if state == run_log.FAIL and on_open_problem is not None:
                    err_btn = Button(
                        f"失败原因：{note}",
                        "danger",
                        "circle-alert",
                        "sm",
                        on_click=lambda tname=name: on_open_problem(tname),
                    )
                    detail.addWidget(err_btn, 0, Qt.AlignmentFlag.AlignLeft)
                else:
                    detail.addWidget(Text(note, "bad" if state == run_log.FAIL else "muted", wrap=True))

            img_paths = _extract_images(run)
            if img_paths:
                thumbs = hbox(None, (0, 2, 0, 2), 8)
                for img_path in img_paths[:4]:
                    pic = Picture(
                        img_path,
                        self,
                        fixed=None,
                        radius=theme.size("corner_small"),
                        background="shot",
                    )
                    pic.setFixedSize(112, 63)
                    pic.setCursor(Qt.CursorShape.PointingHandCursor)
                    if on_zoom_image is not None:
                        pic.clicked.connect(lambda p=img_path: on_zoom_image(p))
                    thumbs.addWidget(pic)
                thumbs.addStretch(1)
                detail.addLayout(thumbs)

            lines.addLayout(detail, index, 2)
            dur = run.get("duration")
            took_txt = fmt_clock(dur) if isinstance(dur, (int, float)) else "-"
            took = Text(took_txt, "muted")
            took.setFixedHeight(RunDot.SIZE)
            lines.addWidget(took, index, 3, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)

        texts.addLayout(lines)
        layout.addLayout(texts, 1)


class ReportPage(Page):
    """YES-BD2 风格今日报表页：可见性作用域定时刷新 + 签名去重防重建。"""

    interval = 3000

    def __init__(
        self,
        *,
        on_go_home: Callable[[], None] | None = None,
        on_open_problem: Callable[[str | None], None] | None = None,
        log_dir: Path | None = None,
        run_log_folder: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("shellReport", "今日报表", "", parent)
        self._on_go_home = on_go_home
        self._on_open_problem = on_open_problem
        self._log_dir = log_dir
        self._run_log_folder = run_log_folder
        self._selected_day: str = run_log.day_key()
        self._shown_sig: Any = None
        self._rebuild_count: int = 0
        self._week_seconds: float = 0.0

        self.day_select = Select(self)
        self.day_select.currentIndexChanged.connect(self._on_day_changed)
        self.add_action(self.day_select)

        self.btn_open_logs = self.add_action(
            Button(
                "打开日志目录",
                "secondary",
                "folder-open",
                "sm",
                on_click=lambda: _open_logs_folder(self._log_dir),
            )
        )
        self.btn_open_problem = self.add_action(
            Button(
                "问题回报",
                "secondary",
                "bug",
                "sm",
                on_click=lambda: self._open_problem(None),
            )
        )

        # 4 张等宽 KPI 卡片
        boxes, grid = grid_container(120, 12, 4, 104)
        self.stat_tasks = self._make_kpi_card(grid, "跑过的项目", "")
        self.stat_done = self._make_kpi_card(grid, "已完成", "ok")
        self.stat_fail = self._make_kpi_card(grid, "失败", "bad")
        self.stat_runs = self._make_kpi_card(grid, "执行次数", "")
        self.body.addWidget(boxes)

        # 空状态占位卡
        self.empty_card = EmptyState(
            "list-checks",
            "今天还没跑过任务",
            "每次跑完（一键日常、单独执行或桌面分身）都会按时间线汇总在这里。",
            self,
            action_text="去首页运行日常",
            on_action=self._go_home,
        )
        self.body.addWidget(self.empty_card)

        # 分组时间线卡片
        self.list_card = Card()
        self.list_layout = vbox(self.list_card, (16, 10, 16, 10), 0)
        self.body.addWidget(self.list_card)
        self.body.addStretch(1)

        self._sync_day_options()
        self.refresh()

    @staticmethod
    def _make_kpi_card(grid: Any, label: str, tone: str) -> Text:
        card = Card()
        col = vbox(card, (16, 12, 16, 12), 2)
        col.addWidget(Text(label, "muted", elide=True))
        value = Text("0", "big", digits=True)
        value.animate_changes()
        if tone:
            value.setProperty("tone", tone)
        col.addWidget(value)
        grid.addWidget(card)
        return value

    def _go_home(self) -> None:
        if self._on_go_home is not None:
            self._on_go_home()

    def _open_problem(self, task_name: str | None) -> None:
        if self._on_open_problem is not None:
            self._on_open_problem(task_name)

    def _zoom_image(self, path: str) -> None:
        _PictureDialog(path, self).exec()

    def _available_days(self) -> list[str]:
        today = run_log.day_key()
        try:
            raw = run_log._read(self._run_log_folder)
            days = sorted(
                (str(k) for k in (raw.get("days") or {}).keys() if k),
                reverse=True,
            )
        except Exception:
            days = []
        if today not in days:
            days.insert(0, today)
        return days[:7]

    def _sync_day_options(self) -> None:
        days = self._available_days()
        existing = [self.day_select.itemData(i) for i in range(self.day_select.count())]
        if existing == days:
            return
        today = run_log.day_key()
        self.day_select.blockSignals(True)
        try:
            self.day_select.clear()
            for day in days:
                label = "今天" if day == today else day
                self.day_select.addItem(label, userData=day)
            if self._selected_day in days:
                self.day_select.setCurrentIndex(days.index(self._selected_day))
            elif days:
                self._selected_day = days[0]
                self.day_select.setCurrentIndex(0)
        finally:
            self.day_select.blockSignals(False)

    def _on_day_changed(self, _index: int) -> None:
        chosen = self.day_select.currentData()
        if chosen and chosen != self._selected_day:
            self._selected_day = str(chosen)
            self._shown_sig = None
            self.refresh()

    def _load_entries(self, day_key: str) -> list[dict[str, Any]]:
        entries = run_log.entries(day_key, folder=self._run_log_folder)
        if not entries and day_key == run_log.day_key():
            entries = run_report.today_entries()
        active = run_report.active()
        if active and day_key == run_log.day_key():
            for row in active.get("rows") or []:
                if isinstance(row, dict) and row.get("state") == run_report.RUN:
                    entries = list(entries) + [
                        {
                            "name": str(row.get("name") or row.get("key") or ""),
                            "state": run_report.RUN,
                            "started": row.get("started"),
                            "finished": row.get("started"),
                            "duration": None,
                            "note": str(row.get("note") or "正在执行..."),
                            "via": str(active.get("label") or ""),
                        }
                    ]
        return entries

    def _compute_week_seconds(self, entries: list[dict[str, Any]]) -> float:
        try:
            sec = float(run_log.week_seconds(folder=self._run_log_folder))
        except Exception:
            sec = 0.0
        if sec <= 0.0 and entries:
            sec = sum(
                max(0.0, float(e.get("duration") or 0.0))
                for e in entries
                if isinstance(e.get("duration"), (int, float))
            )
        return sec

    def refresh(self) -> None:
        self._sync_day_options()
        day = self._selected_day
        entries = self._load_entries(day)
        sig = (
            day,
            len(entries),
            tuple(
                (
                    e.get("name"),
                    e.get("state"),
                    e.get("finished"),
                    e.get("duration"),
                    e.get("note"),
                )
                for e in entries
            ),
        )
        if sig == self._shown_sig:
            return
        self._shown_sig = sig
        self._rebuild_count += 1

        self._week_seconds = self._compute_week_seconds(entries)
        sub_line = f"{_day_title(day)} · 游戏日从 {DAILY_REFRESH_HOUR:02d}:00 开始"
        if self._week_seconds >= 1:
            rounded = round(self._week_seconds / 60) * 60 if self._week_seconds >= 60 else self._week_seconds
            sub_line += f" · 本周累计代跑 {fmt_duration(rounded)}"
        self.set_sub(sub_line)

        groups = run_log.group_by_task(entries)
        self.stat_tasks.set_text(str(len(groups)))
        self.stat_done.set_text(
            str(sum(1 for _name, runs in groups if _task_state(runs) == run_log.DONE))
        )
        self.stat_fail.set_text(
            str(sum(1 for _name, runs in groups if _task_state(runs) == run_log.FAIL))
        )
        self.stat_runs.set_text(str(len(entries)))

        has_runs = bool(groups)
        self.empty_card.setVisible(not has_runs)
        self.list_card.setVisible(has_runs)

        clear_layout(self.list_layout)
        for index, (task_name, runs) in enumerate(groups):
            if index > 0:
                self.list_layout.addWidget(Separator())
            self.list_layout.addWidget(
                TaskRuns(
                    task_name,
                    runs,
                    on_open_problem=(lambda tname=task_name: self._open_problem(tname))
                    if self._on_open_problem is not None
                    else None,
                    on_zoom_image=self._zoom_image,
                    parent=self.list_card,
                )
            )
