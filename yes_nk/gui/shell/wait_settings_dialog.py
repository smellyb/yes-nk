"""「等待与速度」设置浮窗：速度档位 + 启动/登录等待上限与重试次数。

- 顶部 ``Segmented`` 速度档位（极速 0.75× / 标准 1.0× / 稳健 1.35×）；
- 4 行 ``Slider`` 对应 ``yes_nk.utils.wait_settings.SETTINGS``；
- 「恢复默认」仅重置界面，「保存」才写入 ``configs/wait_settings.json``。
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell.floating import Floating, Panel
from yes_nk.gui.shell.run_confirm import HeroIcon
from yes_nk.gui.shell.widgets import (
    Button,
    Inset,
    Segmented,
    Separator,
    Slider,
    Text,
    hbox,
    t,
    tf,
    vbox,
)
from yes_nk.utils import wait_settings

PANEL_WIDTH = 580
SPIN_WIDTH = theme.size("control_md") * 7

SPEED_ORDER = ("fast", "normal", "safe")
SPEED_LABELS = {
    "fast": "极速 0.75×",
    "normal": "标准 1.0×",
    "safe": "稳健 1.35×",
}
ROW_TITLES = {
    wait_settings.START_TIMEOUT: "启动游戏等待上限",
    wait_settings.START_RETRIES: "启动失败重试次数",
    wait_settings.LOGIN_HOME_WAIT: "登录大厅等待上限",
    wait_settings.LOGIN_GIVE_UP: "登录连续失败放弃次数",
}


class WaitSettingsDialog(Floating):
    """等待与速度设置浮窗（居中模态）。"""

    PANEL_WIDTH = PANEL_WIDTH - 2 * Panel.SHADOW
    MARGIN = 64
    PAD = (24, 20)
    SPACING = 12

    def __init__(
        self,
        values: dict | QWidget | None = None,
        parent: QWidget | None = None,
    ) -> None:
        # 兼容 WaitSettingsDialog(parent) 与 WaitSettingsDialog(values, parent) 两种调用
        if isinstance(values, QWidget) and parent is None:
            parent, values = values, None
        super().__init__(parent)
        supplied = dict(values) if isinstance(values, dict) else {}

        column = self.column
        head = hbox(None, (0, 0, 0, 0), 12)
        head.addWidget(HeroIcon("clock", 40), 0, Qt.AlignmentFlag.AlignTop)
        titles = vbox(None, (0, 0, 0, 0), 2)
        titles.addWidget(Text("等待与速度倍率", "h1"))
        titles.addWidget(
            Text(
                "网络慢或电脑卡、常常等到超时的话把等待调大；档位会等比缩放等待时长（仍受各自上下限约束）。",
                "sub",
                wrap=True,
            )
        )
        head.addLayout(titles, 1)
        column.addLayout(head)

        speed_row = hbox(None, (0, 0, 0, 0), 10)
        speed_row.addWidget(Text("速度档位", "h3"), 0, Qt.AlignmentFlag.AlignVCenter)
        current_mode = wait_settings.speed_mode()
        self.speed_switch = self.speed_segmented = Segmented(
            SPEED_ORDER,
            current_mode,
            self.panel,
            labels=SPEED_LABELS,
            accent=True,
        )
        self.speed_switch.changed.connect(self._speed_changed)
        speed_row.addWidget(self.speed_switch, 0, Qt.AlignmentFlag.AlignVCenter)
        speed_row.addStretch(1)
        column.addLayout(speed_row)

        self.scale_note = Text("", "muted", wrap=True)
        column.addWidget(self.scale_note)

        group = Inset(self.panel)
        group_box = vbox(group, (14, 6, 14, 6), 0)
        self.spins: dict[wait_settings.Setting, Slider] = {}
        for index, setting in enumerate(wait_settings.SETTINGS):
            if index:
                group_box.addWidget(Separator())
            row = hbox(None, (0, 8, 0, 8), 12)
            texts = vbox(None, (0, 0, 0, 0), 1)
            title = ROW_TITLES.get(setting, setting.title)
            texts.addWidget(Text(title, "h3"))
            texts.addWidget(
                Text(
                    tf(
                        "{sub}（{low}–{high} {unit}，默认 {default}）",
                        sub=t(setting.sub),
                        low=setting.low,
                        high=setting.high,
                        unit=t(setting.unit),
                        default=setting.default,
                    ),
                    "muted",
                    wrap=True,
                )
            )
            row.addLayout(texts, 1)
            spin = Slider()
            spin.setRange(setting.low, setting.high)
            spin.setSuffix(setting.unit)
            spin.setFixedWidth(SPIN_WIDTH)
            spin.setSingleStep(10 if setting.unit == "秒" else 1)
            initial = supplied.get(setting)
            if initial is None:
                initial = wait_settings.get(setting)
            spin.setValue(initial)
            row.addWidget(spin, 0, Qt.AlignmentFlag.AlignVCenter)
            group_box.addLayout(row)
            self.spins[setting] = spin
        Slider.same_box_width(self.spins.values())
        column.addWidget(group)

        buttons = hbox(None, (0, 6, 0, 0), 8)
        self.reset_button = Button("恢复默认", "ghost", "rotate-ccw", "sm", on_click=self._reset)
        buttons.addWidget(self.reset_button)
        buttons.addStretch(1)
        self.cancel_button = Button("取消", "secondary", on_click=self.reject)
        buttons.addWidget(self.cancel_button)
        self.save_button = Button("保存", "primary", on_click=self.accept)
        self.ok_button = self.save_button
        buttons.addWidget(self.save_button)
        column.addLayout(buttons)
        self._update_scale_note()

    # ------------------------------------------------------------ helpers

    def speed_mode_value(self) -> str:
        return str(self.speed_switch.value() or wait_settings.DEFAULT_SPEED_MODE)

    def speed_mode(self) -> str:
        return self.speed_mode_value()

    def values(self) -> dict:
        return {setting: spin.value() for setting, spin in self.spins.items()}

    def _speed_changed(self, _mode: str) -> None:
        self._update_scale_note()

    def _update_scale_note(self) -> None:
        mode = self.speed_mode_value()
        scale = wait_settings.WAIT_SCALES.get(mode, 1.0)
        self.scale_note.set_text(
            tf(
                "当前档位按 {scale}× 缩放等待时间；启动游戏等待 {start} 秒、登录大厅等待 {login} 秒。",
                scale=f"{scale:g}",
                start=wait_settings.scaled(wait_settings.START_TIMEOUT, mode),
                login=wait_settings.scaled(wait_settings.LOGIN_HOME_WAIT, mode),
            )
        )

    def _reset(self) -> None:
        for setting, spin in self.spins.items():
            spin.setValue(setting.default)
        self.speed_switch.set_value(wait_settings.DEFAULT_SPEED_MODE)
        self._update_scale_note()

    def save(self) -> None:
        wait_settings.set_values(self.values())
        wait_settings.set_speed_mode(self.speed_mode_value())

    def accept(self) -> None:
        self.save()
        super().accept()

    def mouseReleaseEvent(self, event) -> None:
        if not self.panel.geometry().contains(event.position().toPoint()):
            self.reject()
        super().mouseReleaseEvent(event)


def ask(window: QWidget | None) -> bool:
    """显示等待与速度设置；点击「保存」后返回 True，取消返回 False。"""
    current = {setting: wait_settings.get(setting) for setting in wait_settings.SETTINGS}
    dialog = WaitSettingsDialog(current, window)
    if not dialog.exec():
        return False
    return True


__all__ = ["WaitSettingsDialog", "SPEED_LABELS", "ask"]
