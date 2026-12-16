"""任务设定页面：22 条 NIKKE 流水线筛选/拼音搜索/快捷预设 + 主从双栏 + WeekDots + ConfigForm + 实时画面微调抽屉。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QLineEdit, QSizePolicy, QWidget

from yes_nk.gui import theme
from yes_nk.gui.controller import (
    BASIC_DAILY_KEYS,
    DEFAULT_DAILY_TOGGLES,
    DesktopClientController,
    PIPELINE_CATEGORIES,
    filter_tasks,
    get_task_ui_meta,
)
from yes_nk.gui.shell import actions, data, motion
from yes_nk.gui.shell.config_form import ConfigForm
from yes_nk.gui.shell.page import Page, pill, set_pill
from yes_nk.gui.shell.progress_button import ProgressButton
from yes_nk.gui.shell.widgets import (
    Alert,
    Button,
    Card,
    IconTile,
    Inset,
    Segmented,
    Separator,
    StateIcon,
    Text,
    Toggle,
    WeekDots,
    clear_layout,
    flow_container,
    fmt_duration,
    hbox,
    vbox,
)
from yes_nk.gui.task_config_store import (
    ParamSpec,
    get_task_class_for_key,
    get_task_config_path,
    get_task_description,
    get_task_param_specs,
    load_task_config,
    reset_task_config_defaults,
    save_task_config,
)
from yes_nk.tasks import run_history

_FREQ_SHORT = {"daily": "日", "weekly": "周", "event": "活"}
_FREQ_LABEL = {"daily": "每日任务", "weekly": "每周任务", "event": "限时/活动"}


def _recent_seven_days(record: dict[str, Any] | None) -> list[bool | None]:
    """将 ``RunHistoryStore`` 的 ``days`` 字典映射为从早到晚最近 7 个游戏日状态。"""
    days_map = (record or {}).get("days")
    if not isinstance(days_map, dict):
        return [None] * 7
    today_str = run_history.game_day_key()
    try:
        today_date = datetime.strptime(today_str, "%Y-%m-%d").date()
    except ValueError:
        return [None] * 7
    out: list[bool | None] = []
    for offset in range(6, -1, -1):
        key = (today_date - timedelta(days=offset)).isoformat()
        if key in days_map:
            out.append(bool(days_map[key]))
        else:
            out.append(None)
    return out


class _SearchInput(QLineEdit):
    """主题自适应的轻量搜索输入框（支持中文名与拼音首字母过滤）。"""

    def __init__(self, placeholder: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(True)
        self.setFixedHeight(theme.size("control_md"))
        self.setMinimumWidth(180)
        self._apply_theme()
        theme.on_theme_changed(self, self._apply_theme)

    def _apply_theme(self) -> None:
        t = theme.tokens()
        radius = int(theme.size("control_md") // 2)
        self.setStyleSheet(
            f"QLineEdit {{ background: {t['well']}; color: {t['ink']};"
            f" border: 1px solid {t['line2']}; border-radius: {radius}px;"
            f" padding: 0px 12px; font-size: {theme.size('text_sm')}px; }}"
            f"QLineEdit:focus {{ border-color: {t['primary']}; }}"
        )


class TaskRow(QWidget):
    """左侧任务列表行：Lucide 图标 + 短名 + 周期标签 + 当日完成状态点。"""

    def __init__(
        self,
        key: str,
        meta: dict[str, Any],
        on_click: Callable[[str], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.key = key
        self._selected = False
        self._hover = motion.HoverFade(self, self.update)
        self._on_click = on_click
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(key)

        row = hbox(self, (8, 6, 8, 6), 8)
        self.tile = IconTile(meta["icon"], 26, 15, self, kind=meta["kind"])
        self.tile.follow_hover(self)
        row.addWidget(self.tile)

        self.name_lbl = Text(meta["short_name"], "h3", self, elide=True)
        self.name_lbl.setToolTip(key)
        row.addWidget(self.name_lbl, 1)

        freq = meta.get("frequency", "daily")
        self.freq_tag = Text(_FREQ_SHORT.get(freq, "日"), "tag", self)
        row.addWidget(self.freq_tag)

        self.mark = StateIcon("wait", 14, self)
        row.addWidget(self.mark)

        self.state_lbl = Text("", "muted", self, elide=True)
        row.addWidget(self.state_lbl)
        self.setFixedHeight(40)

    def set_selected(self, selected: bool) -> None:
        if selected != self._selected:
            self._selected = selected
            self.update()

    def set_state(self, state_kind: str, text: str) -> None:
        self.mark.set_state(state_kind)
        self.state_lbl.set_text(text)
        self.state_lbl.setVisible(bool(text))
        self.state_lbl.set_role("ok" if state_kind == "done" else ("bad" if state_kind == "fail" else "muted"))
        self.tile.set_off(state_kind == "off")

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_click(self.key)
        super().mouseReleaseEvent(event)

    def paintEvent(self, _event) -> None:
        hover = self._hover.value
        if not (self._selected or hover > 0):
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(
            theme.color("row_on") if self._selected else theme.color("ink", 0.04 * hover)
        )
        painter.drawRoundedRect(QRectF(self.rect()), theme.corner(5), theme.corner(5))
        if self._selected:
            painter.setBrush(theme.color("row_on_bar"))
            painter.drawRoundedRect(QRectF(0, 8, 3, self.height() - 16), 1.5, 1.5)


class TaskPage(Page):
    """22 条日常流水线的筛选、分组清单与可视化参数配置中心。"""

    interval = 2500
    task_toggled = Signal(str, bool)

    def __init__(
        self,
        controller: DesktopClientController | None = None,
        *,
        on_run_batch: Callable[[], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        config_dir: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(
            "shellTasks",
            "任务设定",
            "按分类或拼音首字母秒找 22 条日常流水线；点击左侧项目调整参数并实时生效",
            parent,
        )
        self.controller = controller or DesktopClientController()
        self._on_run_batch_cb = on_run_batch
        self._on_log_cb = on_log or (lambda _m: None)
        self._config_dir = config_dir

        self._category_filter: str = "全部"
        self._search_query: str = ""
        self._only_checked: bool = False
        self._selected_key: str = next(iter(DEFAULT_DAILY_TOGGLES))
        self._built_detail_key: str | None = None
        self._advanced_expanded: bool = False
        self._live_drawer_expanded: bool = False
        self._live_widget: Any = None
        self._last_list_sig: Any = None

        self._rows: dict[str, TaskRow] = {}
        self.config_form: ConfigForm | None = None
        self._detail_toggle: Toggle | None = None
        self._run_one_btn: ProgressButton | None = None
        self._feedback_alert_wrap: QWidget | None = None
        self._feedback_alert_col: Any = None
        self._stat_state: Text | None = None
        self._stat_time: Text | None = None
        self._stat_eta: Text | None = None
        self._stat_week: WeekDots | None = None
        self._param_status_lbl: Text | None = None
        self._live_drawer_wrap: QWidget | None = None
        self._live_drawer_btn: Button | None = None
        self._live_coord_pill: Text | None = None

        self.start_button = self.add_action(
            Button("一键完成日常", "primary", "play", on_click=self._start_batch)
        )

        # 顶部筛选与快捷预设栏
        self.filter_card = Card()
        f_col = vbox(self.filter_card, (14, 12, 14, 12), 10)

        categories = ("全部",) + PIPELINE_CATEGORIES
        self.category_seg = Segmented(categories, "全部", self.filter_card, accent=True)
        self.category_seg.changed.connect(self._on_category_changed)
        self.search_input = _SearchInput("搜索任务或拼音（如 jjc）", self.filter_card)
        self.search_input.setMinimumWidth(150)
        self.search_input.setMaximumWidth(260)
        self.search_input.textChanged.connect(self._on_search_changed)
        top_flow_box, _ = flow_container([self.category_seg, self.search_input], spacing=8)
        f_col.addWidget(top_flow_box)

        self.btn_preset_all = Button("全开", "secondary", "check", "sm", self.filter_card, on_click=lambda: self._apply_preset("all"))
        self.btn_preset_basic = Button("基础日常 (8)", "secondary", "list-checks", "sm", self.filter_card, on_click=lambda: self._apply_preset("basic"))
        self.btn_filter_checked = Button("仅已勾", "secondary", "sliders-horizontal", "sm", self.filter_card, on_click=self._toggle_only_checked)
        self.btn_preset_clear = Button("全清", "secondary", "list-x", "sm", self.filter_card, on_click=lambda: self._apply_preset("clear"))
        self.filter_summary_lbl = Text("", "muted", self.filter_card, elide=True)
        preset_flow_box, _ = flow_container(
            [
                self.btn_preset_all,
                self.btn_preset_basic,
                self.btn_filter_checked,
                self.btn_preset_clear,
                self.filter_summary_lbl,
            ],
            spacing=8,
        )
        f_col.addWidget(preset_flow_box)
        self.body.addWidget(self.filter_card)

        # 主从双栏
        columns = hbox(None, (0, 0, 0, 0), 12)

        self.list_card = Card()
        self.list_card.setFixedWidth(238)
        self.list_card.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self.list_layout = vbox(self.list_card, (8, 10, 8, 10), 2)
        left_col = vbox(None, (0, 0, 0, 0), 0)
        left_col.addWidget(self.list_card)
        left_col.addStretch(1)
        columns.addLayout(left_col)

        self.detail_card = Card()
        self.detail_layout = vbox(self.detail_card, (18, 16, 18, 16), 12)
        right_col = vbox(None, (0, 0, 0, 0), 0)
        right_col.addWidget(self.detail_card)
        right_col.addStretch(1)
        columns.addLayout(right_col, 1)

        self.body.addLayout(columns)
        self.body.addStretch(1)
        self.refresh()

    # ---------------------------------------------------------------- 兼容别名

    def select(self, key: str | None) -> None:
        if key and key in DEFAULT_DAILY_TOGGLES:
            self._selected_key = key
        elif not self._selected_key:
            self._selected_key = next(iter(DEFAULT_DAILY_TOGGLES))
        self.refresh()

    def select_task(self, key: str) -> None:
        self.select(key)

    @property
    def task_param_widgets(self) -> dict[str, tuple[ParamSpec, QWidget]]:
        return dict(self.config_form.widget_entries) if self.config_form is not None else {}

    @property
    def detail_advanced_card(self) -> QWidget:
        if self.config_form is not None:
            return self.config_form.advanced_card
        return QWidget(self)

    @property
    def btn_toggle_advanced_params(self) -> Button:
        if self.config_form is not None:
            return self.config_form.btn_toggle_advanced
        return Button("", "flat", parent=self)

    # ---------------------------------------------------------------- 筛选与预设

    def _toggles(self) -> dict[str, bool]:
        if self.controller.state.daily_toggles is None:
            self.controller.state.daily_toggles = dict(DEFAULT_DAILY_TOGGLES)
        return self.controller.state.daily_toggles

    def _visible_keys(self) -> list[str]:
        keys = filter_tasks(self._search_query, self._category_filter)
        if self._only_checked:
            toggles = self._toggles()
            keys = [k for k in keys if toggles.get(k, False)]
        return keys

    def _on_category_changed(self, category: str) -> None:
        self._category_filter = category
        self.refresh()

    def _on_search_changed(self, text: str) -> None:
        self._search_query = text
        self.refresh()

    def _toggle_only_checked(self) -> None:
        self._only_checked = not self._only_checked
        self.btn_filter_checked.set_kind("primary" if self._only_checked else "secondary")
        self.refresh()

    def _clear_filters(self) -> None:
        self._category_filter = "全部"
        self._search_query = ""
        self._only_checked = False
        self.category_seg.set_value("全部")
        self.search_input.setText("")
        self.btn_filter_checked.set_kind("secondary")
        self.refresh()

    def _apply_preset(self, preset: str) -> None:
        toggles = self._toggles()
        for key in list(DEFAULT_DAILY_TOGGLES):
            if preset == "all":
                toggles[key] = True
            elif preset == "basic":
                toggles[key] = key in BASIC_DAILY_KEYS
            elif preset == "clear":
                toggles[key] = False
            else:
                toggles[key] = bool(DEFAULT_DAILY_TOGGLES.get(key, False))
        self.controller.save_state()
        data.sync_toggles_to_daily_task(toggles)
        self._on_log_cb(f"[任务设定] 已应用快捷预设：{preset}")
        self.refresh()
        self._show_feedback("ok", f"已应用预设并同步保存（当前已启用 {sum(1 for v in toggles.values() if v)} 项）。")

    # ---------------------------------------------------------------- 刷新与列表构建

    def refresh(self) -> None:
        toggles = self._toggles()
        enabled_total = sum(1 for v in toggles.values() if v)
        visible_keys = self._visible_keys()
        self.filter_summary_lbl.set_text(
            f"已加入一键日常 {enabled_total}/{len(toggles)} 项 · 匹配 {len(visible_keys)} 项"
        )

        if visible_keys and self._selected_key not in visible_keys:
            self._selected_key = visible_keys[0]

        list_sig = tuple((k, bool(toggles.get(k, False))) for k in visible_keys)
        if list_sig != self._last_list_sig:
            self._build_list(visible_keys, toggles)
            self._last_list_sig = list_sig

        store = run_history.default_store()
        for key, row in self._rows.items():
            row.set_selected(key == self._selected_key)
            meta = get_task_ui_meta(key)
            included = bool(toggles.get(key, False))
            rec = store.get(key)
            if store.done_today(key) or (meta["frequency"] == "weekly" and store.done_this_week(key)):
                row.set_state("done", "已完成")
            elif rec and rec.get("ok") is False and float(rec.get("finished") or 0) >= run_history.day_start_ts():
                row.set_state("fail", "失败")
            elif not included:
                row.set_state("off", "")
            else:
                row.set_state("wait", "")

        if self._selected_key != self._built_detail_key:
            self._build_detail(self._selected_key)
        self._refresh_detail_stats(self._selected_key)

    def _build_list(self, visible_keys: list[str], toggles: dict[str, bool]) -> None:
        clear_layout(self.list_layout)
        self._rows.clear()

        if not visible_keys:
            self.list_layout.addWidget(Text("没有匹配当前筛选条件的任务", "muted", wrap=True))
            self.list_layout.addWidget(
                Button("清除筛选", "secondary", "rotate-ccw", "sm", on_click=self._clear_filters)
            )
            return

        included_keys = [k for k in visible_keys if toggles.get(k, False)]
        excluded_keys = [k for k in visible_keys if not toggles.get(k, False)]

        if included_keys:
            head = Text("已加入一键日常", "eyebrow")
            head.setContentsMargins(8, 2, 8, 4)
            self.list_layout.addWidget(head)
            for key in included_keys:
                self._add_task_row(key)

        if excluded_keys:
            if included_keys:
                self.list_layout.addSpacing(6)
                self.list_layout.addWidget(Separator())
                self.list_layout.addSpacing(4)
            head_ex = Text("单独执行 / 未勾选", "eyebrow")
            head_ex.setContentsMargins(8, 2, 8, 4)
            self.list_layout.addWidget(head_ex)
            for key in excluded_keys:
                self._add_task_row(key)

    def _add_task_row(self, key: str) -> None:
        row = TaskRow(key, get_task_ui_meta(key), self.select, self.list_card)
        self.list_layout.addWidget(row)
        self._rows[key] = row

    # ---------------------------------------------------------------- 详情面板

    def _live_task_for(self, key: str, task_cls: type[Any] | None = None) -> Any:
        task = data.task_by_name(key)
        if task is not None or task_cls is None:
            return task
        for candidate in data.onetime_tasks():
            if type(candidate).__name__ == task_cls.__name__:
                return candidate
        return None

    def _build_detail(self, key: str) -> None:
        self._built_detail_key = key
        clear_layout(self.detail_layout)
        self._live_widget = None
        self._live_drawer_wrap = None
        self._live_drawer_btn = None
        self._live_coord_pill = None

        meta = get_task_ui_meta(key)
        task_cls = get_task_class_for_key(key)
        desc = (
            get_task_description(task_cls)
            if task_cls is not None
            else "未找到该任务的详细定义。"
        )
        toggles = self._toggles()
        included = bool(toggles.get(key, False))

        # 1. 头部信息卡区
        head = hbox(None, (0, 0, 0, 0), 12)
        head.addWidget(IconTile(meta["icon"], 46, 24, kind=meta["kind"]), 0, Qt.AlignmentFlag.AlignTop)
        titles = vbox(None, (0, 0, 0, 0), 6)
        title_line = hbox(None, (0, 0, 0, 0), 8)
        title_line.addWidget(Text(key, "h2", wrap=True), 1)
        title_line.addWidget(pill(meta["category"]))
        freq_pill = pill(_FREQ_LABEL.get(meta["frequency"], "每日任务"))
        if meta["frequency"] != "daily":
            set_pill(freq_pill, _FREQ_LABEL.get(meta["frequency"], "每日任务"), "run")
        title_line.addWidget(freq_pill)
        titles.addLayout(title_line)
        titles.addWidget(Text(desc, "sub", wrap=True))
        head.addLayout(titles, 1)
        self.detail_layout.addLayout(head)

        self._run_one_btn = ProgressButton(
            "立即单跑此项",
            "primary",
            "play",
            "sm",
            self.detail_card,
            on_click=lambda k=key: self._on_run_single_task(k),
            auto_start=False,
        )
        btn_reset = Button(
            "重置默认",
            "secondary",
            "rotate-ccw",
            "sm",
            self.detail_card,
            on_click=lambda k=key: self._on_reset_defaults(k),
        )
        head_btns_box, _ = flow_container([self._run_one_btn, btn_reset], spacing=8)
        self.detail_layout.addWidget(head_btns_box)

        # 操作条：加入一键日常开关
        action_bar = Inset()
        a_row = hbox(action_bar, (14, 10, 14, 10), 12)
        tog_text = vbox(None, (0, 0, 0, 0), 2)
        tog_text.addWidget(Text("加入一键日常", "h3"))
        tog_text.addWidget(Text("开启后将在一键完成日常与桌面分身中顺序执行", "muted", elide=True))
        a_row.addLayout(tog_text, 1)
        self._detail_toggle = Toggle(included, action_bar)
        self._detail_toggle.toggled.connect(lambda on, k=key: self._on_include_toggled(k, on))
        a_row.addWidget(self._detail_toggle)
        self.detail_layout.addWidget(action_bar)

        # 非阻塞内联反馈条
        self._feedback_alert_wrap = QWidget()
        self._feedback_alert_col = vbox(self._feedback_alert_wrap, (0, 0, 0, 0), 0)
        self._feedback_alert_wrap.hide()
        self.detail_layout.addWidget(self._feedback_alert_wrap)

        # 安全提示横幅
        if meta["safety_note"]:
            self.detail_layout.addWidget(Alert("warn", text=meta["safety_note"]))

        # 2. 历史统计条（今日状态 · 上次用时 · 预计耗时 · 最近 7 天 WeekDots）
        stats = Inset()
        s_row = hbox(stats, (12, 10, 12, 10), 10)

        col1 = vbox(None, (0, 0, 0, 0), 4)
        col1.addWidget(Text("本周状态" if meta["frequency"] == "weekly" else "今日状态", "muted"))
        self._stat_state = Text("-", "h3")
        col1.addWidget(self._stat_state)
        s_row.addLayout(col1, 1)

        col2 = vbox(None, (0, 0, 0, 0), 4)
        col2.addWidget(Text("上次用时", "muted"))
        self._stat_time = Text("-", "h3")
        col2.addWidget(self._stat_time)
        s_row.addLayout(col2, 1)

        col3 = vbox(None, (0, 0, 0, 0), 4)
        col3.addWidget(Text("预计耗时", "muted"))
        self._stat_eta = Text("-", "h3")
        col3.addWidget(self._stat_eta)
        s_row.addLayout(col3, 1)

        col4 = vbox(None, (0, 0, 0, 0), 4)
        col4.addWidget(Text("最近 7 天打卡", "muted"))
        dots_wrap = QWidget()
        dots_wrap.setFixedHeight(max(16, self._stat_state.sizeHint().height()))
        self._stat_week = WeekDots(dots_wrap)
        hbox(dots_wrap).addWidget(self._stat_week, 0, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        col4.addWidget(dots_wrap)
        s_row.addLayout(col4, 1)

        self.detail_layout.addWidget(stats)

        # 3. 参数表单区（ConfigForm）
        self.detail_layout.addWidget(Separator())
        param_head = hbox(None, (0, 0, 0, 0), 10)
        param_titles = vbox(None, (0, 0, 0, 0), 2)
        param_titles.addWidget(Text("详细参数调节", "h2"))
        self._param_status_lbl = Text(
            f"配置文件：configs/{task_cls.__name__}.json（调节后实时保存）" if task_cls else "",
            "muted",
            elide=True,
        )
        param_titles.addWidget(self._param_status_lbl)
        param_head.addLayout(param_titles, 1)
        param_head.addWidget(
            Button(
                "打开配置 JSON",
                "ghost",
                "folder-open",
                "sm",
                on_click=lambda k=key: self._open_task_json(k),
            )
        )
        self.detail_layout.addLayout(param_head)

        if task_cls is not None:
            specs = get_task_param_specs(task_cls)
            live_task = self._live_task_for(key, task_cls)
            values = load_task_config(task_cls, live_task=live_task, config_dir=self._config_dir)
            self.config_form = ConfigForm(
                specs,
                values,
                on_change=lambda _pk, _val, k=key, cls=task_cls: self._on_form_changed(k, cls),
                advanced_expanded=self._advanced_expanded,
            )
            self.config_form.btn_toggle_advanced.clicked.connect(self._sync_advanced_flag)
            self.detail_layout.addWidget(self.config_form)
        else:
            self.config_form = None

        # 4. 超越 BD2：折叠式「对照实时画面微调」抽屉（按需懒加载 LiveScreenshotWidget）
        drawer_btn_row = hbox(None, (0, 0, 0, 0), 0)
        self._live_drawer_btn = Button(
            "对照实时画面微调（后台抓图与坐标拾取）",
            "flat",
            "chevron-right",
            "sm",
            on_click=self._toggle_live_drawer,
        )
        drawer_btn_row.addWidget(self._live_drawer_btn, 0, Qt.AlignmentFlag.AlignLeft)
        drawer_btn_row.addStretch(1)
        self.detail_layout.addLayout(drawer_btn_row)

        self._live_drawer_wrap = Inset()
        drawer_col = vbox(self._live_drawer_wrap, (14, 12, 14, 12), 8)
        drawer_head = hbox(None, (0, 0, 0, 0), 8)
        drawer_head.addWidget(Text("点击预览画面可读取 1080P 归一化坐标，方便辅助调试阈值与位置", "muted", elide=True), 1)
        self._live_coord_pill = pill("尚未拾取坐标")
        drawer_head.addWidget(self._live_coord_pill)
        drawer_col.addLayout(drawer_head)
        self._live_drawer_wrap.hide()
        self.detail_layout.addWidget(self._live_drawer_wrap)

    def _sync_advanced_flag(self) -> None:
        if self.config_form is not None:
            self._advanced_expanded = self.config_form.is_advanced_expanded()

    def _toggle_live_drawer(self) -> None:
        if self._live_drawer_wrap is None or self._live_drawer_btn is None:
            return
        self._live_drawer_expanded = not self._live_drawer_expanded
        if self._live_drawer_expanded and self._live_widget is None:
            from yes_nk.gui.live_screenshot import create_live_screenshot_widget

            self._live_widget = create_live_screenshot_widget(self._live_drawer_wrap)
            if self._live_coord_pill is not None:
                self._live_widget.point_picked.connect(self._on_drawer_point_picked)
            lay = self._live_drawer_wrap.layout()
            if lay is not None:
                lay.addWidget(self._live_widget)
        self._live_drawer_wrap.setVisible(self._live_drawer_expanded)
        action = "收起" if self._live_drawer_expanded else "对照"
        self._live_drawer_btn.set_icon_name(
            "chevron-down" if self._live_drawer_expanded else "chevron-right"
        )
        self._live_drawer_btn.set_label(
            f"{action}实时画面微调（后台抓图与坐标拾取）"
        )

    def _on_drawer_point_picked(self, nx: float, ny: float) -> None:
        if self._live_coord_pill is None:
            return
        rx, ry = round(nx * 1920), round(ny * 1080)
        set_pill(self._live_coord_pill, f"({nx:.3f}, {ny:.3f}) · {rx}×{ry}", "run")

    def _refresh_detail_stats(self, key: str) -> None:
        meta = get_task_ui_meta(key)
        store = run_history.default_store()
        rec = store.get(key)
        if self._stat_state is not None:
            done_flag = (
                store.done_this_week(key)
                if meta["frequency"] == "weekly"
                else store.done_today(key)
            )
            if done_flag and rec:
                ts = float(rec.get("finished") or 0)
                clock = datetime.fromtimestamp(ts).strftime("%H:%M") if ts else ""
                self._stat_state.set_text(f"✓ {clock} 完成".strip())
                self._stat_state.set_role("ok")
            elif rec and rec.get("ok") is False and float(rec.get("finished") or 0) >= run_history.day_start_ts():
                self._stat_state.set_text("今天没做完")
                self._stat_state.set_role("bad")
            else:
                self._stat_state.set_text("尚未完成")
                self._stat_state.set_role("h3")

        dur = rec.get("duration") if rec else None
        dur_text = fmt_duration(float(dur)) if isinstance(dur, (int, float)) and dur > 0 else "-"
        if self._stat_time is not None:
            self._stat_time.set_text(dur_text)
        if self._stat_eta is not None:
            self._stat_eta.set_text(dur_text)
        if self._stat_week is not None:
            self._stat_week.set_days(_recent_seven_days(rec))
        if self._detail_toggle is not None:
            self._detail_toggle.set_checked_quietly(bool(self._toggles().get(key, False)))

    # ---------------------------------------------------------------- 交互处理

    def _show_feedback(self, tone: str, text: str) -> None:
        if self._feedback_alert_wrap is None or self._feedback_alert_col is None:
            return
        clear_layout(self._feedback_alert_col)
        self._feedback_alert_col.addWidget(Alert(tone, self._feedback_alert_wrap, text=text))
        self._feedback_alert_wrap.show()

    def _on_include_toggled(self, key: str, checked: bool) -> None:
        toggles = self._toggles()
        toggles[key] = bool(checked)
        self.controller.save_state()
        data.sync_toggles_to_daily_task(toggles)
        self.task_toggled.emit(key, bool(checked))
        self.refresh()

    def _on_form_changed(self, key: str, task_cls: type[Any]) -> None:
        if self.config_form is None:
            return
        live_task = self._live_task_for(key, task_cls)
        save_task_config(
            task_cls,
            self.config_form.values,
            live_task=live_task,
            config_dir=self._config_dir,
        )
        if self._param_status_lbl is not None:
            self._param_status_lbl.set_text(f"已实时保存至 configs/{task_cls.__name__}.json")

    def _on_reset_defaults(self, key: str) -> None:
        task_cls = get_task_class_for_key(key)
        if task_cls is None or self.config_form is None:
            return
        live_task = self._live_task_for(key, task_cls)
        defaults = reset_task_config_defaults(
            task_cls, live_task=live_task, config_dir=self._config_dir
        )
        self.config_form.reset_values(defaults)
        if self._param_status_lbl is not None:
            self._param_status_lbl.set_text(f"已恢复默认参数并写入 configs/{task_cls.__name__}.json")
        self._on_log_cb(f"[任务参数] 已将「{key}」恢复为默认参数")
        self._show_feedback("ok", f"已将「{key}」全部参数恢复为默认值并保存。")

    def _on_run_single_task(self, key: str) -> None:
        task_cls = get_task_class_for_key(key)
        task = self._live_task_for(key, task_cls)
        if task is None or data.executor() is None:
            self._show_feedback(
                "warn",
                f"当前未连接 ok-script 运行引擎，无法直接单跑「{key}」（请通过 main.py 启动）。",
            )
            if self._run_one_btn is not None:
                self._run_one_btn.reset()
            return
        if self._run_one_btn is not None:
            self._run_one_btn.start()
        ok, msg = actions.start(task)
        self._on_log_cb(f"[单项任务] {msg}")
        if self._run_one_btn is not None:
            self._run_one_btn.finish(ok)
        self._show_feedback("ok" if ok else "warn", msg)
        self.refresh()

    def _start_batch(self) -> None:
        if self._on_run_batch_cb is not None:
            self._on_run_batch_cb()
            return
        ok, msg = actions.start(
            data.daily_task(),
            run_mode="all",
            toggles=dict(self._toggles()),
        )
        self._on_log_cb(f"[一键日常] {msg}")
        self._show_feedback("ok" if ok else "warn", msg)

    def _open_task_json(self, key: str) -> None:
        task_cls = get_task_class_for_key(key)
        if task_cls is None:
            return
        cfg_path = get_task_config_path(task_cls, config_dir=self._config_dir)
        if not cfg_path.exists() and self.config_form is not None:
            save_task_config(task_cls, self.config_form.values, config_dir=self._config_dir)
        try:
            if sys.platform == "win32":
                os.startfile(str(cfg_path))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(cfg_path)])
        except Exception as exc:
            self._show_feedback("warn", f"无法打开配置文件 {cfg_path.name}：{exc}")
