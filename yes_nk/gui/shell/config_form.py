"""基于 ParamSpec 的动态参数表单（支持 Toggle / Segmented / Select / Stepper / Slider / ⓘ Hint / 依赖联动 / 安全提示）。"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QGridLayout, QLineEdit, QSizePolicy, QWidget

from yes_nk.gui import theme
from yes_nk.gui.shell.widgets import (
    Alert,
    Button,
    IconLabel,
    Inset,
    Segmented,
    Select,
    Slider,
    Stepper,
    Text,
    Toggle,
    attach_hint,
    hbox,
    vbox,
)
from yes_nk.gui.task_config_store import ParamSpec, coerce_param_value

SEGMENTED_MAX_OPTIONS = 4
SEGMENTED_MAX_TEXT = 26
STEPPER_MAX_SPAN = 15
SLIDER_WIDTH = theme.size("control_md") * 6


class _BoolToggle(Toggle):
    """为 Toggle 补齐统一的 ``value()`` / ``setValue()`` 接口。"""

    def value(self) -> bool:
        return bool(self.isChecked())

    def setValue(self, val: Any) -> None:
        self.setChecked(bool(val))


class _ChoiceSegmented(Segmented):
    """为 Segmented 补齐统一的 ``setValue()`` 接口。"""

    def setValue(self, val: Any) -> None:
        target = str(val)
        if target != self.value():
            self.set_value(target)
            if self.value() == target and not self.signalsBlocked():
                self.changed.emit(target)


class _ChoiceSelect(Select):
    """为 Select 补齐统一的 ``value()`` / ``setValue()`` 接口。"""

    def value(self) -> str:
        return self.currentText()

    def setValue(self, val: Any) -> None:
        text = str(val if val is not None else "")
        for idx in range(self.count()):
            if self.itemData(idx) == text or (
                idx == self.currentIndex() and self.currentText() == text
            ):
                self.setCurrentIndex(idx)
                return
        self.setCurrentText(text)


class _IntStepper(Stepper):
    """修正内部输入高度以避免在部分字体缩放下触发 ui_fit_audit 挤压告警。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._edit.setStyleSheet("QLineEdit#stepperEdit { padding: 0px; margin: 0px; }")
        self._fit_height()

    def _fit_height(self) -> None:
        edit_h = max(20, self._edit.minimumSizeHint().height())
        self._edit.setFixedHeight(edit_h)
        target = max(theme.size("control_md"), edit_h + 6)
        self.setFixedHeight(target)


class _FloatSlider(Slider):
    """带精度与统一值语义的浮点滑动条。"""


class _StrLineEdit(QLineEdit):
    """遵循当前主题令牌的单行文本输入框，提供 ``value()`` / ``setValue()``。"""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setFixedHeight(theme.size("control_md"))
        self.setMinimumWidth(140)
        self._apply_theme()
        theme.on_theme_changed(self, self._apply_theme)

    def _apply_theme(self) -> None:
        t = theme.tokens()
        radius = int(theme.size("corner_small"))
        self.setStyleSheet(
            f"QLineEdit {{ background: {t['well']}; color: {t['ink']};"
            f" border: 1px solid {t['line2']}; border-radius: {radius}px;"
            f" padding: 0px 10px; font-size: {theme.size('text_md')}px; }}"
            f"QLineEdit:focus {{ border-color: {t['primary']}; }}"
            f"QLineEdit:disabled {{ color: {t['ink3']}; background: {t['inset']}; }}"
        )

    def value(self) -> str:
        return self.text()

    def setValue(self, val: Any) -> None:
        self.setText("" if val is None else str(val))


class ConfigForm(QWidget):
    """基于 ``ParamSpec`` 列表自动构建的响应式配置表单。

    - 主业务参数渲染在 ``primary_card``（``Inset``）中；
    - ``section == "advanced"`` 参数收纳在可折叠 ``advanced_card`` 中，通过 ``btn_toggle_advanced`` 展开；
    - 通过 ``param_widgets[key]`` 暴露统一拥有 ``.value()`` / ``.setValue()`` 的控件，
      同时通过 ``widget_entries[key]`` 暴露 ``(ParamSpec, widget)`` 元组以兼容宿主映射。
    """

    value_changed = Signal(str, object)

    def __init__(
        self,
        specs: Iterable[ParamSpec],
        values: dict[str, Any] | None = None,
        *,
        on_change: Callable[[str, Any], None] | None = None,
        parent: QWidget | None = None,
        advanced_expanded: bool = False,
        advanced_title: str = "高级识别与调试参数",
    ) -> None:
        super().__init__(parent)
        self.specs: list[ParamSpec] = list(specs)
        self._spec_map: dict[str, ParamSpec] = {s.key: s for s in self.specs}
        self.values: dict[str, Any] = {
            s.key: coerce_param_value(s, (values or {}).get(s.key, s.default))
            for s in self.specs
        }
        self._on_change = on_change
        self._advanced_expanded = bool(advanced_expanded)
        self._advanced_title = advanced_title
        self._syncing = False

        self.param_widgets: dict[str, QWidget] = {}
        self.widget_entries: dict[str, tuple[ParamSpec, QWidget]] = {}
        self._row_meta: dict[str, dict[str, Any]] = {}

        root = vbox(self, (0, 0, 0, 0), 10)

        self.primary_card = Inset(self)
        self.primary_grid = QGridLayout(self.primary_card)
        self.primary_grid.setContentsMargins(16, 14, 16, 14)
        self.primary_grid.setHorizontalSpacing(14)
        self.primary_grid.setVerticalSpacing(10)
        self.primary_grid.setColumnStretch(0, 1)
        root.addWidget(self.primary_card)

        self.btn_toggle_advanced = Button(
            f"▸  展开{self._advanced_title}（OCR / 模板阈值 / 等待时间）",
            "flat",
            size="sm",
            parent=self,
            on_click=lambda: self.toggle_advanced(),
        )
        self.btn_toggle_advanced.setStyleSheet("text-align:left; padding:2px 4px;")
        root.addWidget(self.btn_toggle_advanced)

        self.advanced_card = Inset(self)
        self.advanced_grid = QGridLayout(self.advanced_card)
        self.advanced_grid.setContentsMargins(16, 12, 16, 12)
        self.advanced_grid.setHorizontalSpacing(14)
        self.advanced_grid.setVerticalSpacing(10)
        self.advanced_grid.setColumnStretch(0, 1)
        root.addWidget(self.advanced_card)

        self._build_rows()
        self._apply_advanced_visibility()
        self.sync_dependencies()

    def _build_rows(self) -> None:
        business_specs = [s for s in self.specs if s.section != "advanced"]
        advanced_specs = [s for s in self.specs if s.section == "advanced"]

        if business_specs:
            self._populate_grid(self.primary_grid, business_specs)
        else:
            self.primary_grid.addWidget(
                Text("该任务无需额外业务参数，启用后自动按默认规则运行。", "muted", wrap=True),
                0,
                0,
                1,
                2,
            )

        if advanced_specs:
            self._populate_grid(self.advanced_grid, advanced_specs)
            self.btn_toggle_advanced.show()
        else:
            self.btn_toggle_advanced.hide()
            self.advanced_card.hide()

    def _populate_grid(self, grid: QGridLayout, specs: list[ParamSpec]) -> None:
        row_idx = 0
        for spec in specs:
            label_box, title_lbl = self._make_label(spec)
            ctrl = self._make_control(spec, self.values.get(spec.key, spec.default))
            align = Qt.AlignmentFlag.AlignVCenter
            if not isinstance(ctrl, QLineEdit):
                align |= Qt.AlignmentFlag.AlignRight
            grid.addWidget(label_box, row_idx, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(ctrl, row_idx, 1, align)
            row_idx += 1

            warn_alert: Alert | None = None
            if spec.safety_warn:
                warn_alert = Alert("warn", self, text=spec.safety_warn)
                warn_alert.setVisible(bool(self.values.get(spec.key)))
                grid.addWidget(warn_alert, row_idx, 0, 1, 2)
                row_idx += 1

            self.param_widgets[spec.key] = ctrl
            self.widget_entries[spec.key] = (spec, ctrl)
            self._row_meta[spec.key] = {
                "spec": spec,
                "label_box": label_box,
                "title_lbl": title_lbl,
                "control": ctrl,
                "warn_alert": warn_alert,
            }

    def _make_label(self, spec: ParamSpec) -> tuple[QWidget, Text]:
        box = QWidget(self)
        row = hbox(box, (0, 0, 0, 0), 5)
        title = Text(spec.key, "sub", box, wrap=True)
        row.addWidget(title)
        cleaned = str(spec.help_text or "").strip()
        if cleaned:
            info = IconLabel("info", 14, "ink3", parent=box)
            info.setCursor(Qt.CursorShape.PointingHandCursor)
            attach_hint(info, cleaned)
            attach_hint(box, cleaned)
            row.addWidget(info, 0, Qt.AlignmentFlag.AlignVCenter)
        return box, title

    def _make_control(self, spec: ParamSpec, cur_val: Any) -> QWidget:
        key = spec.key
        if spec.kind == "bool":
            toggle = _BoolToggle(bool(cur_val), self)
            toggle.setObjectName(f"param::{key}")
            toggle.toggled.connect(lambda checked, pk=key: self._handle_change(pk, bool(checked)))
            return toggle

        if spec.kind == "choice":
            choices = list(spec.choices)
            cur_txt = str(cur_val if cur_val is not None else spec.default)
            if cur_txt and cur_txt not in choices:
                choices.append(cur_txt)
            use_segmented = (
                not spec.editable_choice
                and 0 < len(choices) <= SEGMENTED_MAX_OPTIONS
                and sum(len(str(opt)) for opt in choices) <= SEGMENTED_MAX_TEXT
            )
            if use_segmented:
                seg = _ChoiceSegmented(choices, cur_txt, self, accent=True)
                seg.setObjectName(f"param::{key}")
                seg.changed.connect(lambda val, pk=key: self._handle_change(pk, str(val)))
                return seg
            combo = _ChoiceSelect(self)
            combo.setObjectName(f"param::{key}")
            combo.setMinimumWidth(130)
            for option in choices:
                combo.addItem(str(option), userData=str(option))
            combo.setValue(cur_txt)
            combo.currentIndexChanged.connect(
                lambda _idx, pk=key, c=combo: self._handle_change(pk, c.currentText())
            )
            return combo

        if spec.kind == "int":
            low = int(spec.min_val if spec.min_val is not None else 0)
            high = int(spec.max_val if spec.max_val is not None else 999)
            step = int(spec.step if spec.step is not None else 1)
            val = int(cur_val if cur_val is not None else spec.default)
            if spec.min_val is not None and spec.max_val is not None and (high - low) > STEPPER_MAX_SPAN:
                slider = Slider(self, decimals=0)
                slider.setObjectName(f"param::{key}")
                slider.setRange(low, high)
                slider.setSingleStep(step)
                slider.setValue(val)
                slider.setFixedWidth(SLIDER_WIDTH)
                slider.valueChanged.connect(lambda v, pk=key: self._handle_change(pk, int(v)))
                return slider
            stepper = _IntStepper(self)
            stepper.setObjectName(f"param::{key}")
            stepper.setRange(low, high)
            stepper.setSingleStep(step)
            stepper.setValue(val)
            stepper.valueChanged.connect(lambda v, pk=key: self._handle_change(pk, int(v)))
            return stepper

        if spec.kind == "float":
            low_f = float(spec.min_val if spec.min_val is not None else 0.0)
            high_f = float(spec.max_val if spec.max_val is not None else 100.0)
            step_f = float(spec.step if spec.step is not None else 0.1)
            val_f = float(cur_val if cur_val is not None else spec.default)
            decimals = max(1, int(spec.decimals))
            slider = _FloatSlider(self, decimals=decimals)
            slider.setObjectName(f"param::{key}")
            slider.setRange(low_f, high_f)
            slider.setSingleStep(step_f)
            slider.setValue(val_f)
            slider.setFixedWidth(SLIDER_WIDTH)
            slider.valueChanged.connect(lambda v, pk=key: self._handle_change(pk, float(v)))
            return slider

        edit = _StrLineEdit("" if cur_val is None else str(cur_val), self)
        edit.setObjectName(f"param::{key}")
        edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        if spec.placeholder:
            edit.setPlaceholderText(spec.placeholder)
        edit.editingFinished.connect(lambda pk=key, w=edit: self._handle_change(pk, w.text()))
        return edit

    def _handle_change(self, key: str, raw_value: Any) -> None:
        if self._syncing:
            return
        spec = self._spec_map.get(key)
        coerced = coerce_param_value(spec, raw_value) if spec is not None else raw_value
        self.values[key] = coerced
        self.sync_dependencies()
        self.value_changed.emit(key, coerced)
        if self._on_change is not None:
            self._on_change(key, coerced)

    def _dependency_active(self, spec: ParamSpec) -> bool:
        seen: set[str] = set()
        current: ParamSpec | None = spec
        while current is not None and current.depends_on is not None:
            if current.key in seen:
                break
            seen.add(current.key)
            parent_key, expected = current.depends_on
            actual = self.values.get(parent_key)
            if actual != expected:
                return False
            current = self._spec_map.get(parent_key)
        return True

    def sync_dependencies(self) -> None:
        """根据 ``depends_on`` 与 ``safety_warn`` 实时更新行启用态与安全警示横幅。"""
        for key, meta in self._row_meta.items():
            spec: ParamSpec = meta["spec"]
            active = self._dependency_active(spec)
            ctrl: QWidget = meta["control"]
            label_box: QWidget = meta["label_box"]
            title_lbl: Text = meta["title_lbl"]
            ctrl.setEnabled(active)
            label_box.setEnabled(active)
            title_lbl.set_role("sub" if active else "muted")
            warn_alert: Alert | None = meta["warn_alert"]
            if warn_alert is not None:
                warn_alert.setVisible(active and bool(self.values.get(key)))

    def is_row_enabled(self, key: str) -> bool:
        ctrl = self.param_widgets.get(key)
        return bool(ctrl.isEnabled()) if ctrl is not None else False

    def get_value(self, key: str) -> Any:
        return self.values.get(key)

    def set_value(self, key: str, value: Any, *, emit: bool = True) -> None:
        spec = self._spec_map.get(key)
        ctrl = self.param_widgets.get(key)
        coerced = coerce_param_value(spec, value) if spec is not None else value
        self.values[key] = coerced
        if ctrl is not None:
            self._syncing = not emit
            try:
                ctrl.blockSignals(True)
                try:
                    if hasattr(ctrl, "setValue"):
                        ctrl.setValue(coerced)  # type: ignore[attr-defined]
                finally:
                    ctrl.blockSignals(False)
            finally:
                self._syncing = False
        self.sync_dependencies()
        if emit:
            self.value_changed.emit(key, coerced)
            if self._on_change is not None:
                self._on_change(key, coerced)

    def set_values(self, values: dict[str, Any]) -> None:
        self._syncing = True
        try:
            for spec in self.specs:
                coerced = coerce_param_value(spec, values.get(spec.key, spec.default))
                self.values[spec.key] = coerced
                ctrl = self.param_widgets.get(spec.key)
                if ctrl is not None and hasattr(ctrl, "setValue"):
                    ctrl.blockSignals(True)
                    try:
                        ctrl.setValue(coerced)  # type: ignore[attr-defined]
                    finally:
                        ctrl.blockSignals(False)
        finally:
            self._syncing = False
        self.sync_dependencies()

    def reset_values(self, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
        target = {
            s.key: (defaults or {}).get(s.key, s.default)
            for s in self.specs
        }
        self.set_values(target)
        return dict(self.values)

    def is_advanced_expanded(self) -> bool:
        return self._advanced_expanded

    def toggle_advanced(self, expanded: bool | None = None) -> bool:
        self._advanced_expanded = (
            (not self._advanced_expanded) if expanded is None else bool(expanded)
        )
        self._apply_advanced_visibility()
        return self._advanced_expanded

    def _apply_advanced_visibility(self) -> None:
        has_adv = any(s.section == "advanced" for s in self.specs)
        if not has_adv:
            self.btn_toggle_advanced.hide()
            self.advanced_card.hide()
            return
        self.advanced_card.setVisible(self._advanced_expanded)
        arrow = "▾" if self._advanced_expanded else "▸"
        action = "收起" if self._advanced_expanded else "展开"
        self.btn_toggle_advanced.set_label(
            f"{arrow}  {action}{self._advanced_title}（OCR / 模板阈值 / 等待时间）"
        )
