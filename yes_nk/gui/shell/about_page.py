"""关于页：版本信息 Hero 卡片、免费开源防倒卖警示、可折叠更新日志与开源致谢。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFrame, QGridLayout, QScrollArea, QWidget

from yes_nk import __version__
from yes_nk.config import RESOURCE_ROOT
from yes_nk.gui import theme
from yes_nk.gui.shell import update_notes
from yes_nk.gui.shell.page import Page, pill, set_pill
from yes_nk.gui.shell.progress_button import ProgressButton
from yes_nk.gui.shell.widgets import (
    Alert,
    Button,
    Card,
    IconLabel,
    IconTile,
    Picture,
    Separator,
    Text,
    clear_layout,
    hbox,
    set_prop,
    t,
    vbox,
)

ICON_FILE = RESOURCE_ROOT / "assets" / "icon.png"
PROJECT_URL = "https://github.com/smellyb/yes-nk"
ISSUES_URL = "https://github.com/smellyb/yes-nk/issues"

SCAM_TITLE = "完全免费开源 · 谨防倒卖代挂"
SCAM_NOTICE = (
    "本工具永久免费并开源发布于 GitHub。如果你是从任何攻略网、第三方下载站、电商平台或"
    "代挂群付费购买获得，均属被骗且存在盗号/木马风险，请立即删除并仅从官方 GitHub 仓库下载。"
)

NOTICE_LINES = (
    "工具免费、开源，不设任何付费解锁、卡密或代挂收费功能。",
    "非游戏官方客户端插件，与游戏开发商及运营方无关。",
    "自动化操作请遵守游戏规范，请自行评估并承担使用风险。",
)


@dataclass(frozen=True)
class Credit:
    name: str
    who: str
    what: str
    url: str


CREDITS: tuple[Credit, ...] = (
    Credit("YES-BD2", "nobell001", "统一设计语言、软阴影卡片与 Shell 交互参考", "https://github.com/nobell001/YES-BD2"),
    Credit("ok-script", "ok-oldking", "底层图像识别、OCR 与一键更新框架", "https://github.com/ok-oldking/ok-script"),
    Credit("MaaNikke", "Shinarin", "NIKKE 日常任务流程与任务设计参考", "https://github.com/Shinarin/MaaNikke"),
    Credit("ChildStream", "mattxslv", "Windows 桌面分身串流窗口方案", "https://github.com/mattxslv/childstream"),
    Credit("Lucide Icons", "Lucide Contributors", "全套开源线性矢量 SVG 图标 (ISC)", "https://lucide.dev"),
    Credit("OnnxOCR / PP-OCRv5", "ok-oldking", "本地离线文字识别引擎", "https://github.com/ok-oldking/OnnxOCR"),
)


def open_url(url: str) -> None:
    if url:
        QDesktopServices.openUrl(QUrl(url))


class LinkRow(QWidget):
    """致谢与外部链接行：左侧圆底图标 + 名称与作者 + 说明 + 右侧箭头。"""

    def __init__(
        self,
        icon_name: str,
        title: str,
        who: str,
        sub: str,
        url: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.url = url
        layout = hbox(self, (4, 8, 4, 8), 10)
        tile = IconTile(icon_name, 30, 15)
        tile.follow_hover(self)
        layout.addWidget(tile, 0, Qt.AlignmentFlag.AlignVCenter)

        texts = vbox(None, (0, 0, 0, 0), 1)
        top = hbox(None, (0, 0, 0, 0), 6)
        top.addWidget(Text(title, "h3", elide=True))
        if who:
            top.addWidget(Text(who, "muted", elide=True))
        top.addStretch(1)
        texts.addLayout(top)
        texts.addWidget(Text(sub, "muted", wrap=True))
        layout.addLayout(texts, 1)

        layout.addWidget(IconLabel("chevron-right", 16, "ink3"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(url)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(
            event.position().toPoint()
        ):
            open_url(self.url)
        super().mouseReleaseEvent(event)


class NotesBox(Card):
    """可折叠、可滚动的人话更新日志卡片。"""

    MAX_LIST_HEIGHT = 240

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._expanded = True
        column = vbox(self, (16, 12, 12, 12), 8)

        head = hbox(None, (0, 0, 0, 0), 8)
        head.addWidget(IconTile("sparkles", 28, 14, kind="claim"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.title = Text("", "h3", elide=True)
        head.addWidget(self.title, 1)
        self.toggle_btn = Button(
            "收起", "flat", "chevron-up", "sm", on_click=self.toggle_expanded
        )
        head.addWidget(self.toggle_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addLayout(head)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.scroll.viewport().setStyleSheet("background: transparent;")
        self.holder = QWidget()
        self.holder.setStyleSheet("background: transparent;")
        self.lines = vbox(self.holder, (0, 0, 6, 0), 6)
        self.scroll.setWidget(self.holder)
        column.addWidget(self.scroll)

    def toggle_expanded(self) -> None:
        self._expanded = not self._expanded
        self.scroll.setVisible(self._expanded)
        self.toggle_btn.set_label("收起" if self._expanded else "展开")
        self.toggle_btn.set_icon_name("chevron-up" if self._expanded else "chevron-down")

    def is_expanded(self) -> bool:
        return self._expanded

    def set_notes(self, title: str, lines: list[str]) -> None:
        self.title.set_text(title)
        clear_layout(self.lines)
        for line in lines:
            row = hbox(None, (0, 0, 0, 0), 8)
            dot = Text("•")
            dot.setAlignment(Qt.AlignmentFlag.AlignTop)
            row.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(Text(line, "sub", wrap=True), 1)
            self.lines.addLayout(row)
        self._fit()

    def _fit(self) -> None:
        width = max(240, self.scroll.viewport().width() or self.width())
        wanted = (
            self.lines.heightForWidth(width)
            if self.lines.hasHeightForWidth()
            else self.lines.sizeHint().height()
        )
        if wanted < 0:
            wanted = self.lines.sizeHint().height()
        self.scroll.setFixedHeight(max(32, min(wanted + 4, self.MAX_LIST_HEIGHT)))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()


class AboutPage(Page):
    """关于页面：Hero 卡片、免费开源防倒卖 Alert、可折叠更新日志、使用须知与开源致谢。"""

    interval = 5000

    def __init__(
        self,
        window: Any = None,
        sidebar: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__("shellAbout", "关于", "版本信息、开源声明、更新日志与致谢", parent)
        self._window = window
        self._sidebar = sidebar
        self.update_card: Any = None
        self._checking = False

        self._build_hero()
        self._build_scam_notice()
        self._build_version_change()
        self._build_notice()
        self._build_credits()
        self.body.addStretch(1)

    def _section(self, title: str):
        self.body.addWidget(Text(title, "eyebrow"))
        card = Card()
        column = vbox(card, (16, 10, 16, 10), 0)
        self.body.addWidget(card)
        return column

    def _build_hero(self) -> None:
        self.body.addWidget(Text("版本", "eyebrow"))
        pair = QWidget()
        cards = hbox(pair, (0, 0, 0, 0), 14)
        self.body.addWidget(pair)

        # 左卡：YES-NK 品牌 + GitHub 仓库入口
        tool = Card()
        left = vbox(tool, (18, 16, 18, 12), 10)
        cards.addWidget(tool, 2)

        top = hbox(None, (0, 0, 0, 0), 12)
        if ICON_FILE.exists():
            logo: QWidget = Picture(str(ICON_FILE), radius=14)
            logo.setFixedSize(52, 52)
        else:
            logo = IconTile("sparkles", 52, 24, kind="claim")
        top.addWidget(logo, 0, Qt.AlignmentFlag.AlignVCenter)

        names = vbox(None, (0, 0, 0, 0), 2)
        names.addWidget(Text("YES-NK", "h1"))
        names.addWidget(Text("胜利女神：新的希望 自动日常", "muted", elide=True))
        top.addLayout(names, 1)
        left.addLayout(top)
        left.addStretch(1)
        left.addWidget(Separator())

        gh_row = hbox(None, (0, 4, 0, 0), 8)
        self.github_button = Button(
            "GitHub 仓库",
            "secondary",
            "code",
            "sm",
            on_click=lambda: open_url(PROJECT_URL),
        )
        self.issue_button = Button(
            "反馈建议",
            "ghost",
            "external-link",
            "sm",
            on_click=lambda: open_url(ISSUES_URL),
        )
        gh_row.addWidget(self.github_button)
        gh_row.addWidget(self.issue_button)
        gh_row.addStretch(1)
        left.addLayout(gh_row)

        # 右卡：当前版本与更新检查
        update = Card()
        right = vbox(update, (18, 16, 18, 12), 10)
        cards.addWidget(update, 3)

        head = hbox(None, (0, 0, 0, 0), 8)
        head.addWidget(IconLabel("ticket", 16, "ink3"), 0, Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(Text("当前版本", "sub"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.version_text = pill(f"v{__version__}", "run")
        head.addWidget(self.version_text, 0, Qt.AlignmentFlag.AlignVCenter)
        self.update_pill = pill()
        self.update_pill.hide()
        head.addWidget(self.update_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        right.addLayout(head)

        state = hbox(None, (0, 0, 0, 0), 8)
        self.status_icon = IconLabel("circle-check", 18, "ok", 2.1)
        self.status_text = Text("开源版内置状态：无需激活，可直接从 GitHub 获取最新发行版", "sub", wrap=True)
        state.addWidget(self.status_icon, 0, Qt.AlignmentFlag.AlignTop)
        state.addWidget(self.status_text, 1, Qt.AlignmentFlag.AlignVCenter)
        self.check_button = ProgressButton(
            "检查更新", "primary", "refresh-cw", on_click=self.check_for_updates
        )
        state.addWidget(self.check_button, 0, Qt.AlignmentFlag.AlignVCenter)
        right.addLayout(state)

        self.error_text = Text("", "bad", wrap=True)
        self.error_text.hide()
        right.addWidget(self.error_text)

        card = getattr(getattr(self._window, "about_tab", None), "update_card", None)
        if card is None:
            self.check_button.hide()
            return
        self.update_card = card
        card.setParent(update)
        card.hide()
        self._hook_update_card(card)

    def _build_scam_notice(self) -> None:
        self.scam_box = Alert("warn")
        row = hbox(self.scam_box, (14, 12, 14, 12), 10)
        row.addWidget(IconLabel("shield", 22, "warn", 2.1), 0, Qt.AlignmentFlag.AlignTop)
        texts = vbox(None, (0, 0, 0, 0), 2)
        texts.addWidget(Text(SCAM_TITLE, "h3"))
        self.scam_text = Text(SCAM_NOTICE, "warn", wrap=True)
        texts.addWidget(self.scam_text)
        row.addLayout(texts, 1)
        self.body.addWidget(self.scam_box)

    def _build_version_change(self) -> None:
        self._notes = update_notes.load()
        self.notes_label = Text("更新日志", "eyebrow")
        self.body.addWidget(self.notes_label)
        self.notes_box = NotesBox()
        self.body.addWidget(self.notes_box)

        latest = update_notes.latest_release()
        notes = update_notes.notes_between(self._notes, None, f"v{__version__}") or list(
            latest.notes
        )
        self.notes_box.set_notes(f"{latest.version} · {latest.title}", notes)

    def _build_notice(self) -> None:
        column = self._section("使用须知")
        column.setContentsMargins(18, 12, 18, 12)
        column.setSpacing(6)
        for line in NOTICE_LINES:
            row = hbox(None, (0, 0, 0, 0), 8)
            row.addWidget(Text("•", "sub"), 0, Qt.AlignmentFlag.AlignTop)
            row.addWidget(Text(t(line), "sub", wrap=True), 1)
            column.addLayout(row)

    def _build_credits(self) -> None:
        column = self._section("致谢（参考或使用了以下开源项目）")
        grid_host = QWidget()
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(0)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)

        self.credit_rows: list[LinkRow] = []
        rows = (len(CREDITS) + 1) // 2
        for index, credit in enumerate(CREDITS):
            line, col = divmod(index, 2)
            row = LinkRow("star", credit.name, credit.who, credit.what, credit.url)
            self.credit_rows.append(row)
            grid.addWidget(row, line * 2, col)
            if line < rows - 1:
                grid.addWidget(Separator(), line * 2 + 1, col)
        column.addWidget(grid_host)

    # -------------------------------------------------------- ok-script UpdateCard hook

    def _hook_update_card(self, card: Any) -> None:
        def after(name: str, follow) -> None:
            original = getattr(card, name, None)
            if not callable(original):
                return

            def wrapped(*args, **kwargs):
                result = original(*args, **kwargs)
                follow(*args, **kwargs)
                return result

            setattr(card, name, wrapped)

        after("_set_status", self._show_status)
        try:
            card.check_started.connect(self._check_started)
            card.update_available_changed.connect(self._update_available)
        except Exception:
            pass

    def _show_status(self, message: str = "", error: bool = False, *_args: Any) -> None:
        text = str(message or "")
        if self._checking:
            self._checking = False
            self.check_button.finish(not error)
        if error:
            self.status_text.hide()
            self.status_icon.hide()
            self.error_text.set_text(text)
            self.error_text.setVisible(bool(text))
            return
        self.error_text.hide()
        set_prop(self.status_text, "role", "ok")
        self.status_text.set_text(text)
        self.status_text.setVisible(bool(text))
        self.status_icon.setVisible(bool(text))

    def _update_available(self, available: bool) -> None:
        set_pill(self.update_pill, "有新版本" if available else "", "run" if available else None)
        if self._sidebar is not None and "about" in getattr(self._sidebar, "items", {}):
            self._sidebar.items["about"].set_badge("新" if available else "")

    def _check_started(self) -> None:
        self._checking = True
        self.check_button.start()

    def check_for_updates(self) -> None:
        if self.check_button.working():
            return
        if self.update_card is not None and hasattr(self.update_card, "check_for_updates"):
            self.update_card.check_for_updates()
