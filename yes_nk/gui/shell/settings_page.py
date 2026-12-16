"""设置页面：外观、运行方式与拟人安全、桌面护航、通知/定时/多账号、游戏路径与 1080p 适配、桌面分身维护、日志与开发者工具。"""

from __future__ import annotations

from collections.abc import Callable
import importlib
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

from PySide6.QtCore import QMetaMethod, QTimer, Qt, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QFileDialog, QLineEdit, QScrollArea, QWidget

from yes_nk.config import LOGS_DIR, PROJECT_ROOT
from yes_nk.gui import theme
from yes_nk.gui.shell import motion, schedule_ui
from yes_nk.gui.shell.page import Page
from yes_nk.gui.shell.widgets import (
    Button,
    Card,
    IconLabel,
    IconTile,
    Inset,
    Segmented,
    Select,
    Separator,
    Slider,
    Text,
    Toggle,
    hbox,
    set_prop,
    t,
    tf,
    vbox,
)

ROW_INDENT = 46
HOTKEY_OPTIONS = ("无", "F6", "F7", "F8", "F9", "F10", "F11", "F12")
DEFAULT_HOTKEYS = {"pause": "F8", "stop": "F9"}
RESOLUTIONS = ("1920×1080", "1600×900", "1280×720")
RESOLUTION_SIZES = {
    "1920×1080": (1920, 1080),
    "1600×900": (1600, 900),
    "1280×720": (1280, 720),
}
MODE_OPTIONS = ("desktop_clone", "background_post_message", "foreground_compat")
MODE_LABELS = {
    "desktop_clone": "桌面分身",
    "background_post_message": "后台消息",
    "foreground_compat": "前台兼容",
}
MODE_DESCRIPTIONS = {
    "desktop_clone": "独立子会话窗口运行，不抢占主桌面键鼠；需要 Windows 专业版。",
    "background_post_message": "在当前桌面通过后台窗口消息操作游戏，不移动真实鼠标。",
    "foreground_compat": "以前台模拟输入方式运行，兼容性最好但会占用主桌面键鼠。",
}
SPEED_NAMES = {"fast": "极速", "normal": "标准", "safe": "稳健"}

# 未安装 Wave 3A / 4D 模块时的本地内存回退（standalone 也能操作）
_fallback_flags: dict[str, bool] = {}
_fallback_hotkeys: dict[str, str] = dict(DEFAULT_HOTKEYS)


def _lazy(dotted: str) -> Any:
    try:
        return importlib.import_module(dotted)
    except Exception:
        return None


def _module_flag(dotted: str, name: str, default: bool = False) -> bool:
    module = _lazy(dotted)
    if module is not None:
        getter = getattr(module, "enabled", None)
        if callable(getter):
            try:
                return bool(getter())
            except Exception:
                pass
    return bool(_fallback_flags.get(name, default))


def _set_module_flag(dotted: str, name: str, on: bool, default: bool = False) -> None:
    _fallback_flags[name] = bool(on)
    module = _lazy(dotted)
    if module is not None:
        setter = getattr(module, "set_enabled", None)
        if callable(setter):
            try:
                setter(bool(on))
            except Exception:
                pass


def _read_hotkeys() -> dict[str, str]:
    module = _lazy("yes_nk.gui.shell.hotkeys")
    if module is not None and callable(getattr(module, "keys", None)):
        try:
            current = module.keys()
            if isinstance(current, dict):
                return {
                    "pause": str(current.get("pause") or _fallback_hotkeys["pause"]),
                    "stop": str(current.get("stop") or _fallback_hotkeys["stop"]),
                }
        except Exception:
            pass
    return dict(_fallback_hotkeys)


def _write_hotkey(action: str, key: str) -> None:
    resolved = str(key or "无")
    _fallback_hotkeys[action] = resolved
    module = _lazy("yes_nk.gui.shell.hotkeys")
    if module is not None and callable(getattr(module, "set_key", None)):
        try:
            module.set_key(action, resolved)
        except Exception:
            pass


def _open_folder(target: Path) -> bool:
    try:
        target.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(target))  # type: ignore[attr-defined]
            return True
        subprocess.Popen(["xdg-open", str(target)])
        return True
    except Exception:
        return False


def _format_bytes(size: int) -> str:
    value = max(0, int(size))
    if value < 1024:
        return f"{value} B"
    if value < 1024 * 1024:
        return f"{value / 1024:.1f} KB"
    return f"{value / (1024 * 1024):.2f} MB"


class _ThemeEdit(QLineEdit):
    """随主题令牌着色的圆角单行输入框。"""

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
            f" padding: 0px 12px; font-size: {theme.size('text_md')}px;"
            f" selection-background-color: {tk['accent_soft']};"
            f" selection-color: {tk['ink']}; }}"
            f"QLineEdit:focus {{ border-color: {tk['primary']}; }}"
        )


class HubRow(QWidget):
    """图标 + 标题 + 说明 + 右侧控件或跳转箭头。"""

    def __init__(
        self,
        icon_name: str,
        title: str,
        sub: str = "",
        on_click: Callable[[], None] | None = None,
        control: QWidget | None = None,
        parent: QWidget | None = None,
        sub_elide: bool = False,
    ) -> None:
        super().__init__(parent)
        self._on_click = on_click
        self._clickable = on_click is not None and control is None
        self._hover = motion.HoverFade(self, self.update) if self._clickable else None
        layout = hbox(self, (2, 8, 2, 8), 12)
        self.setMinimumHeight(54)
        tile = IconTile(icon_name, 32, 17)
        if self._clickable:
            tile.follow_hover(self)
        layout.addWidget(tile, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = vbox(None, (0, 0, 0, 0), 1)
        self.title = Text(title, "h3", elide=True)
        self.sub = Text(sub, "muted", elide=sub_elide, wrap=not sub_elide)
        self.sub.setVisible(bool(sub))
        texts.addWidget(self.title)
        texts.addWidget(self.sub)
        layout.addLayout(texts, 1)
        if control is not None:
            layout.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        elif self._clickable:
            layout.addWidget(IconLabel("chevron-right", 16, "ink3"), 0, Qt.AlignmentFlag.AlignVCenter)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.control = control
        theme.on_theme_changed(self, self.update)

    def set_sub(self, text: str) -> None:
        self.sub.set_text(text)
        self.sub.setVisible(bool(text))

    def set_title(self, text: str) -> None:
        self.title.set_text(text)

    def mouseReleaseEvent(self, event) -> None:
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._clickable
            and self._on_click is not None
        ):
            self._on_click()
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        if self._hover is None:
            return
        amount = float(self._hover.value)
        if amount <= 0:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(theme.color("ink", 0.04 * amount))
        painter.drawRoundedRect(self.rect(), 12, 12)


class _ConfirmButton(Button):
    """两步确认按钮，避免阻塞式 QMessageBox。"""

    def __init__(
        self,
        text: str,
        armed_text: str,
        on_confirm: Callable[[], None],
        *,
        kind: str = "danger",
        icon_name: str = "rotate-ccw",
        size: str = "sm",
        parent: QWidget | None = None,
    ) -> None:
        self._idle_text = text
        self._armed_text = armed_text
        self._armed = False
        self._on_confirm = on_confirm
        super().__init__(text, kind, icon_name, size, parent, on_click=self._pressed)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._disarm)

    def _pressed(self) -> None:
        if not self._armed:
            self._armed = True
            self.set_label(self._armed_text)
            self._timer.start(4500)
            return
        self._timer.stop()
        self._disarm()
        self._on_confirm()

    def _disarm(self) -> None:
        self._armed = False
        self.set_label(self._idle_text)


class SettingsPage(Page):
    """桌面客户端完整设置中心。"""

    interval = 3000
    theme_requested = Signal(str, object)

    def __init__(
        self,
        controller: Any = None,
        sidebar: Any = None,
        parent: QWidget | None = None,
        window: Any = None,
    ) -> None:
        if isinstance(controller, QWidget) and not hasattr(controller, "state"):
            parent = parent or controller
            controller = None
        super().__init__(
            "shellSettings",
            "设置",
            "外观、运行方式、桌面护航、通知、游戏路径与开发者工具",
            parent,
        )
        if controller is None:
            try:
                from yes_nk.gui.controller import DesktopClientController

                controller = DesktopClientController()
            except Exception:
                controller = None
        self.controller = controller
        self._sidebar = sidebar
        self._window = window
        self._loading = True

        self._build_appearance()
        self._build_runtime()
        self._build_guard()
        self._build_notify_schedule_accounts()
        self._build_game()
        self._build_clone()
        self._build_devtools()
        self.body.addStretch(1)
        self._loading = False

        theme.on_theme_changed(self, self._sync_theme_switch)
        try:
            hotkeys_mod = _lazy("yes_nk.gui.shell.hotkeys")
            on_changed = getattr(hotkeys_mod, "on_changed", None)
            if callable(on_changed):
                on_changed(self._show_hotkeys)
        except Exception:
            pass
        self.refresh()

    # ------------------------------------------------------------ helpers

    def _state(self) -> Any:
        return getattr(self.controller, "state", None)

    def _save_state(self) -> None:
        save = getattr(self.controller, "save_state", None)
        if callable(save):
            try:
                save()
            except Exception:
                pass

    def _section(self, title: str):
        self.body.addWidget(Text(title, "eyebrow"))
        card = Card()
        column = vbox(card, (16, 8, 16, 8), 0)
        self.body.addWidget(card)
        return column

    @staticmethod
    def _row(column, row: QWidget, separator: bool = True) -> QWidget:
        if separator and column.count():
            column.addWidget(Separator(indent=ROW_INDENT))
        column.addWidget(row)
        return row

    @staticmethod
    def _note_widget(column, parent: QWidget | None = None, role: str = "muted") -> Text:
        note = Text("", role, parent, wrap=True)
        note.hide()
        column.addWidget(note)
        return note

    @staticmethod
    def _set_note(note: Text, text: str, tone: str = "muted") -> None:
        note.set_text(text)
        note.setVisible(bool(text))
        set_prop(note, "role", tone)

    def _control_box(self, widgets: list[QWidget], spacing: int = 8) -> QWidget:
        holder = QWidget()
        row = hbox(holder, (0, 0, 0, 0), spacing)
        for widget in widgets:
            row.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        return holder

    # ------------------------------------------------------------ 外观与界面

    def _build_appearance(self) -> None:
        column = self._section("外观与界面")
        self.theme_switch = self.theme_segmented = Segmented(
            ("light", "dark"),
            "dark" if theme.is_dark() else "light",
            labels={"light": "淡紫", "dark": "深色"},
        )
        self.theme_switch.changed.connect(self._set_theme)
        self.theme_row = self._row(
            column,
            HubRow(
                "sun-moon",
                "主题模式",
                "淡紫 / 深色双主题，切换时附带圆形揭示动效并即时保存",
                control=self.theme_switch,
            ),
            separator=False,
        )

        state = self._state()
        self.autorun_toggle = Toggle(
            bool(getattr(state, "autorun_enabled", False)), self.view
        )
        self.autorun_toggle.toggled.connect(self._set_autorun)
        self.autorun_row = self._row(
            column,
            HubRow(
                "play",
                "打开就自动跑日常",
                "启动客户端后自动执行今日剩余任务（会先检查游戏是否已打开并登录）",
                control=self.autorun_toggle,
            ),
        )

        self.autorun_clone_toggle = Toggle(
            bool(getattr(state, "autorun_in_clone", False)), self.view
        )
        self.autorun_clone_toggle.toggled.connect(self._set_autorun_in_clone)
        self.autorun_clone_row = self._row(
            column,
            HubRow(
                "monitor",
                "自动运行在桌面分身跑",
                "打开自动运行或定时启动时使用桌面分身，不占用主桌面键鼠",
                control=self.autorun_clone_toggle,
            ),
        )

    def _set_theme(self, mode: str) -> None:
        target = "dark" if mode == "dark" else "light"
        button = self.theme_switch.button(target)
        origin = (
            button.mapToGlobal(button.rect().center())
            if button is not None
            else self.theme_switch.mapToGlobal(self.theme_switch.rect().center())
        )
        connected = False
        try:
            connected = self.isSignalConnected(QMetaMethod.fromSignal(self.theme_requested))
        except Exception:
            connected = False
        self.theme_requested.emit(target, origin)
        if not connected:
            motion.switch_theme(target, button or self.theme_switch)
            self._sync_theme_switch()
        state = self._state()
        if state is not None and getattr(state, "theme_mode", None) != target:
            try:
                state.theme_mode = target
                self._save_state()
            except Exception:
                pass

    def _sync_theme_switch(self) -> None:
        current = "dark" if theme.is_dark() else "light"
        if self.theme_switch.value() != current:
            self.theme_switch.set_value(current)

    def _set_autorun(self, on: bool) -> None:
        if self._loading:
            return
        state = self._state()
        if state is None:
            return
        state.autorun_enabled = bool(on)
        self._save_state()

    def _set_autorun_in_clone(self, on: bool) -> None:
        if self._loading:
            return
        state = self._state()
        if state is None:
            return
        state.autorun_in_clone = bool(on)
        self._save_state()

    # ------------------------------------------------------------ 运行方式与拟人安全

    def _build_runtime(self) -> None:
        column = self._section("运行方式与拟人安全")
        state = self._state()
        current_mode = str(getattr(state, "run_mode", "desktop_clone") or "desktop_clone")
        if current_mode not in MODE_OPTIONS:
            current_mode = "desktop_clone"
        self.mode_switch = Segmented(
            MODE_OPTIONS,
            current_mode,
            labels=MODE_LABELS,
            accent=True,
        )
        self.run_mode_switch = self.mode_switch
        self.mode_switch.changed.connect(self._set_run_mode)
        self.mode_row = self._row(
            column,
            HubRow(
                "monitor",
                "运行模式",
                MODE_DESCRIPTIONS.get(current_mode, ""),
                control=self.mode_switch,
            ),
            separator=False,
        )

        click_jitter = _lazy("yes_nk.utils.click_jitter")
        jitter_on = False
        if click_jitter is not None and callable(getattr(click_jitter, "enabled", None)):
            try:
                jitter_on = bool(click_jitter.enabled())
            except Exception:
                jitter_on = False
        self.jitter_toggle = Toggle(jitter_on, self.view)
        self.jitter_toggle.toggled.connect(self._set_jitter)
        self.jitter_row = self._row(
            column,
            HubRow(
                "crosshair",
                "点击随机微抖与延迟",
                "每次点击在目标附近随机偏移 3~5 像素并错开 10~30 毫秒，更像真人操作",
                control=self.jitter_toggle,
            ),
        )

        self.wait_button = Button(
            "调整", "secondary", "sliders-horizontal", "sm", on_click=self._open_wait
        )
        self.wait_row = self._row(
            column,
            HubRow(
                "clock",
                "等待与速度倍率",
                self._waits_text(),
                control=self.wait_button,
            ),
        )

        takeover_default = True
        self.takeover_toggle = Toggle(
            _module_flag("yes_nk.utils.takeover", "takeover", takeover_default), self.view
        )
        self.takeover_toggle.toggled.connect(self._set_takeover)
        self.takeover_row = self._row(
            column,
            HubRow(
                "hand",
                "玩家动键鼠自动让权",
                "运行中一旦检测到你移动鼠标或敲键盘，会自动暂停让出控制权，可在悬浮条一键恢复",
                control=self.takeover_toggle,
            ),
        )

    def _set_run_mode(self, mode: str) -> None:
        if self._loading:
            return
        state = self._state()
        target = mode if mode in MODE_OPTIONS else "desktop_clone"
        if state is not None:
            state.run_mode = target
            self._save_state()
        self.mode_row.set_sub(MODE_DESCRIPTIONS.get(target, ""))

    def _set_jitter(self, on: bool) -> None:
        if self._loading:
            return
        module = _lazy("yes_nk.utils.click_jitter")
        if module is not None and callable(getattr(module, "set_enabled", None)):
            try:
                module.set_enabled(bool(on))
            except Exception:
                pass

    def _waits_text(self) -> str:
        from yes_nk.utils import wait_settings

        mode = wait_settings.speed_mode()
        speed = SPEED_NAMES.get(mode, mode)
        scale = wait_settings.wait_scale(mode)
        return tf(
            "{speed} {scale}× · 启动等待 {start} 秒 · 登录等待 {login} 秒",
            speed=speed,
            scale=f"{scale:g}",
            start=wait_settings.get(wait_settings.START_TIMEOUT),
            login=wait_settings.get(wait_settings.LOGIN_HOME_WAIT),
        )

    def _open_wait(self) -> None:
        from yes_nk.gui.shell.wait_settings_dialog import WaitSettingsDialog

        dialog = WaitSettingsDialog(parent=self.window())
        dialog.exec()
        self.wait_row.set_sub(self._waits_text())
        self.refresh()

    def _set_takeover(self, on: bool) -> None:
        if self._loading:
            return
        _set_module_flag("yes_nk.utils.takeover", "takeover", bool(on), True)

    # ------------------------------------------------------------ 桌面护航

    def _build_guard(self) -> None:
        column = self._section("桌面护航")
        self.tray_toggle = Toggle(
            _module_flag("yes_nk.utils.tray_mode", "tray_mode", False), self.view
        )
        self.tray_toggle.toggled.connect(self._set_tray)
        self.tray_row = self._row(
            column,
            HubRow(
                "minus",
                "最小化到系统托盘",
                "最小化或关闭窗口时收进右下角托盘、不占任务栏；桌面分身照样继续运行",
                control=self.tray_toggle,
            ),
            separator=False,
        )

        self.mute_toggle = Toggle(
            _module_flag("yes_nk.utils.game_sound", "game_sound", False), self.view
        )
        self.mute_toggle.toggled.connect(self._set_mute)
        self.mute_row = self._row(
            column,
            HubRow(
                "volume-x",
                "运行时自动静音游戏",
                "开跑时把 NIKKE 进程声音静音，结束或暂停时自动恢复",
                control=self.mute_toggle,
            ),
        )

        self.status_bar_toggle = Toggle(
            _module_flag("yes_nk.utils.game_status_bar", "game_status_bar", False), self.view
        )
        self.status_bar_toggle.toggled.connect(self._set_status_bar)
        self.status_bar_row = self._row(
            column,
            HubRow(
                "pin",
                "游戏内悬浮状态条",
                "运行中在游戏窗口边缘显示当前步骤与暂停/停止按钮，自动防截图遮挡",
                control=self.status_bar_toggle,
            ),
        )

        hotkeys = _read_hotkeys()
        self.hotkey_pause_select = Select(self.view)
        self.hotkey_pause = self.hotkey_pause_select
        for option in HOTKEY_OPTIONS:
            self.hotkey_pause_select.addItem(option, userData=option)
        self.hotkey_pause_select.setCurrentText(hotkeys.get("pause", "F8"))
        self.hotkey_pause_select.currentIndexChanged.connect(
            lambda _i: self._hotkey_picked("pause")
        )
        self.hotkey_stop_select = Select(self.view)
        self.hotkey_stop = self.hotkey_stop_select
        for option in HOTKEY_OPTIONS:
            self.hotkey_stop_select.addItem(option, userData=option)
        self.hotkey_stop_select.setCurrentText(hotkeys.get("stop", "F9"))
        self.hotkey_stop_select.currentIndexChanged.connect(
            lambda _i: self._hotkey_picked("stop")
        )
        self.hotkey_rows: dict[str, HubRow] = {}
        self.hotkey_rows["pause"] = self._row(
            column,
            HubRow(
                "pause",
                "全局暂停热键",
                "运行中按一下暂停，再按一下继续（F6–F12，可选「无」关闭）",
                control=self.hotkey_pause_select,
            ),
        )
        self.hotkey_rows["stop"] = self._row(
            column,
            HubRow(
                "square",
                "全局停止热键",
                "运行中按一下立即停止（F6–F12，可选「无」关闭）",
                control=self.hotkey_stop_select,
            ),
        )
        self.hotkey_note = self._note_widget(column)

        from yes_nk.utils import player_call

        self.call_sound_toggle = Toggle(bool(player_call.sound_on()), self.view)
        self.call_sound_toggle.toggled.connect(self._set_call_sound)
        self.call_sound_row = self._row(
            column,
            HubRow(
                "bell",
                "呼唤玩家提示音",
                "需要你在 WeGame 扫码或完成验证码时播放提示音并弹出提醒",
                control=self.call_sound_toggle,
            ),
        )
        self.call_volume_slider = Slider()
        self.call_volume_slider.setRange(0, 100)
        self.call_volume_slider.setSuffix("%")
        self.call_volume_slider.setSingleStep(5)
        self.call_volume_slider.setFixedWidth(230)
        self.call_volume_slider.setValue(int(player_call.volume()))
        self.call_volume_slider.valueChanged.connect(self._set_call_volume)
        self.call_volume_row = self._row(
            column,
            HubRow(
                "volume-2",
                "提示音音量",
                "调整呼唤提醒音的响度（0% 静音）",
                control=self.call_volume_slider,
            ),
        )

    def _set_tray(self, on: bool) -> None:
        if self._loading:
            return
        _set_module_flag("yes_nk.utils.tray_mode", "tray_mode", bool(on))
        for dotted in ("yes_nk.gui.shell.tray", "yes_nk.utils.tray_mode"):
            module = _lazy(dotted)
            apply_now = getattr(module, "apply_now", None) if module is not None else None
            if callable(apply_now):
                try:
                    apply_now()
                except Exception:
                    pass
                break

    def _set_mute(self, on: bool) -> None:
        if self._loading:
            return
        _set_module_flag("yes_nk.utils.game_sound", "game_sound", bool(on))

    def _set_status_bar(self, on: bool) -> None:
        if self._loading:
            return
        _set_module_flag("yes_nk.utils.game_status_bar", "game_status_bar", bool(on))

    def _hotkey_picked(self, action: str) -> None:
        if self._loading:
            return
        select = self.hotkey_pause_select if action == "pause" else self.hotkey_stop_select
        other = self.hotkey_stop_select if action == "pause" else self.hotkey_pause_select
        value = str(select.currentText() or "无")
        if value != "无" and other.currentText() == value:
            previous = _read_hotkeys().get(action, "无")
            select.blockSignals(True)
            select.setCurrentText(previous)
            select.blockSignals(False)
            self._set_note(
                self.hotkey_note,
                tf("暂停与停止不能共用热键 {key}，请换一个。", key=value),
                "warn",
            )
            return
        _write_hotkey(action, value)
        self._set_note(self.hotkey_note, "", "muted")

    def _show_hotkeys(self) -> None:
        hotkeys = _read_hotkeys()
        self.hotkey_pause_select.blockSignals(True)
        self.hotkey_stop_select.blockSignals(True)
        self.hotkey_pause_select.setCurrentText(hotkeys.get("pause", "F8"))
        self.hotkey_stop_select.setCurrentText(hotkeys.get("stop", "F9"))
        self.hotkey_pause_select.blockSignals(False)
        self.hotkey_stop_select.blockSignals(False)

    def _set_call_sound(self, on: bool) -> None:
        if self._loading:
            return
        from yes_nk.utils import player_call

        try:
            player_call.set_sound_on(bool(on))
        except Exception:
            pass

    def _set_call_volume(self, value: Any) -> None:
        if self._loading:
            return
        from yes_nk.utils import player_call

        try:
            player_call.set_volume(int(value))
        except Exception:
            pass

    # ------------------------------------------------------------ 通知、定时与多账号

    def _build_notify_schedule_accounts(self) -> None:
        column = self._section("通知、定时与多账号")
        self.notify_status_pill = Text("", "pill")
        self.notify_status_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.notify_button = Button(
            "配置", "secondary", "settings", "sm", on_click=self._open_notify
        )
        self.notify_row = self._row(
            column,
            HubRow(
                "send",
                "跑完通知（微信 & Webhook）",
                "",
                control=self._control_box([self.notify_status_pill, self.notify_button]),
            ),
            separator=False,
        )

        self.schedule_button = Button(
            "管理计划", "secondary", "calendar-check", "sm", on_click=self._open_schedule
        )
        self.schedule_row = self._row(
            column,
            HubRow(
                "calendar-check",
                "定时启动计划",
                schedule_ui.active_summary(),
                control=self.schedule_button,
            ),
        )

        self.accounts_button = Button(
            "管理账号", "secondary", "users-round", "sm", on_click=self._open_accounts
        )
        self.accounts_row = self._row(
            column,
            HubRow(
                "users-round",
                "多账号管理",
                self._accounts_sub(),
                control=self.accounts_button,
            ),
        )

    def _update_notify_row(self) -> None:
        try:
            from yes_nk.utils import run_notify

            wechat = run_notify.enabled() and run_notify.valid(run_notify.sendkey())
            webhook = run_notify.webhook_enabled()
        except Exception:
            wechat = webhook = False
        parts: list[str] = []
        if wechat:
            try:
                parts.append(tf("Server酱 {masked}", masked=run_notify.masked(run_notify.sendkey())))
            except Exception:
                parts.append("Server酱")
        if webhook:
            parts.append("Webhook")
        active = bool(parts)
        self.notify_status_pill.set_text("已开启" if active else "未开启")
        set_prop(self.notify_status_pill, "tone", "ok" if active else "")
        if active:
            self.notify_row.set_sub(" · ".join(parts))
        else:
            self.notify_row.set_sub("一键完成日常跑完，把结果发到微信或自定义 Webhook")

    def _accounts_sub(self) -> str:
        try:
            from yes_nk.gui.shell.accounts_ui import display_name
            from yes_nk.utils import accounts

            current = accounts.current()
            total = len(accounts.accounts())
            if accounts.unreadable() == accounts.BROKEN:
                return "账号列表文件损坏，请打开管理账号修复"
            if accounts.unreadable() == accounts.BUSY:
                return "账号列表文件被占用，请稍后刷新"
            return tf("当前账号：{name} · 共 {n} 个账号", name=display_name(current), n=total)
        except Exception:
            return "管理最多 5 个游戏账号，各自保存日常记录与勾选"

    def _open_notify(self) -> None:
        from yes_nk.gui.shell.run_notify_dialog import RunNotifyDialog
        from yes_nk.utils import run_notify

        dialog = RunNotifyDialog(run_notify.sendkey(), self.window())
        dialog.exec()
        self._update_notify_row()
        self.refresh()

    def _open_schedule(self) -> None:
        from yes_nk.gui.shell.schedule_week import ScheduleDialog

        dialog = ScheduleDialog(self.window())
        dialog.exec()
        self.schedule_row.set_sub(schedule_ui.active_summary())
        self.refresh()

    def _open_accounts(self) -> None:
        from yes_nk.gui.shell.accounts_ui import AccountsDialog

        dialog = AccountsDialog(self.window())
        dialog.exec()
        self.accounts_row.set_sub(self._accounts_sub())
        self.refresh()

    # ------------------------------------------------------------ 游戏路径与 1080p 适配

    def _build_game(self) -> None:
        column = self._section("游戏路径与 1080p 适配")
        state = self._state()
        self.game_path_edit = _ThemeEdit(self.view)
        self.game_path_edit.setPlaceholderText(t("留空表示自动检测（推荐）"))
        self.game_path_edit.setText(str(getattr(state, "game_exe_path", "") or ""))
        self.game_path_edit.editingFinished.connect(self._save_game_path)

        self.browse_game_button = Button(
            "浏览", "secondary", "folder-open", "sm", on_click=self._browse_game
        )
        self.detect_game_button = Button(
            "自动检测", "secondary", "refresh-cw", "sm", on_click=self._detect_game
        )
        self.game_path_row = self._row(
            column,
            HubRow(
                "gamepad-2",
                "游戏 / WeGame 路径",
                "留空时自动检测国服 WeGame 启动器；也可手动指定 nikke.exe 或 launcher.exe",
                control=self._control_box([self.browse_game_button, self.detect_game_button]),
            ),
            separator=False,
        )
        edit_holder = QWidget(self.view)
        edit_row = hbox(edit_holder, (2, 0, 2, 8), 8)
        edit_row.addWidget(self.game_path_edit, 1)
        column.addWidget(edit_holder)

        self.resolution_select = Select(self.view)
        for label in RESOLUTIONS:
            self.resolution_select.addItem(label, userData=label)
        saved_res = str(getattr(state, "resolution", "1920x1080") or "1920x1080").replace("x", "×")
        self.resolution_select.setCurrentText(saved_res if saved_res in RESOLUTIONS else "1600×900")
        self.calibrate_button = Button(
            "一键校准", "primary", "monitor", "sm", on_click=self._calibrate
        )
        self.resolution_row = self._row(
            column,
            HubRow(
                "maximize-2",
                "16:9 分辨率一键校准",
                "将游戏客户区调整为 16:9（1080P / 900P / 720P），避免识别偏移与黑屏",
                control=self._control_box([self.resolution_select, self.calibrate_button]),
            ),
        )
        self.game_note = self._note_widget(column)

        self.hdr_toggle = Toggle(self._hdr_disabled(), self.view)
        self.auto_hdr_toggle = self.hdr_toggle
        self.hdr_toggle.toggled.connect(self._set_auto_hdr)
        self.hdr_row = self._row(
            column,
            HubRow(
                "zap",
                "自动关闭 Windows Auto-HDR",
                "在 DirectX 用户偏好中为 NIKKE 关闭 Auto-HDR，避免画面过曝导致识别失败",
                control=self.hdr_toggle,
            ),
        )

    def _save_game_path(self) -> None:
        if self._loading:
            return
        state = self._state()
        if state is None:
            return
        path = str(self.game_path_edit.text() or "").strip()
        state.game_exe_path = path
        self._save_state()
        self._set_note(self.game_note, "已保存游戏路径。" if path else "已清空路径，将自动检测。", "muted")

    def _browse_game(self) -> None:
        start_dir = str(self.game_path_edit.text() or "").strip()
        path, _ = QFileDialog.getOpenFileName(
            self.window(),
            t("选择 NIKKE 或 WeGame 启动器"),
            start_dir,
            t("可执行文件") + " (*.exe);;" + t("所有文件") + " (*)",
        )
        if not path:
            return
        self.game_path_edit.setText(path)
        self._save_game_path()

    def _detect_game(self) -> None:
        found = ""
        try:
            from yes_nk.game_path import resolve_game_exe_path, resolve_launcher_exe_path

            found = str(resolve_launcher_exe_path() or resolve_game_exe_path() or "")
        except Exception:
            found = ""
        if not found:
            self._set_note(
                self.game_note,
                "未自动检测到 NIKKE / WeGame，请先安装游戏或点击「浏览」手动选择。",
                "warn",
            )
            return
        self.game_path_edit.setText(found)
        self._save_game_path()
        self._set_note(self.game_note, tf("已检测到：{path}", path=found), "muted")
        self._sync_hdr_toggle()

    def _calibrate(self) -> None:
        size = RESOLUTION_SIZES.get(self.resolution_select.currentText(), (1600, 900))
        try:
            from yes_nk.utils.window_1080p import (
                find_nikke_hwnd,
                resize_client_to_16_9,
            )

            hwnd = find_nikke_hwnd()
            if hwnd <= 0:
                self._set_note(
                    self.game_note,
                    "未检测到正在运行的 NIKKE 窗口，请先启动游戏后再点「一键校准」。",
                    "warn",
                )
                return
            ok = resize_client_to_16_9(hwnd, target_width=size[0], target_height=size[1])
        except Exception as exc:
            self._set_note(self.game_note, tf("分辨率校准失败：{exc}", exc=exc), "warn")
            return
        if ok:
            self._set_note(
                self.game_note,
                tf("已将游戏客户区校准为 {w}×{h}（16:9）。", w=size[0], h=size[1]),
                "muted",
            )
        else:
            self._set_note(
                self.game_note,
                "调整窗口大小失败（游戏可能处于独占全屏或拒绝调整），请先切回窗口化。",
                "warn",
            )

    def _active_exe(self) -> str:
        state = self._state()
        raw = str(getattr(state, "game_exe_path", "") or "").strip()
        if raw and os.path.isabs(raw):
            return raw
        cache = getattr(self, "_exe_cache", None)
        now = time.monotonic()
        if cache is not None and now - cache[1] < 30.0:
            return cache[0]
        found = ""
        try:
            from yes_nk.game_path import resolve_game_exe_path

            resolved = str(resolve_game_exe_path() or "")
            if resolved and os.path.isabs(resolved):
                found = resolved
        except Exception:
            found = ""
        self._exe_cache = (found, now)
        return found

    def _hdr_disabled(self) -> bool:
        exe = self._active_exe()
        if not exe:
            return False
        try:
            from yes_nk.compat.auto_hdr_registry import get_game_auto_hdr

            return get_game_auto_hdr(exe) == "disable"
        except Exception:
            return False

    def _sync_hdr_toggle(self) -> None:
        self.hdr_toggle.blockSignals(True)
        self.hdr_toggle.setChecked(self._hdr_disabled())
        self.hdr_toggle.blockSignals(False)

    def _set_auto_hdr(self, on: bool) -> None:
        if self._loading:
            return
        exe = self._active_exe()
        if not exe:
            self._loading = True
            self.hdr_toggle.setChecked(False)
            self._loading = False
            self._set_note(
                self.game_note,
                "请先设置游戏路径或启动游戏，才能写入 Auto-HDR 偏好。",
                "warn",
            )
            return
        try:
            from yes_nk.compat.auto_hdr_registry import set_game_auto_hdr

            set_game_auto_hdr(exe, "disable" if on else "unset")
        except Exception as exc:
            self._set_note(self.game_note, tf("写入 Auto-HDR 偏好失败：{exc}", exc=exc), "warn")
            self._sync_hdr_toggle()
            return
        self._set_note(
            self.game_note,
            "已关闭 NIKKE 的 Windows Auto-HDR。" if on else "已恢复 NIKKE 的 Auto-HDR 默认设置。",
            "muted",
        )

    # ------------------------------------------------------------ 桌面分身维护

    def _build_clone(self) -> None:
        from yes_nk.utils import desktop_clone as clone

        column = self._section("桌面分身维护")
        self.clone_folder_button = Button(
            "打开", "secondary", "folder-open", "sm", on_click=self._open_clone_folder
        )
        self.open_clone_folder_button = self.clone_folder_button
        self.clone_folder_row = self._row(
            column,
            HubRow(
                "folder-open",
                "打开桌面分身目录",
                str(clone.DATA_DIR),
                control=self.clone_folder_button,
                sub_elide=True,
            ),
            separator=False,
        )
        self.clone_restore_button = _ConfirmButton(
            "还原", "再次点击确认还原", self._restore_clone, kind="danger", icon_name="rotate-ccw"
        )
        self.clone_restore_row = self._row(
            column,
            HubRow(
                "rotate-ccw",
                "还原桌面分身设定",
                "关闭分身并恢复第一次设定改过的 Windows 设置（子会话、注册表与 CloneDesktop.exe）",
                control=self.clone_restore_button,
            ),
        )
        self.clone_note = self._note_widget(column)

    def _open_clone_folder(self) -> None:
        from yes_nk.utils import desktop_clone as clone

        ok = False
        try:
            ok = bool(clone.open_clone_folder())
        except Exception:
            ok = False
        if not ok:
            ok = _open_folder(clone.DATA_DIR)
        self._set_note(
            self.clone_note,
            tf("已打开分身目录：{path}", path=clone.DATA_DIR) if ok else "无法打开分身目录。",
            "muted" if ok else "warn",
        )

    def _restore_clone(self) -> None:
        from yes_nk.utils import desktop_clone as clone

        try:
            ok = bool(clone.run_setup(undo=True))
        except Exception as exc:
            self._set_note(self.clone_note, tf("还原失败：{exc}", exc=exc), "warn")
            return
        self._set_note(
            self.clone_note,
            "已打开还原脚本，请在管理员确认框点「是」。"
            if ok
            else "未能启动还原脚本，请查看分身目录中的 setup.log。",
            "muted" if ok else "warn",
        )

    # ------------------------------------------------------------ 日志与开发者工具

    def _build_devtools(self) -> None:
        column = self._section("日志与开发者工具")
        self.open_logs_button = Button(
            "打开", "secondary", "folder-open", "sm", on_click=self._open_logs
        )
        self.logs_button = self.open_logs_button
        self.logs_row = self._row(
            column,
            HubRow(
                "file-text",
                "打开日志目录",
                str(LOGS_DIR),
                control=self.open_logs_button,
                sub_elide=True,
            ),
            separator=False,
        )

        self.cleanup_button = Button(
            "清理缓存", "secondary", "recycle", "sm", on_click=self._cleanup_disk
        )
        self.cleanup_row = self._row(
            column,
            HubRow(
                "recycle",
                "磁盘缓存清理",
                "清理过期运行日志、探针截图与录帧缓存，释放磁盘空间",
                control=self.cleanup_button,
            ),
        )

        from yes_nk.utils import frame_recorder

        recorder_on = False
        try:
            recorder_on = bool(frame_recorder.configured_enabled())
        except Exception:
            recorder_on = False
        self.frame_recorder_toggle = Toggle(recorder_on, self.view)
        self.frame_recorder_toggle.toggled.connect(self._set_record_frames)
        self.frame_recorder_row = self._row(
            column,
            HubRow(
                "image",
                "录帧开关",
                "记录识别时的游戏帧与读取记录用于排查问题；平时建议关闭以减少磁盘占用",
                control=self.frame_recorder_toggle,
            ),
        )
        self.dev_note = self._note_widget(column)

        # 可折叠的 MaaNikke 模板导入工具
        self.maa_card = Card()
        maa_col = vbox(self.maa_card, (16, 12, 16, 12), 10)
        maa_head = hbox(None, (0, 0, 0, 0), 10)
        maa_head.addWidget(IconTile("archive", 28, 15), 0, Qt.AlignmentFlag.AlignVCenter)
        texts = vbox(None, (0, 0, 0, 0), 1)
        texts.addWidget(Text("MaaNikke 模板导入工具", "h3"))
        texts.addWidget(
            Text("将 MaaNikke 的模板图像转换为 YES-NK 的 CoCo 标注，或分析 Pipeline JSON 映射", "muted", wrap=True)
        )
        maa_head.addLayout(texts, 1)
        self.maa_toggle_button = Button(
            "展开", "flat", "chevron-down", "sm", on_click=self._toggle_maa
        )
        maa_head.addWidget(self.maa_toggle_button, 0, Qt.AlignmentFlag.AlignVCenter)
        maa_col.addLayout(maa_head)

        self.maa_body = QWidget(self.maa_card)
        maa_body_col = vbox(self.maa_body, (0, 0, 0, 0), 8)
        self.maa_dir_edit = _ThemeEdit(self.maa_body)
        self.maa_dir_edit.setPlaceholderText(t("选择 MaaNikke 图像素材目录…"))
        self.maa_dir_button = Button(
            "选择目录", "secondary", "folder-open", "sm", on_click=self._browse_maa_dir
        )
        dir_row = hbox(None, (0, 0, 0, 0), 8)
        dir_row.addWidget(self.maa_dir_edit, 1)
        dir_row.addWidget(self.maa_dir_button, 0, Qt.AlignmentFlag.AlignVCenter)
        maa_body_col.addLayout(dir_row)

        self.maa_pipeline_edit = _ThemeEdit(self.maa_body)
        self.maa_pipeline_edit.setPlaceholderText(t("选择 MaaNikke Pipeline JSON 目录…"))
        self.maa_pipeline_button = Button(
            "选择目录", "secondary", "folder-open", "sm", on_click=self._browse_maa_pipeline
        )
        pipe_row = hbox(None, (0, 0, 0, 0), 8)
        pipe_row.addWidget(self.maa_pipeline_edit, 1)
        pipe_row.addWidget(self.maa_pipeline_button, 0, Qt.AlignmentFlag.AlignVCenter)
        maa_body_col.addLayout(pipe_row)

        maa_actions = hbox(None, (0, 0, 0, 0), 8)
        self.maa_import_button = Button(
            "导入图像素材", "primary", "download", "sm", on_click=self._import_maa
        )
        self.maa_analyze_button = Button(
            "分析 Pipeline", "secondary", "stethoscope", "sm", on_click=self._analyze_maa
        )
        maa_actions.addWidget(self.maa_import_button)
        maa_actions.addWidget(self.maa_analyze_button)
        maa_actions.addStretch(1)
        maa_body_col.addLayout(maa_actions)

        self.maa_note = Text("", "muted", self.maa_body, wrap=True)
        self.maa_note.hide()
        maa_body_col.addWidget(self.maa_note)
        self.maa_body.hide()
        maa_col.addWidget(self.maa_body)
        self.body.addWidget(self.maa_card)

        # 内联轻量日志预览抽屉
        self.log_preview_button = Button(
            "展开日志", "secondary", "scroll-text", "sm", on_click=self._toggle_log_preview
        )
        self.log_preview_toggle = self.log_preview_button
        self.log_preview_row = HubRow(
            "scroll-text",
            "内联日志预览",
            "不用离开设置页即可查看最新日志末尾内容，便于自检与排查",
            control=self.log_preview_button,
        )
        self.body.addWidget(self.log_preview_row)

        self.log_preview_box = Inset()
        preview_layout = vbox(self.log_preview_box, (12, 10, 12, 10), 6)
        self.log_preview_text = Text("", "muted", wrap=True)
        self.log_preview_text.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.log_preview_scroll = QScrollArea(self.log_preview_box)
        self.log_preview_scroll.setWidgetResizable(True)
        self.log_preview_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.log_preview_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        self.log_preview_scroll.setFixedHeight(150)
        holder = QWidget()
        holder.setObjectName("settingsLogHolder")
        h_layout = vbox(holder, (0, 0, 4, 0), 0)
        h_layout.addWidget(self.log_preview_text)
        h_layout.addStretch(1)
        self.log_preview_scroll.setWidget(holder)
        preview_layout.addWidget(self.log_preview_scroll)
        self.log_preview_box.hide()
        self.body.addWidget(self.log_preview_box)
        self._apply_log_preview_style()
        theme.on_theme_changed(self, self._apply_log_preview_style)

    def _apply_log_preview_style(self) -> None:
        tk = theme.tokens()
        self.log_preview_scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QWidget#settingsLogHolder { background: transparent; }"
            "QScrollBar:vertical { background: transparent; width: 6px; margin: 0px; }"
            f"QScrollBar::handle:vertical {{ background: {tk['line2']}; border-radius: 3px;"
            " min-height: 20px; }"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }"
            "QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }"
        )

    def _open_logs(self) -> None:
        ok = _open_folder(LOGS_DIR)
        self._set_note(
            self.dev_note,
            tf("已打开日志目录：{path}", path=LOGS_DIR) if ok else "未能打开日志目录。",
            "muted" if ok else "warn",
        )

    def _cleanup_disk(self) -> None:
        try:
            from yes_nk.utils import disk_cleanup

            freed = int(disk_cleanup.clean_up())
        except Exception as exc:
            self._set_note(self.dev_note, tf("清理失败：{exc}", exc=exc), "warn")
            return
        self._set_note(
            self.dev_note,
            tf("已清理过期缓存，释放 {size}。", size=_format_bytes(freed)),
            "muted",
        )

    def _set_record_frames(self, on: bool) -> None:
        if self._loading:
            return
        from yes_nk.utils import frame_recorder

        try:
            frame_recorder.set_configured_enabled(bool(on))
        except Exception:
            pass
        state = self._state()
        if state is not None:
            state.record_frames = bool(on)
            self._save_state()

    def _toggle_maa(self) -> None:
        shown = not self.maa_body.isVisible()
        self.maa_body.setVisible(shown)
        self.maa_toggle_button.set_label("收起" if shown else "展开")
        self.maa_toggle_button.set_icon_name("chevron-up" if shown else "chevron-down")

    def _browse_maa_dir(self) -> None:
        folder = QFileDialog.getExistingDirectory(self.window(), t("选择 MaaNikke 图像素材目录"))
        if folder:
            self.maa_dir_edit.setText(folder)

    def _browse_maa_pipeline(self) -> None:
        folder = QFileDialog.getExistingDirectory(self.window(), t("选择 MaaNikke Pipeline 目录"))
        if folder:
            self.maa_pipeline_edit.setText(folder)

    def _import_maa(self) -> None:
        raw = str(self.maa_dir_edit.text() or "").strip()
        if not raw:
            self._set_note(self.maa_note, "请先选择 MaaNikke 图像素材目录。", "warn")
            return
        folder = Path(raw)
        if not folder.is_dir():
            self._set_note(self.maa_note, tf("目录不存在：{path}", path=raw), "warn")
            return
        if self.controller is None or not hasattr(self.controller, "import_maa_assets"):
            self._set_note(self.maa_note, "当前控制器不支持模板导入。", "warn")
            return
        try:
            report = self.controller.import_maa_assets(folder)
            matched = len(getattr(report, "matched_features", []) or [])
            missing = len(getattr(report, "missing_features", []) or [])
            self._set_note(
                self.maa_note,
                tf("导入完成：匹配 {matched} 项，剩余 {missing} 项将使用 ROI OCR 兜底。", matched=matched, missing=missing),
                "muted",
            )
        except Exception as exc:
            self._set_note(self.maa_note, tf("模板导入失败：{exc}", exc=exc), "warn")

    def _analyze_maa(self) -> None:
        raw = str(self.maa_pipeline_edit.text() or "").strip()
        if not raw:
            self._set_note(self.maa_note, "请先选择 MaaNikke Pipeline 目录。", "warn")
            return
        folder = Path(raw)
        if not folder.is_dir():
            self._set_note(self.maa_note, tf("目录不存在：{path}", path=raw), "warn")
            return
        if self.controller is None or not hasattr(self.controller, "analyze_maa_pipelines"):
            self._set_note(self.maa_note, "当前控制器不支持 Pipeline 分析。", "warn")
            return
        try:
            report = self.controller.analyze_maa_pipelines(folder)
            scanned = int(getattr(report, "scanned_files", 0) or 0)
            nodes = int(getattr(report, "total_nodes", 0) or 0)
            templates = len(getattr(report, "referenced_templates", []) or [])
            mapped = len(getattr(report, "mapped_tasks", []) or [])
            self._set_note(
                self.maa_note,
                tf(
                    "分析完成：扫描 {scanned} 个 JSON（{nodes} 节点），引用模板 {tpl} 项，映射到 {mapped} 个原生任务。",
                    scanned=scanned,
                    nodes=nodes,
                    tpl=templates,
                    mapped=mapped,
                ),
                "muted",
            )
        except Exception as exc:
            self._set_note(self.maa_note, tf("Pipeline 分析失败：{exc}", exc=exc), "warn")

    def _latest_log_tail(self, max_chars: int = 6000) -> str:
        candidates: list[Path] = []
        preferred = LOGS_DIR / "yes-nk.log"
        if preferred.is_file():
            candidates.append(preferred)
        try:
            candidates.extend(
                sorted(
                    (p for p in LOGS_DIR.glob("*.log") if p.is_file()),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
            )
        except OSError:
            pass
        for path in candidates:
            try:
                text = path.read_text(encoding="utf-8", errors="replace").strip()
            except OSError:
                continue
            if not text:
                continue
            if len(text) > max_chars:
                return "...\n" + text[-max_chars:]
            return text
        return ""

    def _toggle_log_preview(self) -> None:
        if self.log_preview_box.isVisible():
            self.log_preview_box.hide()
            self.log_preview_button.set_label("展开日志")
            self.log_preview_button.set_icon_name("scroll-text")
            return
        tail = self._latest_log_tail()
        self.log_preview_text.set_text(
            tail if tail else tf("暂无日志内容（{path}）", path=LOGS_DIR / "yes-nk.log")
        )
        self.log_preview_box.show()
        self.log_preview_button.set_label("收起日志")
        self.log_preview_button.set_icon_name("chevron-up")

    # ------------------------------------------------------------ refresh

    def refresh(self) -> None:
        self._sync_theme_switch()
        state = self._state()
        if state is not None:
            self.autorun_toggle.set_checked_quietly(bool(getattr(state, "autorun_enabled", False)))
            self.autorun_clone_toggle.set_checked_quietly(
                bool(getattr(state, "autorun_in_clone", False))
            )
            mode = str(getattr(state, "run_mode", "desktop_clone") or "desktop_clone")
            if mode in MODE_OPTIONS:
                if self.mode_switch.value() != mode:
                    self.mode_switch.set_value(mode)
                self.mode_row.set_sub(MODE_DESCRIPTIONS.get(mode, ""))
            if not self.game_path_edit.hasFocus():
                current_path = str(getattr(state, "game_exe_path", "") or "")
                if self.game_path_edit.text() != current_path:
                    self.game_path_edit.setText(current_path)

        click_jitter = _lazy("yes_nk.utils.click_jitter")
        if click_jitter is not None and callable(getattr(click_jitter, "enabled", None)):
            try:
                self.jitter_toggle.set_checked_quietly(bool(click_jitter.enabled()))
            except Exception:
                pass
        self.wait_row.set_sub(self._waits_text())
        self.takeover_toggle.set_checked_quietly(
            _module_flag("yes_nk.utils.takeover", "takeover", True)
        )
        self.tray_toggle.set_checked_quietly(
            _module_flag("yes_nk.utils.tray_mode", "tray_mode", False)
        )
        self.mute_toggle.set_checked_quietly(
            _module_flag("yes_nk.utils.game_sound", "game_sound", False)
        )
        self.status_bar_toggle.set_checked_quietly(
            _module_flag("yes_nk.utils.game_status_bar", "game_status_bar", False)
        )
        self._show_hotkeys()
        from yes_nk.utils import player_call

        try:
            self.call_sound_toggle.set_checked_quietly(bool(player_call.sound_on()))
            volume = int(player_call.volume())
            if int(self.call_volume_slider.value()) != volume:
                self.call_volume_slider.blockSignals(True)
                self.call_volume_slider.setValue(volume)
                self.call_volume_slider.blockSignals(False)
        except Exception:
            pass

        self._update_notify_row()
        self.schedule_row.set_sub(schedule_ui.active_summary())
        self.accounts_row.set_sub(self._accounts_sub())

        self._sync_hdr_toggle()
        from yes_nk.utils import frame_recorder

        try:
            self.frame_recorder_toggle.set_checked_quietly(
                bool(frame_recorder.configured_enabled())
            )
        except Exception:
            pass


__all__ = ["HubRow", "SettingsPage"]
