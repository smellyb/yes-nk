"""问题回报页：展示最近运行问题、820px @2x 诊断长图预览/灯箱、一键打包 GitHub 与复制摘要。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QFileDialog, QFrame, QLabel, QScrollArea, QSizePolicy, QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell import problem_image
from yes_nk.gui.shell.floating import Floating, Panel
from yes_nk.gui.shell.page import Page, pill, set_pill
from yes_nk.gui.shell.progress_button import ProgressButton
from yes_nk.gui.shell.widgets import (
    Alert,
    Button,
    Card,
    EmptyState,
    IconLabel,
    StateIcon,
    Text,
    clear_layout,
    flow_container,
    hbox,
    repolish,
    t,
    tf,
    vbox,
)
from yes_nk.tasks import problem_report
from yes_nk.tasks.run_history import GAME_TZ

FEEDBACK_MS = 3000
MAX_RECORDS = 20

SAVED_TEXT = "已保存到：{path}"
SAVED_NEXT = "浏览器已打开 GitHub 回报页，把刚保存的 ZIP 拖进去再按提交即可。"
SAVED_NO_BROWSER = "没能自动打开浏览器，请手动打开 GitHub 回报页或将 ZIP 发给作者。"


def _day_clock(ts: Any) -> str:
    if not ts:
        return ""
    try:
        moment = datetime.fromtimestamp(float(ts), tz=GAME_TZ)
        today = datetime.now(tz=GAME_TZ).date()
        if moment.date() == today:
            return f"今天 {moment:%H:%M}"
        return f"{moment:%m-%d %H:%M}"
    except (TypeError, ValueError, OSError):
        return ""


def run_title(record: dict[str, Any]) -> str:
    when = _day_clock(record.get("finished"))
    label = str(record.get("label") or "日常运行")
    return f"{when} · {label}".strip(" ·")


def run_line(record: dict[str, Any]) -> str:
    ended = problem_image.ended_text(record)
    problem = record.get("problem") or {}
    if problem.get("task"):
        return tf("{ended} · 停在「{task}」", ended=ended, task=t(str(problem["task"])))
    return ended


def state_of(record: dict[str, Any]) -> str:
    ended = record.get("ended")
    if ended == problem_report.DONE:
        return "done"
    if ended in (problem_report.STOPPED, problem_report.SETUP):
        return "skip"
    return "fail"


class Preview(QWidget):
    """820px @2x 诊断长图顶部缩放预览；点击打开全尺寸灯箱。"""

    clicked = Signal()

    def __init__(self, height: int = 280, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._image = QImage()
        self._scaled: QImage | None = None
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        theme.on_theme_changed(self, self.update)

    def set_image(self, image: QImage) -> None:
        self._image = image
        self._scaled = None
        self.update()

    def _fitted(self, width: float) -> QImage:
        ratio = max(1.0, self.devicePixelRatioF())
        side = max(1, round(width * ratio))
        if self._scaled is None or self._scaled.width() != side:
            self._scaled = self._image.scaledToWidth(
                side, Qt.TransformationMode.SmoothTransformation
            )
            self._scaled.setDevicePixelRatio(ratio)
        return self._scaled

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 10, 10)
        painter.fillPath(path, theme.color("inset"))
        if not self._image.isNull():
            painter.save()
            painter.setClipPath(path)
            painter.drawImage(rect.topLeft(), self._fitted(rect.width()))
            painter.restore()
        painter.setPen(QPen(theme.color("line2"), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(path)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class PictureLightbox(Floating):
    """全尺寸诊断长图灯箱浮窗（可上下滚动查看完整 820px @2x 长图）。"""

    PANEL_WIDTH = 860
    MARGIN = 28

    def __init__(self, image: QImage, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        head = hbox(None, (0, 0, 0, 0), 10)
        head.addWidget(Text("问题诊断长图预览", "h2"), 1)
        head.addWidget(Button("", "ghost", "x", on_click=self.reject))
        self.column.addLayout(head)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QLabel()
        holder.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        if not image.isNull():
            pm = QPixmap.fromImage(image)
            pm.setDevicePixelRatio(problem_image.SCALE)
            holder.setPixmap(pm)
        scroll.setWidget(holder)
        self.scroll = scroll
        self.column.addWidget(scroll, 1)

    def content_height(self, width: int) -> int:
        area = self.rect()
        if area.height() > 0:
            return max(320, area.height() - self.MARGIN)
        return 620

    def mouseReleaseEvent(self, event) -> None:
        if not self.panel.geometry().contains(event.position().toPoint()):
            self.reject()
        super().mouseReleaseEvent(event)


class GithubGuide(Floating):
    """点击「一键打包回报 GitHub」后的引导浮窗：说明操作步骤并拉起保存框。"""

    PANEL_WIDTH = 480

    def __init__(self, parent: QWidget | None, on_go: Callable[[], None] | None = None) -> None:
        super().__init__(parent)
        head = hbox(None, (0, 0, 0, 0), 8)
        head.addWidget(IconLabel("send", 20, "primary"), 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(Text("一键打包回报 GitHub", "h2"), 1)
        close_btn = Button("", "ghost", "x", on_click=self.reject)
        close_btn.setFixedSize(28, 28)
        head.addWidget(close_btn, 0, Qt.AlignmentFlag.AlignTop)
        self.column.addLayout(head)

        self.desc = Text(
            "按下「去回报」并选择保存位置，工具会将日志、现场截图和诊断长图打包为脱敏 ZIP，"
            "随后自动打开文件夹与 GitHub Issue 页面，拖入该 ZIP 即可提交。",
            "sub",
            wrap=True,
        )
        self.column.addWidget(self.desc)

        self.error = Text("", "bad", wrap=True)
        self.error.hide()
        self.column.addWidget(self.error)

        row = hbox(None, (0, 4, 0, 0), 8)
        row.addStretch(1)
        row.addWidget(Button("取消", "secondary", on_click=self.reject))
        self.go_button = Button("去回报", "primary", "send", on_click=on_go)
        row.addWidget(self.go_button)
        self.column.addLayout(row)

    def failed(self, why: str) -> None:
        self.error.set_text(why)
        self.error.show()
        self._place()


class GithubSaved(Alert):
    """GitHub ZIP 导出结果内联提示横幅（含打开文件夹 / 打开回报页按钮）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("ok", parent)
        self._path: Path | None = None
        self._record: dict[str, Any] | None = None
        self.guide = True
        self.last_guide: GithubGuide | None = None

        layout = vbox(self, (14, 10, 14, 10), 6)
        self.where = Text("", "sub", wrap=True)
        self.next = Text("", "sub", wrap=True)
        layout.addWidget(self.where)
        layout.addWidget(self.next)

        row = hbox(None, (0, 2, 0, 0), 8)
        self.folder_button = Button(
            "打开文件夹", "secondary", "folder-open", "sm", on_click=self._open_folder
        )
        self.page_button = Button(
            "打开回报页", "secondary", "external-link", "sm", on_click=self._open_page
        )
        row.addWidget(self.folder_button)
        row.addWidget(self.page_button)
        row.addStretch(1)
        layout.addLayout(row)
        self.hide()

    def clear(self) -> None:
        self._path = None
        self.hide()

    def run(self, parent: QWidget, record: dict[str, Any] | None, image: QImage | None = None) -> None:
        if not self.guide:
            self._export(parent, None, record, image)
            return
        guide = GithubGuide(parent)
        guide.go_button.clicked.connect(lambda: self._export(guide, guide, record, image))
        self.last_guide = guide
        guide.open()

    def _export(
        self,
        parent: QWidget,
        guide: GithubGuide | None,
        record: dict[str, Any] | None,
        image: QImage | None,
    ) -> None:
        from yes_nk.utils import report_github

        default_target = problem_image.desktop() / report_github.zip_name(record)
        picked, _ = QFileDialog.getSaveFileName(
            parent.window() if parent is not None else None,
            t("选择问题回报 ZIP 保存位置"),
            str(default_target),
            "Zip (*.zip)",
        )
        if not picked:
            return
        path = Path(picked)
        if path.suffix.lower() != ".zip":
            path = path.with_name(path.name + ".zip")
        shot = report_github.png_of(image) if image is not None else None
        picture = (lambda _rec: shot) if shot else None
        if not report_github.save(record, path, picture=picture):
            why = tf("没能保存到 {path}，请换个位置再试", path=str(path))
            if guide is not None:
                guide.failed(why)
            self.setProperty("alert", "bad")
            repolish(self)
            self.where.set_text(why)
            self.next.hide()
            self.folder_button.hide()
            self.page_button.hide()
            self.show()
            return

        self._path = path
        self._record = record
        self.setProperty("alert", "ok")
        repolish(self)
        self.where.set_text(tf(SAVED_TEXT, path=str(path)))
        self.next.show()
        self.folder_button.show()
        self.page_button.show()
        report_github.show_in_folder(path)
        opened = self._open_page()
        self.next.set_text(SAVED_NEXT if opened else SAVED_NO_BROWSER)
        self.show()
        if guide is not None:
            guide.accept()

    def _open_folder(self) -> None:
        if self._path is None:
            return
        from yes_nk.utils import report_github

        report_github.show_in_folder(self._path)

    def _open_page(self) -> bool:
        if self._path is None:
            return False
        from yes_nk.utils import report_github

        return report_github.open_issue_page(
            report_github.issue_url(self._record, self._path.name)
        )


class RunRow(QWidget):
    """左侧列表中的单条问题记录行。"""

    chosen = Signal(str)

    def __init__(self, record: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.path = str(record.get("path") or "")
        self._selected = False
        self._hover = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = hbox(self, (10, 8, 10, 8), 8)
        layout.addWidget(StateIcon(state_of(record), 15), 0, Qt.AlignmentFlag.AlignTop)
        texts = vbox(None, (0, 0, 0, 0), 2)
        texts.addWidget(Text(run_title(record), "h3", elide=True))
        line_role = "bad" if state_of(record) != "done" else "muted"
        texts.addWidget(Text(run_line(record), line_role, elide=True))
        layout.addLayout(texts, 1)
        theme.on_theme_changed(self, self.update)

    def set_selected(self, on: bool) -> None:
        if on != self._selected:
            self._selected = on
            self.update()

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        if not (self._selected or self._hover):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        if self._selected:
            painter.setPen(QPen(theme.color("accent"), 1.8))
            painter.setBrush(theme.color("accent_soft"))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.color("ink", 0.04))
        painter.drawRoundedRect(rect, 12, 12)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.chosen.emit(self.path)
        super().mouseReleaseEvent(event)


class ReportActions(QWidget):
    """结构化记录头部 + 诊断长图预览 + 四大操作按钮 + 状态回执。"""

    def __init__(
        self,
        preview_height: int = 260,
        navigate: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._navigate = navigate
        self._record: dict[str, Any] | None = None
        self._image: QImage | None = None

        layout = vbox(self, (0, 0, 0, 0), 10)

        # 结构化头部信息
        head_row = hbox(None, (0, 0, 0, 0), 8)
        self.task_title = Text("", "h2", elide=True)
        self.stage_pill = pill("")
        head_row.addWidget(self.task_title, 1)
        head_row.addWidget(self.stage_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(head_row)

        self.time_label = Text("", "muted", elide=True)
        layout.addWidget(self.time_label)

        self.env_box, self.env_flow = flow_container(spacing=6)
        layout.addWidget(self.env_box)

        # 实时缩放诊断长图预览
        self.preview = Preview(preview_height)
        self.preview.clicked.connect(self._show_picture)
        layout.addWidget(self.preview)

        # 主推荐：一键打包回报 GitHub
        self.report_github = ProgressButton(
            "一键打包回报 GitHub", "primary", "send", "lg", on_click=self._report_github
        )
        layout.addWidget(self.report_github)

        self.github_saved = GithubSaved()
        layout.addWidget(self.github_saved)

        # 其余三大操作按钮 + 跳转调试工作台（使用 FlowLayout 自适应窄窗折行）
        self.copy_image_btn = ProgressButton(
            "复制诊断长图", "secondary", "copy", size="sm", on_click=self._copy_image
        )
        self.save_image_btn = ProgressButton(
            "保存诊断长图", "secondary", "download", size="sm", on_click=self._save_image
        )
        self.copy_text_btn = ProgressButton(
            "复制文字摘要", "secondary", "file-text", size="sm", on_click=self._copy_text
        )
        self.debug_btn = Button(
            "前往调试工作台", "ghost", "stethoscope", "sm", on_click=self._go_debug
        )
        btn_box, _btn_flow = flow_container(
            [self.copy_image_btn, self.save_image_btn, self.copy_text_btn, self.debug_btn],
            spacing=8,
        )
        layout.addWidget(btn_box)

        self.note = Text("", "muted", wrap=True)
        self.note.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.note)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._reset_note)
        self._reset_note()

    def set_record(self, record: dict[str, Any] | None) -> None:
        same = (record or {}).get("path") == (self._record or {}).get("path") and record is not None
        self._record = record
        if not same:
            self._image = None
            for button in self._buttons():
                button.reset()
            self.github_saved.clear()
            self._sync_header(record)
            self.preview.set_image(self.image() if record else QImage())
            self._reset_note()
        self._enable()

    def _sync_header(self, record: dict[str, Any] | None) -> None:
        clear_layout(self.env_flow)
        if not record:
            self.task_title.set_text("")
            self.time_label.set_text("")
            set_pill(self.stage_pill, "")
            self.env_box.hide()
            return

        problem = record.get("problem") or {}
        task_name = str(problem.get("task") or record.get("label") or "运行记录")
        self.task_title.set_text(task_name)

        stage = str(problem.get("stage") or "").strip()
        note = str(problem.get("note") or "").strip()
        ended_label = problem_image.ended_text(record)
        badge_text = " · ".join(p for p in (stage or ended_label, note) if p)
        tone = "ok" if state_of(record) == "done" else ("warn" if state_of(record) == "skip" else "bad")
        set_pill(self.stage_pill, badge_text[:36] + ("…" if len(badge_text) > 36 else ""), tone)

        when_txt = _day_clock(record.get("finished"))
        self.time_label.set_text(f"{when_txt} · {record.get('label') or ''}".strip(" ·"))

        env = dict(problem.get("env") or record.get("env") or {})
        pills: list[str] = []
        if env.get("version"):
            pills.append(f"v{str(env['version']).lstrip('vV')}")
        if env.get("capture_method"):
            pills.append(str(env["capture_method"]))
        if env.get("game_size"):
            sz = env["game_size"]
            pills.append(f"{sz[0]}×{sz[1]}")
        if "clone" in env:
            pills.append("桌面分身" if env["clone"] else "本机窗口")
        for text in pills:
            self.env_flow.addWidget(pill(text))
        self.env_box.setVisible(bool(pills))

    def _buttons(self) -> tuple[ProgressButton, ...]:
        return (
            self.copy_image_btn,
            self.save_image_btn,
            self.copy_text_btn,
            self.report_github,
        )

    def _enable(self) -> None:
        has = self._record is not None
        for button in self._buttons():
            button.setEnabled(has)

    def image(self) -> QImage:
        if self._image is None and self._record is not None:
            self._image = problem_image.render_problem_image(self._record)
        return self._image or QImage()

    def _reset_note(self) -> None:
        self.note.set_text("点击预览图可放大查看完整诊断长图；导出内容不含账号与电脑用户名。")

    def _done_feedback(self, text: str) -> None:
        self.note.set_text(text)
        self._timer.start(FEEDBACK_MS)

    def _copy_image(self) -> None:
        if self._record is None:
            return
        self.copy_image_btn.start()
        ok = problem_image.copy_problem_image(self._record)
        self.copy_image_btn.finish(ok)
        self._done_feedback(
            "诊断长图已复制到剪贴板，可直接 Ctrl+V 粘贴发送。" if ok else "复制诊断长图失败。"
        )

    def _save_image(self) -> None:
        if self._record is None:
            return
        default_path = problem_image.desktop() / problem_image.file_name(self._record)
        picked, _ = QFileDialog.getSaveFileName(
            self.window(),
            t("保存问题诊断长图"),
            str(default_path),
            "PNG (*.png)",
        )
        if not picked:
            return
        self.save_image_btn.start()
        try:
            saved = problem_image.save_problem_image(self._record, picked)
            self.save_image_btn.finish(True)
            self._done_feedback(tf("诊断长图已保存：{path}", path=str(saved)))
        except Exception as exc:
            self.save_image_btn.finish(False)
            self._done_feedback(tf("保存诊断长图失败：{err}", err=str(exc)))

    def _copy_text(self) -> None:
        if self._record is None:
            return
        self.copy_text_btn.start()
        text = problem_report.format_record_summary(self._record)
        cb = QGuiApplication.clipboard()
        if cb is not None:
            cb.setText(text)
            self.copy_text_btn.finish(True)
            self._done_feedback("文字诊断摘要已复制到剪贴板。")
        else:
            self.copy_text_btn.finish(False)
            self._done_feedback("当前环境剪贴板不可用。")

    def _report_github(self) -> None:
        if self._record is None:
            return
        self.github_saved.run(self, self._record, self.image())

    def _go_debug(self) -> None:
        if callable(self._navigate):
            self._navigate("debug")

    def _show_picture(self) -> None:
        if self._record is None:
            return
        PictureLightbox(self.image(), self.window()).open()


class ProblemPage(Page):
    """问题回报页面：最近问题列表 + 820px @2x 诊断长图预览 + 一键打包回报。"""

    interval = 4000

    def __init__(
        self,
        navigate: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            "shellProblem",
            "问题回报",
            "自动保留卡点截图、前 5 帧动作与关键读数，一键打包即可快速定位问题",
            parent,
        )
        self._navigate = navigate
        self._records: list[dict[str, Any]] = []
        self._shown_key: tuple[Any, ...] | None = None
        self._chosen = ""
        self._rows: list[RunRow] = []

        self.debug_nav_btn = Button(
            "前往调试工作台",
            "secondary",
            "stethoscope",
            "sm",
            on_click=self._go_debug,
        )
        self.add_action(self.debug_nav_btn)

        self.empty = EmptyState(
            "badge-check",
            "最近没有遇到问题，运行顺畅",
            "任务失败、异常中断或手动停止后，现场截图与诊断报告会自动出现在这里。",
            action_text="前往调试工作台",
            on_action=self._go_debug,
        )
        self.body.addWidget(self.empty)

        self.columns = QWidget()
        columns = hbox(self.columns, (0, 0, 0, 0), 14)

        self.list_card = Card()
        list_layout = vbox(self.list_card, (12, 12, 12, 12), 6)
        list_layout.addWidget(Text("最近记录", "h3"))
        self.list_layout = vbox(None, (0, 0, 0, 0), 2)
        list_layout.addLayout(self.list_layout)
        list_layout.addStretch(1)
        columns.addWidget(self.list_card, 2)

        self.preview_card = Card()
        preview_layout = vbox(self.preview_card, (16, 16, 16, 16), 0)
        self.actions = ReportActions(260, navigate=navigate)
        preview_layout.addWidget(self.actions)
        preview_layout.addStretch(1)
        columns.addWidget(self.preview_card, 3)

        self.body.addWidget(self.columns)
        self.body.addStretch(1)
        self.refresh()

    def _go_debug(self) -> None:
        if callable(self._navigate):
            self._navigate("debug")

    def refresh(self) -> None:
        records = problem_report.records(MAX_RECORDS)
        key = tuple(record.get("path") or id(record) for record in records)
        if key == self._shown_key:
            return
        self._shown_key = key
        self._records = records
        self.empty.setVisible(not records)
        self.columns.setVisible(bool(records))
        clear_layout(self.list_layout)
        self._rows = []
        for record in records:
            row = RunRow(record)
            row.chosen.connect(self._choose)
            self.list_layout.addWidget(row)
            self._rows.append(row)
        paths = [str(record.get("path") or "") for record in records]
        self._choose(self._chosen if self._chosen in paths else (paths[0] if paths else ""))

    def _choose(self, path: str) -> None:
        self._chosen = path
        for row in self._rows:
            row.set_selected(row.path == path)
        record = next((r for r in self._records if str(r.get("path") or "") == path), None)
        self.actions.set_record(record)
