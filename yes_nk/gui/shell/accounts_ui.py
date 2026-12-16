"""多账号管理界面（对齐 YES-BD2 accounts_ui，基于 ``yes_nk.utils.accounts``）。

- :class:`Avatar` 圆形头像（图片或首字母/编号圆片）；
- :class:`AccountCard` 设置页内的当前账号卡片；
- :class:`AccountsDialog` 居中模态管理浮窗：列表中行内改名、切换、两步确认删除、新增账号，
  以及账号文件损坏/占用时的醒目 ``Alert`` 与切换账号后的 WeGame / NIKKE 同步提醒。
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QLineEdit, QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell import icons
from yes_nk.gui.shell.floating import Floating, Panel
from yes_nk.gui.shell.run_confirm import HeroIcon
from yes_nk.gui.shell.widgets import (
    Alert,
    Button,
    Card,
    IconTile,
    Inset,
    Separator,
    Text,
    hbox,
    mix,
    set_prop,
    t,
    tf,
    vbox,
)
from yes_nk.utils import accounts

AVATAR_PIXELS = 256
DELETE_DISARM_MS = 4000

UNREADABLE_TEXT = {
    accounts.BROKEN: "账号列表文件损坏（已备份为 accounts.json.corrupt）。请修复或删除 configs/accounts.json 后点击刷新。",
    accounts.BUSY: "账号列表文件正被其他程序（如杀毒扫描或分身进程）占用，暂时读不到完整列表，请稍后点击「刷新」。",
}


def display_name(account: accounts.Account) -> str:
    """账号展示名：为空时回退为「账号 N」。"""
    name = str(getattr(account, "name", "") or "").strip()
    return name or tf("账号 {n}", n=getattr(account, "id", ""))


_pictures: dict[str, QPixmap] = {}


def _picture(account: accounts.Account) -> QPixmap | None:
    path = accounts.avatar_path(account)
    if path is None:
        return None
    key = str(path)
    if key not in _pictures:
        image = QImage(key)
        if image.isNull():
            return None
        side = min(image.width(), image.height())
        square = image.copy(
            (image.width() - side) // 2, (image.height() - side) // 2, side, side
        )
        _pictures[key] = QPixmap.fromImage(
            square.scaled(
                AVATAR_PIXELS,
                AVATAR_PIXELS,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )
    return _pictures[key]


class _ThemeEdit(QLineEdit):
    """主题令牌圆角输入框。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(theme.size("control_md"))
        self._apply_theme()
        theme.on_theme_changed(self, self._apply_theme)

    def _apply_theme(self) -> None:
        tk = theme.tokens()
        radius = int(theme.size("corner_small"))
        self.setStyleSheet(
            f"QLineEdit {{ background: {tk['well']}; color: {tk['ink']};"
            f" border: 1px solid {tk['line2']}; border-radius: {radius}px;"
            f" padding: 0px 12px; font-size: {theme.size('text_md')}px; }}"
            f"QLineEdit:focus {{ border-color: {tk['primary']}; }}"
        )


class Avatar(QWidget):
    """圆形头像：有设置图片时等比裁剪，否则绘制首字母/编号渐变圆片。"""

    def __init__(
        self,
        size: int = 36,
        parent: QWidget | None = None,
        on_click: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._account: accounts.Account | None = None
        self._on_click = on_click
        self._colour: QColor | None = None
        self._letter = ""
        self.setCursor(
            Qt.CursorShape.PointingHandCursor if on_click is not None else Qt.CursorShape.ArrowCursor
        )
        theme.on_theme_changed(self, self.update)

    def set_account(self, account: accounts.Account) -> None:
        self._account = account
        self.update()

    def set_colour(self, colour: QColor | None) -> None:
        self._colour = colour
        self.update()

    def set_letter(self, letter: str) -> None:
        self._letter = letter
        self.update()

    def mouseReleaseEvent(self, event) -> None:
        if self._on_click is not None and self.rect().contains(event.position().toPoint()):
            self._on_click()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        if self._account is None:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        side = float(self.width())
        rect = QRectF(0, 0, side, side)
        clip = QPainterPath()
        clip.addEllipse(rect)
        painter.setClipPath(clip)
        picture = _picture(self._account)
        if picture is not None:
            painter.drawPixmap(rect.toRect(), picture)
            return
        gradient = QLinearGradient(rect.topLeft(), rect.bottomRight())
        base = self._colour or theme.color("primary")
        gradient.setColorAt(0.0, mix(base, theme.color("on_primary"), 0.22))
        gradient.setColorAt(1.0, base)
        painter.fillRect(rect, gradient)
        letter = self._letter or self._account.name[:1] or self._account.id
        font = QFont(self.font())
        font.setPixelSize(max(9, round(side * 0.46)))
        font.setBold(False)
        painter.setFont(font)
        painter.setPen(theme.color("on_primary"))
        text = str(letter).upper()
        ink = QFontMetricsF(font).tightBoundingRect(text)
        painter.drawText(
            QPointF(rect.center().x() - ink.center().x(), rect.center().y() - ink.center().y()),
            text,
        )


class AccountCard(Card):
    """设置页内的当前账号卡片：头像 + 名称 + 账号数 + 「管理账号」按钮。"""

    def __init__(
        self,
        on_manage: Callable[[], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._on_manage = on_manage
        row = hbox(self, (16, 12, 16, 12), 12)
        self.avatar = Avatar(38, self)
        row.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = vbox(None, (0, 0, 0, 0), 2)
        self.name_label = Text("", "h3", elide=True)
        self.sub_label = Text("", "muted", elide=True)
        texts.addWidget(self.name_label)
        texts.addWidget(self.sub_label)
        row.addLayout(texts, 1)
        self.badge = Text("当前使用", "pill")
        self.badge.setProperty("tone", "run")
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.manage_button = Button(
            "管理账号", "secondary", "users-round", "sm", on_click=self._manage
        )
        row.addWidget(self.manage_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.refresh()

    def _manage(self) -> None:
        if callable(self._on_manage):
            self._on_manage()
            self.refresh()
            return
        dialog = AccountsDialog(self.window())
        dialog.switched.connect(lambda _id: self.refresh())
        dialog.exec()
        self.refresh()

    def set_sub(self, text: str) -> None:
        self.sub_label.set_text(text)

    def refresh(self) -> None:
        try:
            account = accounts.current()
            total = len(accounts.accounts())
        except Exception:
            self.name_label.set_text("账号不可用")
            self.sub_label.set_text("账号列表读取失败")
            return
        self.avatar.set_account(account)
        name = display_name(account)
        self.name_label.set_text(name)
        self.sub_label.set_text(
            tf("当前账号 · 共 {n} 个账号（最多 {m} 个）", n=total, m=accounts.MAX_ACCOUNTS)
        )


class AccountRow(QWidget):
    """管理列表中的单行账号：头像 + 行内名称输入 + 当前徽标/切换 + 两步删除。"""

    switch_requested = Signal(str)
    delete_requested = Signal(str)
    renamed = Signal(str, str)

    def __init__(self, account: accounts.Account, current_id: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.account = account
        self.current = account.id == current_id
        self._armed = False
        self._disarm_timer = QTimer(self)
        self._disarm_timer.setSingleShot(True)
        self._disarm_timer.timeout.connect(self._disarm)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

        row = hbox(self, (10, 6, 8, 6), 10)
        self.avatar = Avatar(38, self)
        self.avatar.set_account(account)
        row.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignVCenter)

        self.name_edit = _ThemeEdit(self)
        self.name_edit.setText(account.name)
        self.name_edit.setPlaceholderText(tf("账号 {n}", n=account.id))
        self.name_edit.setMaxLength(20)
        self.name_edit.editingFinished.connect(self._save_name)
        row.addWidget(self.name_edit, 1)

        if self.current:
            self.badge = Text("当前使用", "pill")
            self.badge.setProperty("tone", "run")
            self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            row.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignVCenter)
            self.switch_button = Button(
                "当前", "secondary", "check", "sm", on_click=self._request_switch
            )
            self.switch_button.setEnabled(False)
        else:
            self.badge = None
            self.switch_button = Button(
                "切换", "primary", "arrow-left-right", "sm", on_click=self._request_switch
            )
        self.switch_button.setToolTip(t("切换工具记录到该账号；请同时在 WeGame / NIKKE 切到同一账号"))
        row.addWidget(self.switch_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.delete_button = Button("", "ghost", "trash-2", "sm", on_click=self._delete_clicked)
        self.delete_button.setFixedWidth(32)
        if account.id == accounts.FIRST_ID:
            self.delete_button.setEnabled(False)
            self.delete_button.setToolTip(t("默认账号保存原始记录，不能删除"))
        elif self.current:
            self.delete_button.setEnabled(False)
            self.delete_button.setToolTip(t("正在使用的账号不能删除，请先切换到其他账号"))
        else:
            self.delete_button.setToolTip(t("删除这个账号及其全部记录（需再点一次确认）"))
        row.addWidget(self.delete_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self.note = Text("", "muted", elide=True)
        self.note.hide()

    def _request_switch(self) -> None:
        if not self.current:
            self.switch_requested.emit(self.account.id)

    def _save_name(self) -> None:
        name = str(self.name_edit.text() or "").strip()[:20]
        if name == self.account.name:
            return
        try:
            accounts.rename(self.account.id, name)
        except Exception:
            self.name_edit.setText(self.account.name)
            return
        self.account = accounts.Account(self.account.id, name, self.account.avatar)
        self.renamed.emit(self.account.id, name)

    def _delete_clicked(self) -> None:
        if not self._armed:
            self._armed = True
            self.delete_button.set_label("确认删除？")
            old_width = self.delete_button.width()
            self.delete_button.setFixedWidth(max(84, self.delete_button.sizeHint().width() + 8))
            if self.delete_button.width() == old_width:
                self.delete_button.adjustSize()
            self._disarm_timer.start(DELETE_DISARM_MS)
            return
        self._disarm_timer.stop()
        self._armed = False
        self.delete_requested.emit(self.account.id)

    def _disarm(self) -> None:
        if not self._armed:
            return
        self._armed = False
        self.delete_button.set_label("")
        self.delete_button.setFixedWidth(32)
        self.delete_button.set_icon_name("trash-2")

    def paintEvent(self, _event) -> None:
        if not self.current:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("row_on"))
        painter.drawRoundedRect(QRectF(self.rect()), float(theme.radius()) - 4, float(theme.radius()) - 4)


class AccountsDialog(Floating):
    """多账号管理浮窗（居中模态）。"""

    PANEL_WIDTH = 580 - 2 * Panel.SHADOW
    MARGIN = 48
    PAD = (24, 20)
    SPACING = 12

    switched = Signal(str)
    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.account_rows: list[AccountRow] = []
        self.rows_layout: Any = None

        column = self.column
        head = hbox(None, (0, 0, 0, 0), 12)
        head.addWidget(HeroIcon("users-round", 40), 0, Qt.AlignmentFlag.AlignTop)
        titles = vbox(None, (0, 0, 0, 0), 2)
        titles.addWidget(Text("多账号管理", "h1"))
        titles.addWidget(
            Text(
                "每个账号各自保存日常完成记录、任务勾选、报表与每周进度；切换设置全局共用。",
                "sub",
                wrap=True,
            )
        )
        head.addLayout(titles, 1)
        self.refresh_button = Button("刷新", "ghost", "refresh-cw", "sm", on_click=self.refresh)
        head.addWidget(self.refresh_button, 0, Qt.AlignmentFlag.AlignTop)
        self.close_button = Button("", "ghost", "x", on_click=self.accept)
        self.close_button.setFixedSize(32, 32)
        head.addWidget(self.close_button, 0, Qt.AlignmentFlag.AlignTop)
        column.addLayout(head)

        self.unreadable_alert = Alert("bad", self.panel)
        unreadable_row = hbox(self.unreadable_alert, (14, 10, 14, 10), 10)
        unreadable_row.addWidget(
            IconTile("circle-x", 26, 14, kind="plain"), 0, Qt.AlignmentFlag.AlignTop
        )
        self.unreadable_text = Text("", "bad", wrap=True)
        unreadable_row.addWidget(self.unreadable_text, 1)
        self.unreadable_alert.hide()
        column.addWidget(self.unreadable_alert)

        self.current_box = Inset(self.panel)
        current_row = hbox(self.current_box, (12, 8, 12, 8), 10)
        current_row.addWidget(Text("当前账号", "muted"), 0, Qt.AlignmentFlag.AlignVCenter)
        self.current_avatar = Avatar(26, self.current_box)
        current_row.addWidget(self.current_avatar, 0, Qt.AlignmentFlag.AlignVCenter)
        self.current_name_label = Text("", "h3", elide=True)
        current_row.addWidget(self.current_name_label, 1)
        self.current_pill = Text("当前使用", "pill")
        self.current_pill.setProperty("tone", "run")
        self.current_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        current_row.addWidget(self.current_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        self.account_count_pill = Text("", "pill")
        self.account_count_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        current_row.addWidget(self.account_count_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addWidget(self.current_box)

        self.reminder = Alert("info", self.panel)
        reminder_row = hbox(self.reminder, (14, 10, 14, 10), 10)
        reminder_row.addWidget(IconTile("arrow-left-right", 26, 14, kind="plain"), 0, Qt.AlignmentFlag.AlignTop)
        self.reminder_text = Text("", "sub", wrap=True)
        reminder_row.addWidget(self.reminder_text, 1)
        self.reminder.hide()
        column.addWidget(self.reminder)

        self.note = Text("", "warn", wrap=True)
        self.note.hide()
        column.addWidget(self.note)

        rows_holder = QWidget(self.panel)
        rows_holder.setObjectName("accountsRows")
        self.rows_layout = vbox(rows_holder, (0, 0, 0, 0), 4)
        self.rows_box = rows_holder
        column.addWidget(rows_holder)

        add_box = Inset(self.panel)
        add_row = hbox(add_box, (12, 10, 12, 10), 8)
        self.add_edit = _ThemeEdit(add_box)
        self.add_edit.setPlaceholderText(t("新账号名称（可留空，自动编号）"))
        self.add_edit.setMaxLength(20)
        self.add_edit.returnPressed.connect(self._add_account)
        add_row.addWidget(self.add_edit, 1)
        self.add_button = Button("新增账号", "primary", "plus", "sm", on_click=self._add_account)
        add_row.addWidget(self.add_button, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addWidget(add_box)

        hint = Inset(self.panel)
        hint_row = hbox(hint, (12, 9, 12, 9), 8)
        hint_row.addWidget(
            Text(
                "切换只改变工具使用的记录目录；请同时在 WeGame 与 NIKKE 游戏中切换到同一账号后再运行。",
                "muted",
                wrap=True,
            ),
            1,
        )
        column.addWidget(hint)

        buttons = hbox(None, (0, 4, 0, 0), 8)
        buttons.addStretch(1)
        self.done_button = Button("完成", "primary", on_click=self.accept)
        buttons.addWidget(self.done_button)
        column.addLayout(buttons)

        self.refresh()

    # ------------------------------------------------------------ state

    def _say(self, text: str, tone: str = "warn") -> None:
        self.note.set_text(text)
        self.note.setVisible(bool(text))
        set_prop(self.note, "role", tone)

    def _say_reminder(self, text: str) -> None:
        self.reminder_text.set_text(text)
        self.reminder.setVisible(bool(text))

    def refresh(self) -> None:
        try:
            problem = accounts.unreadable()
            known = accounts.accounts()
            current = accounts.current()
            current_id = current.id
        except Exception:
            problem = accounts.BUSY
            known = []
            current = None
            current_id = ""

        if problem:
            self.unreadable_text.set_text(
                UNREADABLE_TEXT.get(problem, "账号列表暂时无法读取，请稍后重试。")
            )
            self.unreadable_alert.show()
        else:
            self.unreadable_alert.hide()

        if current is not None:
            self.current_avatar.set_account(current)
            self.current_name_label.set_text(display_name(current))
        else:
            self.current_name_label.set_text("—")
        self.account_count_pill.set_text(
            tf("{n} / {m}", n=len(known), m=accounts.MAX_ACCOUNTS)
        )

        while self.rows_layout.count():
            item = self.rows_layout.takeAt(0)
            child = item.widget() if item is not None else None
            if child is not None:
                child.setParent(None)
                child.deleteLater()
        self.account_rows = []
        for index, account in enumerate(known):
            if index:
                self.rows_layout.addWidget(Separator(self.rows_box, indent=48))
            row = AccountRow(account, current_id, self.rows_box)
            row.switch_requested.connect(self._switch)
            row.delete_requested.connect(self._delete)
            row.renamed.connect(self._renamed)
            self.rows_layout.addWidget(row)
            self.account_rows.append(row)

        full = len(known) >= accounts.MAX_ACCOUNTS
        self.add_button.setEnabled(not full)
        self.add_button.set_label("已达上限" if full else "新增账号")
        if full:
            self.add_edit.setPlaceholderText(
                tf("最多 {n} 个账号", n=accounts.MAX_ACCOUNTS)
            )
        else:
            self.add_edit.setPlaceholderText(t("新账号名称（可留空，自动编号）"))
        self._place()

    def _after_change(self) -> None:
        self.refresh()
        self.changed.emit()

    def _switch(self, account_id: str) -> None:
        try:
            from yes_nk.gui.shell import data

            if data.busy():
                self._say("有任务正在运行，请先停止后再切换账号。")
                return
        except Exception:
            pass
        try:
            changed = accounts.switch(account_id)
        except accounts.AccountError:
            self._say("找不到这个账号，可能已被删除，请点击刷新。")
            self.refresh()
            return
        except Exception:
            self._say("切换账号失败，账号列表文件可能被占用，请稍后重试。")
            return
        if not changed:
            return
        current = accounts.current()
        name = display_name(current)
        self._say("")
        self._say_reminder(
            tf(
                "已切换到「{name}」。请同时在 WeGame 与 NIKKE 游戏中切换到同一账号后再开始运行。",
                name=name,
            )
        )
        self.switched.emit(current.id)
        self.refresh()

    def _delete(self, account_id: str) -> None:
        try:
            accounts.delete(account_id)
        except accounts.AccountError as exc:
            reason = str(exc)
            if reason == "first":
                self._say("默认账号保存着原始记录，不能删除。")
            elif reason == "current":
                self._say("正在使用的账号不能删除，请先切换到其他账号。")
            else:
                self._say("删除失败，请稍后重试。")
            return
        except Exception:
            self._say("删除失败，请稍后重试。")
            return
        self._say("已删除账号及其记录。", "muted")
        self._say_reminder("")
        self._after_change()

    def _renamed(self, _account_id: str, _name: str) -> None:
        self.refresh()
        self._say("已保存账号名称。", "muted")
        self.changed.emit()

    def _add_account(self) -> None:
        name = str(self.add_edit.text() or "").strip()
        try:
            account = accounts.add(name)
        except accounts.AccountError as exc:
            if str(exc) == "full":
                self._say(tf("最多只能添加 {n} 个账号。", n=accounts.MAX_ACCOUNTS))
            else:
                self._say("新增账号失败，请稍后重试。")
            return
        except Exception:
            self._say("新增账号失败，账号列表文件可能被占用。")
            return
        self.add_edit.setText("")
        self._say(tf("已新增「{name}」，点击右侧「切换」即可开始使用。", name=display_name(account)), "muted")
        self._say_reminder("")
        self._after_change()

    def mouseReleaseEvent(self, event) -> None:
        if not self.panel.geometry().contains(event.position().toPoint()):
            self.reject()
        super().mouseReleaseEvent(event)


ManageDialog = AccountsDialog
AccountAvatar = Avatar

__all__ = [
    "AccountAvatar",
    "AccountCard",
    "AccountRow",
    "AccountsDialog",
    "Avatar",
    "ManageDialog",
    "display_name",
]
