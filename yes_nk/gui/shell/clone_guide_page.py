"""桌面分身引导页：Hero 三步操作、6 项实时本机自检与一键修复、可折叠 Q&A 与日志抽屉。

移植自 YES-BD2 ``clone_guide_page.py`` 并适配 YES-NK（国服 NIKKE / WeGame 冲突检查、
本地/微软账户密码与 PIN 区分说明、分身目录与 viewer.log 抽屉）。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QScrollArea, QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell import data, motion
from yes_nk.gui.shell.guide_page import StepNumber
from yes_nk.gui.shell.page import Page
from yes_nk.gui.shell.widgets import (
    Button,
    Card,
    IconLabel,
    IconTile,
    Inset,
    StateIcon,
    Text,
    flow_container,
    grid_container,
    hbox,
    mix,
    t,
    tf,
    vbox,
)
from yes_nk.utils import desktop_clone as clone_desktop

OK, WARN, BAD = "ok", "warn", "bad"

FIX_LABELS = {
    "第一次设定": "第一次设定",
    "帮我打开": "帮我打开远程桌面服务",
    "帮我关掉": "帮我关掉仅限 Windows Hello",
}
STATE_BY_TONE = {OK: "done", WARN: "warn", BAD: "fail"}

FIRST_STEPS = (
    "点上方「1. 第一次设定」，在 Windows 管理员确认框点「是」。",
    "点「2. 在桌面分身跑」，在 Windows 确认框点「是」打开独立分身窗口。",
    "在分身登录框输入上方说明的 Windows 密码（不是 PIN），勾选「记住」。",
)


def _fallback_checks() -> list[Any]:
    return [clone_desktop.CloneCheck("自检", WARN, "无法读取本机桌面分身状态，请稍后重试", "")]


class QuestionCard(Card):
    """可折叠问答卡片：Lucide 箭头切换 chevron-right / chevron-down，无文本箭头字符。"""

    edge_fades = True

    def __init__(
        self,
        question: str,
        steps: tuple[str, ...] | list[str],
        folder_button: bool = False,
        on_open_folder: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.question = question
        self._hover = motion.HoverFade(self, self.update)
        column = vbox(self, (14, 2, 10, 2), 2)
        self.head = QWidget(self)
        self.head.setCursor(Qt.CursorShape.PointingHandCursor)
        head_row = hbox(self.head, (0, 8, 0, 8), 8)
        self.arrow = IconLabel("chevron-right", 16, "ink3", 2.0, self.head)
        head_row.addWidget(self.arrow, 0, Qt.AlignmentFlag.AlignVCenter)
        self.question_label = Text(question, "h3", self.head, elide=True)
        head_row.addWidget(self.question_label, 1)
        self.head.mouseReleaseEvent = lambda _event: self.toggle()
        column.addWidget(self.head)

        self.answer = QWidget(self)
        lines = vbox(self.answer, (24, 0, 4, 8), 5)
        for number, step in enumerate(steps, 1):
            lines.addWidget(Text(f"{number}. {t(step)}", "sub", wrap=True))
        if folder_button:
            button = Button(
                "打开分身目录",
                "secondary",
                "folder-open",
                "sm",
                parent=self.answer,
                on_click=on_open_folder,
            )
            lines.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
        self.answer.hide()
        column.addWidget(self.answer)
        self._expanded = False

    def edge_colour(self):
        base = super().edge_colour()
        if self._hover.value <= 0:
            return base
        return mix(base, theme.color("primary"), 0.45 * float(self._hover.value))

    def is_expanded(self) -> bool:
        return self._expanded

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, expanded: bool) -> None:
        self._expanded = bool(expanded)
        self.answer.setVisible(self._expanded)
        self.arrow.set_icon("chevron-down" if self._expanded else "chevron-right")
        self.updateGeometry()


class CloneGuidePage(Page):
    """桌面分身引导页（实时自检 + 三步操作 + 排障 Q&A + 日志抽屉）。"""

    interval = 60000

    def __init__(
        self,
        controller: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        if isinstance(controller, QWidget) and parent is None:
            parent, controller = controller, None
        super().__init__(
            "shellCloneGuide",
            "桌面分身",
            "边跑边用电脑；进不去就照这页做（自动检查本机环境并给出一键修复）",
            parent,
        )
        self.controller = controller
        self._controller = controller
        self._shown_sig: Any = None
        self.fix_buttons: list[Button] = []
        self._qa_cards: list[QuestionCard] = []

        self._build_hero()
        self.note = Text("", "sub", wrap=True)
        self.note.hide()
        self.body.addWidget(self.note)
        self._build_self_check()
        self._build_steps()
        self._build_qa()
        self._build_maintenance()
        self.body.addStretch(1)
        self.refresh()

    # ------------------------------------------------------------ builders

    def _build_hero(self) -> None:
        self.hero = Card()
        column = vbox(self.hero, (22, 16, 22, 18), 10)

        head = hbox(None, (0, 0, 0, 0), 14)
        head.addWidget(IconTile("monitor", 44, 24, kind="trade"), 0, Qt.AlignmentFlag.AlignTop)
        titles = vbox(None, (0, 0, 0, 0), 3)
        titles.addWidget(Text("在独立分身里挂机，主桌面照常办公", "h2"))
        titles.addWidget(
            Text(
                "桌面分身在 Windows 子会话中打开 1920×1080 独立窗口运行 NIKKE，不抢占主桌面键鼠；"
                "需要 Windows 专业版 / 企业版，登录密码是 Windows 密码（不是 PIN）。",
                "sub",
                wrap=True,
            )
        )
        head.addLayout(titles, 1)
        column.addLayout(head)

        self.setup_button = Button(
            "1. 第一次设定", "primary", "settings", on_click=self._on_setup
        )
        self.run_clone_button = Button(
            "2. 在桌面分身跑", "primary", "play", on_click=self._on_run_clone
        )
        self.end_button = Button(
            "3. 结束 / 还原分身", "secondary", "square", on_click=self._on_end
        )
        self.step_buttons = [self.setup_button, self.run_clone_button, self.end_button]
        actions, _flow = flow_container(self.step_buttons, spacing=8)
        column.addWidget(actions)

        self.body.addWidget(self.hero)

    def _build_self_check(self) -> None:
        self.body.addWidget(Text("本机自检（自动检查）", "h2"))
        self.check_card = Card()
        column = vbox(self.check_card, (18, 12, 18, 12), 8)

        head = hbox(None, (0, 0, 0, 0), 8)
        head.addWidget(IconTile("stethoscope", 28, 15), 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(Text("这台电脑是否支持桌面分身", "h3"), 1)
        self.recheck_button = Button(
            "重新检查", "secondary", "refresh-cw", "sm", on_click=self._recheck
        )
        head.addWidget(self.recheck_button, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(head)

        self.rows_box = QWidget(self.check_card)
        self.rows = vbox(self.rows_box, (0, 0, 0, 0), 0)
        column.addWidget(self.rows_box)

        self.password_box = Inset(self.check_card)
        pw_row = hbox(self.password_box, (12, 9, 12, 9), 10)
        pw_row.addWidget(IconTile("shield", 28, 15, kind="grow"), 0, Qt.AlignmentFlag.AlignTop)
        pw_texts = vbox(None, (0, 0, 0, 0), 1)
        pw_texts.addWidget(Text("登录分身时要填的密码", "h3"))
        self.password_hint = Text("", "sub", wrap=True)
        pw_texts.addWidget(self.password_hint)
        pw_row.addLayout(pw_texts, 1)
        column.addWidget(self.password_box)

        self.conflict_row = QWidget(self.check_card)
        conflict_line = hbox(self.conflict_row, (0, 4, 0, 4), 10)
        conflict_line.addWidget(StateIcon("warn", 17), 0, Qt.AlignmentFlag.AlignTop)
        conflict_texts = vbox(None, (0, 0, 0, 0), 1)
        conflict_texts.addWidget(Text("主桌面冲突", "h3"))
        self.conflict_text = Text("", "sub", wrap=True)
        conflict_texts.addWidget(self.conflict_text)
        conflict_line.addLayout(conflict_texts, 1)
        self.conflict_button = Button(
            "关闭主桌面冲突 WeGame",
            "secondary",
            "square",
            "sm",
            on_click=self._close_conflicts,
        )
        conflict_line.addWidget(self.conflict_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.conflict_row.hide()
        column.addWidget(self.conflict_row)

        self.body.addWidget(self.check_card)

    def _build_steps(self) -> None:
        self.body.addWidget(Text("第一次怎么用", "h2"))
        box, grid = grid_container(210, spacing=12, max_columns=3)
        for number, text in enumerate(FIRST_STEPS, 1):
            card = Card()
            row = hbox(card, (14, 12, 14, 12), 10)
            row.addWidget(StepNumber(number), 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(Text(text, "sub", wrap=True), 1)
            grid.addWidget(card)
        self.steps_box = box
        self.body.addWidget(box)

    def _build_qa(self) -> None:
        self.body.addWidget(Text("遇到问题（点开看做法）", "h2"))
        qa = tuple(getattr(clone_desktop, "CLONE_TROUBLESHOOT_QA", ()) or ())
        if not qa:
            qa = (
                (
                    "提示「登录失败」",
                    (
                        "密码填写上方说明的 Windows 密码，不是 PIN。",
                        "按 Win+L 用密码登录一次电脑后再试。",
                    ),
                    False,
                ),
            )
        holder = QWidget(self.view)
        layout = vbox(holder, (0, 0, 0, 0), 6)
        for question, steps, folder in qa:
            card = QuestionCard(
                str(question),
                tuple(str(item) for item in steps),
                bool(folder),
                on_open_folder=self._open_folder,
                parent=holder,
            )
            layout.addWidget(card)
            self._qa_cards.append(card)
        self.qa_card = holder
        self.qa_layout = layout
        self.body.addWidget(holder)

    def _build_maintenance(self) -> None:
        self.maintenance_card = Card()
        column = vbox(self.maintenance_card, (16, 12, 16, 12), 10)
        head = hbox(None, (0, 0, 0, 0), 8)
        head.addWidget(IconTile("folder-open", 28, 15), 0, Qt.AlignmentFlag.AlignVCenter)
        texts = vbox(None, (0, 0, 0, 0), 1)
        texts.addWidget(Text("分身维护与日志", "h3"))
        texts.addWidget(
            Text("查看 viewer.log / setup.log，或把分身目录加入杀毒软件信任区。", "muted", wrap=True)
        )
        head.addLayout(texts, 1)
        self.open_folder_button = Button(
            "打开分身目录", "secondary", "folder-open", "sm", on_click=self._open_folder
        )
        head.addWidget(self.open_folder_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.log_toggle_button = Button(
            "查看分身日志", "secondary", "scroll-text", "sm", on_click=self._toggle_log
        )
        head.addWidget(self.log_toggle_button, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(head)

        self.log_box = Inset(self.maintenance_card)
        log_column = vbox(self.log_box, (12, 10, 12, 10), 6)
        self.log_text = Text("", "muted", wrap=True)
        self.log_text.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.log_scroll = QScrollArea(self.log_box)
        self.log_scroll.setWidgetResizable(True)
        self.log_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.log_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.log_scroll.setFixedHeight(150)
        holder = QWidget()
        holder.setObjectName("cloneLogHolder")
        holder_layout = vbox(holder, (0, 0, 4, 0), 0)
        holder_layout.addWidget(self.log_text)
        holder_layout.addStretch(1)
        self.log_scroll.setWidget(holder)
        self._apply_log_style()
        theme.on_theme_changed(self, self._apply_log_style)
        log_column.addWidget(self.log_scroll)
        self.log_box.hide()
        column.addWidget(self.log_box)
        self.body.addWidget(self.maintenance_card)

    def _apply_log_style(self) -> None:
        tk = theme.tokens()
        self.log_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QWidget#cloneLogHolder { background: transparent; }"
            "QScrollBar:vertical { background: transparent; width: 6px; margin: 0px; }"
            f"QScrollBar::handle:vertical {{ background: {tk['line2']}; border-radius: 3px;"
            " min-height: 20px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
        )

    # ------------------------------------------------------------ self check

    def _recheck(self) -> None:
        self._shown_sig = None
        self.refresh()

    def refresh(self) -> None:
        try:
            checks = list(clone_desktop.check_this_pc())
        except Exception as exc:
            checks = [clone_desktop.CloneCheck("自检", WARN, f"自动检测失败：{exc}", "")]
        if not checks:
            checks = _fallback_checks()
        try:
            conflicts = list(clone_desktop.main_session_conflicts())
        except Exception:
            conflicts = []

        password_text = ""
        microsoft: bool | None = None
        try:
            microsoft = clone_desktop.microsoft_account()
        except Exception:
            microsoft = None
        try:
            base = clone_desktop.password_text(microsoft)
        except Exception:
            if microsoft:
                base = "微软账号的密码，不是 PIN"
            elif microsoft is False:
                base = "这台电脑的本地开机密码，不是 PIN"
            else:
                base = "Windows 账户密码，不是 PIN"
        password_text = f"登录框中请填写：{base}。开机 PIN 码不能用于桌面分身登录。"

        conflict_names = tuple(
            str(item.get("name") or "") for item in conflicts if isinstance(item, dict)
        )
        conflict_names = tuple(dict.fromkeys(name for name in conflict_names if name))

        sig = (tuple(checks), conflict_names, password_text)
        if sig == self._shown_sig:
            return
        self._shown_sig = sig
        self.password_hint.set_text(password_text)

        while self.rows.count():
            item = self.rows.takeAt(0)
            child = item.widget() if item is not None else None
            if child is not None:
                child.setParent(None)
                child.deleteLater()
        self.fix_buttons = []
        for check in checks:
            self.rows.addWidget(self._check_row(check))

        if conflict_names:
            self.conflict_text.set_text(
                tf(
                    "主桌面正在运行 {names}，会占用 WeGame 单开与缓存锁；在桌面分身运行前请先关闭。",
                    names="、".join(conflict_names),
                )
            )
            self.conflict_row.show()
        else:
            self.conflict_text.set_text("")
            self.conflict_row.hide()
        self._place_rows()

    def _place_rows(self) -> None:
        layout = self.rows_box.layout()
        if layout is not None:
            layout.invalidate()
            layout.activate()
        self.rows_box.adjustSize()
        self.check_card.updateGeometry()

    def _check_row(self, check: Any) -> QWidget:
        tone = str(getattr(check, "tone", WARN) or WARN)
        row = QWidget(self.rows_box)
        line = hbox(row, (0, 5, 0, 5), 10)
        line.addWidget(
            StateIcon(STATE_BY_TONE.get(tone, "warn"), 17),
            0,
            Qt.AlignmentFlag.AlignTop,
        )
        label = Text(str(getattr(check, "label", "")), "muted", row, wrap=True)
        label.setFixedWidth(104)
        line.addWidget(label, 0, Qt.AlignmentFlag.AlignTop)
        line.addWidget(
            Text(str(getattr(check, "text", "")), "sub", row, wrap=True),
            1,
            Qt.AlignmentFlag.AlignTop,
        )
        action = str(getattr(check, "action", "") or "")
        if action:
            label_text = FIX_LABELS.get(action, action)
            button = Button(
                label_text,
                "primary",
                size="sm",
                parent=row,
                on_click=lambda a=action: self._fix(a),
            )
            line.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
            self.fix_buttons.append(button)
        return row

    # ------------------------------------------------------------ actions

    def _set_note(self, text: str, tone: str = "sub") -> None:
        self.note.set_role(tone)
        self.note.set_text(text)
        self.note.setVisible(bool(text))

    def _fix(self, action: str) -> bool:
        ok = False
        if action == "关闭主桌面冲突 WeGame":
            return self._close_conflicts()
        try:
            if action in ("第一次设定", "setup"):
                ok = bool(clone_desktop.run_setup())
                if ok:
                    self._set_note(
                        "已打开管理员确认窗口，请在 Windows 提示中点「是」；设定好后回到这页会自动更新检查结果。",
                        "sub",
                    )
                else:
                    self._set_note(
                        "未能启动第一次设定（可能缺少 setup.ps1 或系统不支持），请查看分身目录中的 setup.log。",
                        "warn",
                    )
            elif action in ("帮我打开", "帮我打开远程桌面服务", "enable_service"):
                ok = bool(clone_desktop.enable_remote_desktop_service())
                if ok:
                    self._set_note("「远程桌面服务」已经打开。", "sub")
                else:
                    self._set_note(
                        "未能打开远程桌面服务（Windows 确认框点了「否」或权限不足）。", "warn"
                    )
            elif action in ("帮我关掉", "帮我关掉仅限 Windows Hello", "turn_off_hello"):
                ok = bool(clone_desktop.turn_off_hello_only())
                if ok:
                    self._set_note("已关闭「仅限 Windows Hello 登录」，之后可用密码登录分身。", "sub")
                else:
                    self._set_note(
                        "未能关闭「仅限 Windows Hello 登录」（确认框点了「否」或权限不足）。",
                        "warn",
                    )
            else:
                self._set_note(tf("未知修复动作：{action}", action=action), "warn")
        except Exception as exc:
            self._set_note(tf("操作失败：{exc}", exc=exc), "warn")
        self._recheck()
        return ok

    def _close_conflicts(self) -> bool:
        try:
            closed = list(clone_desktop.close_main_session_conflicts())
        except Exception as exc:
            self._set_note(tf("关闭主桌面冲突失败：{exc}", exc=exc), "warn")
            self._recheck()
            return False
        if closed:
            self._set_note(
                tf("已关闭主桌面冲突进程：{names}", names="、".join(closed)), "sub"
            )
        else:
            self._set_note("没有可关闭的冲突进程（可能已关闭，或需要管理员权限）。", "warn")
        self._recheck()
        return bool(closed)

    def _open_folder(self) -> None:
        try:
            clone_desktop.open_clone_folder()
        except Exception:
            pass

    def _toggle_log(self) -> None:
        if self.log_box.isVisible():
            self.log_box.hide()
            self.log_toggle_button.set_label("查看分身日志")
            self.log_toggle_button.set_icon_name("scroll-text")
            return
        try:
            tail = str(clone_desktop.read_log_tail(clone_desktop.VIEWER_LOG, max_chars=3000) or "")
        except Exception:
            tail = ""
        self.log_text.set_text(
            tail.strip() if tail.strip() else tf("暂无分身日志（{path}）", path=clone_desktop.VIEWER_LOG)
        )
        self.log_box.show()
        self.log_toggle_button.set_label("收起分身日志")
        self.log_toggle_button.set_icon_name("chevron-up")

    def _on_setup(self) -> None:
        self._fix("第一次设定")

    def _on_run_clone(self) -> None:
        try:
            if clone_desktop.in_clone():
                self._set_note("当前已经在桌面分身内部运行。", "sub")
                return
        except Exception:
            pass
        try:
            conflicts = list(clone_desktop.main_session_conflicts())
        except Exception:
            conflicts = []
        if conflicts:
            names = "、".join(
                dict.fromkeys(str(item.get("name") or "") for item in conflicts)
            )
            self._set_note(
                tf(
                    "检测到主桌面正在运行 {names}，请先点下方「关闭主桌面冲突 WeGame」或手动关闭后再试。",
                    names=names,
                ),
                "warn",
            )
            self._recheck()
            return
        try:
            if self._controller is not None and hasattr(
                self._controller, "launch_in_clone_desktop"
            ):
                outcome = self._controller.launch_in_clone_desktop(
                    launch_tool=True,
                    task_name=data.DAILY_TASK_NAME,
                    run_mode="incomplete",
                    conflict_policy="ignore",
                )
                message = str(getattr(outcome, "message", "") or "")
                self._set_note(message, "sub" if getattr(outcome, "ok", False) else "warn")
            else:
                from yes_nk.gui.shell import clone_flow

                ok, message = clone_flow.open_clone_for_task(
                    data.DAILY_TASK_NAME, run_mode="incomplete"
                )
                self._set_note(message, "sub" if ok else "warn")
        except Exception as exc:
            self._set_note(tf("启动桌面分身失败：{exc}", exc=exc), "warn")
        self._recheck()

    def _on_end(self) -> None:
        try:
            running = bool(clone_desktop.viewer_running())
            opened = bool(clone_desktop.clone_open())
            try:
                from yes_nk.gui.shell import clone_flow

                remote = clone_flow.busy_in_clone()
            except Exception:
                remote = False
        except Exception:
            running = opened = remote = False
        if running or opened or remote:
            try:
                ok = bool(clone_desktop.end_clone())
            except Exception:
                ok = False
            self._set_note(
                "已结束桌面分身并关闭其窗口。"
                if ok
                else "结束桌面分身超时或当前没有运行中的分身。",
                "sub" if ok else "warn",
            )
        else:
            try:
                ok = bool(clone_desktop.run_setup(undo=True))
            except Exception:
                ok = False
            self._set_note(
                "已打开还原脚本，请在管理员确认框点「是」以恢复桌面分身改动过的系统设定。"
                if ok
                else "未能启动还原脚本，请查看分身目录中的 setup.log。",
                "sub" if ok else "warn",
            )
        self._recheck()


__all__ = ["CloneGuidePage", "QuestionCard"]
