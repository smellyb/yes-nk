"""问题排查与实机调试工作台页面（YES-BD2 统一卡片视觉语言 + 真机环境一键体检）。"""

from __future__ import annotations

import ctypes
from datetime import datetime
import importlib
import os
from pathlib import Path
import subprocess
import sys
from typing import Any, Callable

from yes_nk.gui import theme
from yes_nk.gui.live_screenshot import create_live_screenshot_widget
from yes_nk.gui.shell import actions, data
from yes_nk.gui.shell.page import Page
from yes_nk.gui.shell.widgets import (
    Alert,
    Button,
    Card,
    IconTile,
    Inset,
    Separator,
    StateIcon,
    Text,
    clear_layout,
    flow_container,
    hbox,
    set_prop,
    vbox,
)
from yes_nk.tasks import problem_report
from yes_nk.tasks.BaseNikkeTask import probe_output_dir
from yes_nk.utils import frame_recorder
from yes_nk.utils.window_1080p import (
    evaluate_client_geometry,
    find_nikke_hwnd,
    get_window_client_size,
)


def _open_local_file_or_folder(path: Path) -> bool:
    try:
        if path.is_file():
            if sys.platform == "win32":
                os.startfile(str(path))  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(path)])
            return True
        path.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(str(path))  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True
    except Exception:
        return False


def _is_admin() -> bool | None:
    if sys.platform != "win32":
        return None
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return None


def inspect_environment_health(live_widget: Any = None) -> list[tuple[str, str, str]]:
    """执行真机环境 5 项快速体检，返回 ``(状态, 标题, 说明)`` 列表。"""
    results: list[tuple[str, str, str]] = []

    hwnd = 0
    client_size: tuple[int, int] | None = None
    if sys.platform == "win32":
        hwnd = find_nikke_hwnd("")
        if hwnd > 0:
            client_size = get_window_client_size(hwnd)
            results.append(("done", "游戏窗口", f"已检测到窗口句柄 hwnd={hwnd}"))
        else:
            results.append(("warn", "游戏窗口", "未检测到 nikke.exe 窗口（如已启动请检查标题）"))
    else:
        results.append(("wait", "游戏窗口", "非 Windows 环境跳过 Win32 句柄探测"))

    if client_size and client_size[0] > 0 and client_size[1] > 0:
        geo = evaluate_client_geometry(client_size[0], client_size[1])
        geo_state = "done" if geo.is_valid else "warn"
        results.append((geo_state, "16:9 比例", f"{client_size[0]}×{client_size[1]} · {geo.recommendation}"))
    else:
        results.append(("wait", "16:9 比例", "等待获取游戏窗口客户区尺寸（推荐 1920×1080 或 1600×900）"))

    dm = data.device_manager()
    if dm is None:
        results.append(("warn", "WGC 抓图", "独立预览模式未挂载 ok-script 抓图器"))
    else:
        method = getattr(dm, "capture_method", None)
        mname = method.get_name() if method is not None and callable(getattr(method, "get_name", None)) else str(method or "未就绪")
        conn = getattr(method, "connected", None) if method is not None else None
        is_conn = bool(conn()) if callable(conn) else (method is not None)
        results.append(("done" if is_conn else "warn", "WGC 抓图", f"{mname} · {'已连接' if is_conn else '句柄未连接'}"))

    admin = _is_admin()
    if admin is True:
        results.append(("done", "管理员权限", "已获取管理员权限，后台点击与键盘输入畅通"))
    elif admin is False:
        results.append(("warn", "管理员权限", "当前为普通权限；若游戏以管理员运行，后台消息可能被拒"))
    else:
        results.append(("wait", "管理员权限", "仅 Windows 平台检查 UAC 提权状态"))

    raw = getattr(live_widget, "_last_raw_frame", None) if live_widget is not None else None
    if raw is None:
        ex = data.executor()
        raw = getattr(ex, "_frame", None) if ex is not None else None
    if raw is not None:
        try:
            luma = float(raw[::8, ::8, :3].mean()) if raw.ndim >= 3 else float(raw[::8, ::8].mean())
            if luma < 2.0:
                results.append(("fail", "黑屏检测", f"平均亮度 {luma:.1f} < 2.0，疑似黑屏/最小化/独占全屏"))
            else:
                results.append(("done", "黑屏检测", f"画面亮度正常（均亮 {luma:.1f}）"))
        except Exception:
            results.append(("wait", "黑屏检测", "帧亮度采样异常"))
    else:
        results.append(("wait", "黑屏检测", "点击「单次抓取一帧」或启动引擎后自动检测"))

    return results


def build_debug_workbench_page(
    *,
    wrap_scroll_page: Callable[..., tuple[Any, Any, Any, Any]] | None = None,
    make_card: Callable[[], Any] | None = None,
    make_label: Callable[..., Any] | None = None,
    make_button: Callable[..., Any] | None = None,
    make_sep: Callable[[], Any] | None = None,
    append_log: Callable[[str], None] = lambda _m: None,
    msg_parent: Callable[[], Any] = lambda: None,
    on_record_toggled: Callable[[bool], None] | None = None,
) -> tuple[Any, Callable[[], None]]:
    """构建「问题排查 / 调试」页面及刷新回调（使用统一设计系统原语，零硬编码色值）。"""
    _unused = (make_card, make_label, make_button, make_sep, msg_parent)
    from PySide6.QtCore import QSize, Qt
    from PySide6.QtGui import QPixmap
    from PySide6.QtWidgets import (
        QApplication,
        QDoubleSpinBox,
        QLabel,
        QSizePolicy,
        QTextEdit,
        QWidget,
    )

    class _ResponsivePreviewLabel(QLabel):
        """按卡片实际像素宽度 × DPR 高清显示失败截图。"""

        def __init__(self, empty_text: str) -> None:
            super().__init__(empty_text)
            self._empty_text = empty_text
            self._source_pixmap: QPixmap | None = None
            self.setWordWrap(True)
            self.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.setMinimumSize(360, 202)
            policy = QSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
            )
            policy.setHeightForWidth(True)
            self.setSizePolicy(policy)
            self._apply_theme()
            theme.on_theme_changed(self, self._apply_theme)

        def _apply_theme(self) -> None:
            tokens = theme.tokens()
            radius = int(theme.size("corner_small"))
            fg = theme.rgba("on_primary", 0.65)
            self.setStyleSheet(
                f"QLabel {{ background-color: {tokens['shot']}; border-radius: {radius}px;"
                f" color: {fg}; font-size: {theme.size('text_md')}px; }}"
            )

        def hasHeightForWidth(self) -> bool:
            return True

        def heightForWidth(self, width: int) -> int:
            return max(270, round(width * 9 / 16))

        def set_source_pixmap(self, pixmap: QPixmap | None, message: str = "") -> None:
            if pixmap is None or pixmap.isNull():
                self._source_pixmap = None
                self.setPixmap(QPixmap())
                self.setText(message or self._empty_text)
                return
            self._source_pixmap = pixmap
            self._render_scaled()

        def resizeEvent(self, event: Any) -> None:
            super().resizeEvent(event)
            if self.width() > 0:
                th = self.heightForWidth(self.width())
                if self.minimumHeight() != th or self.maximumHeight() != th:
                    self.setMinimumHeight(th)
                    self.setMaximumHeight(th)
            self._render_scaled()

        def _render_scaled(self) -> None:
            if self._source_pixmap is None or self._source_pixmap.isNull():
                return
            dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
            target = QSize(
                max(1, round(self.width() * dpr)),
                max(1, round(self.height() * dpr)),
            )
            scaled = self._source_pixmap.scaled(
                target,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            scaled.setDevicePixelRatio(dpr)
            self.setText("")
            self.setPixmap(scaled)

    header_actions = [
        Button(
            "录帧目录",
            "secondary",
            "folder-open",
            "sm",
            on_click=lambda: _open_local_file_or_folder(frame_recorder.default_record_dir()),
        ),
        Button(
            "探针目录",
            "secondary",
            "folder-open",
            "sm",
            on_click=lambda: _open_local_file_or_folder(probe_output_dir()),
        ),
        Button(
            "现场目录",
            "secondary",
            "folder-open",
            "sm",
            on_click=lambda: _open_local_file_or_folder(problem_report.root()),
        ),
    ]

    if wrap_scroll_page is not None:
        scroll, body, _t, _s = wrap_scroll_page(
            "问题排查与实机调试",
            "真机环境体检、后台实时预览、截图 OCR 探针、点击/Seize ESC 对比、全流程录帧与失败现场包",
            header_actions,
        )
        shell_host_box = QWidget()
        shell_host_box.setObjectName("debugWorkbenchRoot")
        root_col = vbox(shell_host_box, (0, 0, 0, 0), 16)
        body.addWidget(shell_host_box)
        body.addStretch(1)
        shell_host_box.setStyleSheet(theme.style_sheet())
        theme.on_theme_changed(
            shell_host_box, lambda: shell_host_box.setStyleSheet(theme.style_sheet())
        )
    else:
        scroll = Page(
            "shellDebug",
            "问题排查与实机调试",
            "真机环境体检、后台实时预览、截图 OCR 探针、点击/Seize ESC 对比、全流程录帧与失败现场包",
        )
        for act_btn in header_actions:
            scroll.add_action(act_btn)
        root_col = scroll.body

    def _style_input_widget(widget: QWidget) -> None:
        tokens = theme.tokens()
        radius = int(theme.size("corner_small"))
        widget.setStyleSheet(
            f"background-color: {tokens['inset']}; color: {tokens['ink']};"
            f" border: 1px solid {tokens['line2']}; border-radius: {radius}px; padding: 6px 10px;"
        )

    # 非阻塞内联提示横幅（替代阻塞式 QMessageBox）
    notice_wrap = QWidget()
    notice_col = vbox(notice_wrap, (0, 0, 0, 0), 0)
    notice_wrap.hide()
    root_col.addWidget(notice_wrap)

    def _show_notice(tone: str, text: str) -> None:
        clear_layout(notice_col)
        notice_col.addWidget(Alert(tone, notice_wrap, text=text))
        notice_wrap.show()

    # 1. 真机环境一键体检卡片
    health_card = Card()
    h_col = vbox(health_card, (18, 16, 18, 16), 12)
    h_head = hbox(None, (0, 0, 0, 0), 12)
    h_head.addWidget(IconTile("stethoscope", 40, 20, kind="fight"), 0, Qt.AlignmentFlag.AlignTop)
    h_titles = vbox(None, (0, 0, 0, 0), 2)
    h_titles.addWidget(Text("真机环境一键体检", "h2"))
    h_titles.addWidget(
        Text("快速排查游戏窗口、16:9 比例、WGC 抓图句柄、管理员权限与黑屏风险", "muted", wrap=True)
    )
    h_head.addLayout(h_titles, 1)
    btn_health = Button("立即体检", "primary", "stethoscope", "sm")
    h_head.addWidget(btn_health, 0, Qt.AlignmentFlag.AlignTop)
    h_col.addLayout(h_head)

    health_inset = Inset()
    health_list = vbox(health_inset, (14, 12, 14, 12), 8)
    h_col.addWidget(health_inset)
    root_col.addWidget(health_card)

    # 2. 后台实时抓图预览卡片
    preview_card = Card()
    p_col = vbox(preview_card, (18, 16, 18, 16), 10)
    p_head = hbox(None, (0, 0, 0, 0), 12)
    p_head.addWidget(IconTile("monitor", 36, 18, kind="plain"), 0, Qt.AlignmentFlag.AlignTop)
    p_titles = vbox(None, (0, 0, 0, 0), 2)
    p_titles.addWidget(Text("后台抓图实时预览（WGC / BitBlt 原生画质）", "h2"))
    p_titles.addWidget(
        Text(
            "直接查看工具当前看到的后台画面，排查是否黑屏/偏位/弹窗遮挡；在预览图上点击可直接拾取坐标，也可点「查看原图 (1:1)」看原始像素。",
            "muted",
            wrap=True,
        )
    )
    p_head.addLayout(p_titles, 1)
    p_col.addLayout(p_head)
    live_widget = create_live_screenshot_widget()
    p_col.addWidget(live_widget)
    root_col.addWidget(preview_card)

    def _run_health_check(*, log_result: bool = False) -> None:
        items = inspect_environment_health(live_widget)
        clear_layout(health_list)
        for index, (state, title, detail) in enumerate(items):
            if index > 0:
                health_list.addWidget(Separator())
            row_w = QWidget()
            row = hbox(row_w, (0, 2, 0, 2), 10)
            row.addWidget(StateIcon(state, 16), 0, Qt.AlignmentFlag.AlignVCenter)
            lbl_name = Text(title, "sub")
            lbl_name.setFixedWidth(104)
            row.addWidget(lbl_name)
            row.addWidget(Text(detail, "muted" if state != "fail" else "bad", wrap=True), 1)
            health_list.addWidget(row_w)
        if log_result:
            summary = "；".join(f"{t}: {d}" for _s, t, d in items)
            append_log(f"[环境体检] {summary}")
            warn_items = [t for s, t, _d in items if s in ("warn", "fail")]
            if warn_items:
                _show_notice("warn", f"环境体检完成，请关注：{', '.join(warn_items)}。")
            else:
                _show_notice("ok", "环境体检通过：窗口、16:9 比例、抓图与权限状态良好。")

    btn_health.clicked.connect(lambda: _run_health_check(log_result=True))
    _run_health_check(log_result=False)

    # 3. 探针 / 输入对比 / 全流程录帧工具栏
    probe_card = Card()
    pr_col = vbox(probe_card, (18, 16, 18, 16), 12)
    pr_head = hbox(None, (0, 0, 0, 0), 12)
    pr_head.addWidget(IconTile("crosshair", 36, 18, kind="grow"), 0, Qt.AlignmentFlag.AlignVCenter)
    pr_head.addWidget(Text("探针与输入对比工具（在运行引擎下直接执行）", "h2"), 1)
    pr_col.addLayout(pr_head)

    coord_inset = Inset()
    coord_row = hbox(coord_inset, (14, 10, 14, 10), 10)
    coord_row.addWidget(Text("测试点击 X (%)", "sub"))
    spin_x = QDoubleSpinBox()
    spin_x.setRange(0.0, 100.0)
    spin_x.setDecimals(1)
    spin_x.setValue(66.0)
    spin_x.setFixedHeight(theme.size("control_md"))
    coord_row.addWidget(spin_x)

    coord_row.addWidget(Text("Y (%)", "sub"))
    spin_y = QDoubleSpinBox()
    spin_y.setRange(0.0, 100.0)
    spin_y.setDecimals(1)
    spin_y.setValue(68.0)
    spin_y.setFixedHeight(theme.size("control_md"))
    coord_row.addWidget(spin_y)
    coord_row.addWidget(Text("点击上方实时预览可自动回填坐标", "muted", elide=True), 1)
    pr_col.addWidget(coord_inset)

    def _on_pick_point(nx: float, ny: float) -> None:
        spin_x.setValue(round(nx * 100.0, 1))
        spin_y.setValue(round(ny * 100.0, 1))

    live_widget.point_picked.connect(_on_pick_point)

    probe_output_box = QTextEdit()
    probe_output_box.setReadOnly(True)
    probe_output_box.setMinimumHeight(160)
    probe_output_box.setPlaceholderText(
        "探针输出或最新 reads.jsonl 录帧摘要会显示在这里（同时保存到 screenshots/probes/ 与 screenshots/recorded_frames/）。"
    )
    _style_input_widget(probe_output_box)
    theme.on_theme_changed(probe_output_box, lambda: _style_input_widget(probe_output_box))

    def _run_debug_task(cls_path: tuple[str, str], config_updates: dict[str, Any] | None = None) -> None:
        ex = data.executor()
        if ex is None:
            _show_notice(
                "warn",
                "独立预览模式下没有连接 ok-script 引擎；请通过 main.py 或 main_debug.py 启动后再执行探针。",
            )
            return
        mod_name, cls_name = cls_path
        mod = importlib.import_module(mod_name)
        cls = getattr(mod, cls_name)
        existing = next(
            (t for t in data.onetime_tasks() if type(t) is cls),
            None,
        )
        og_obj = data.og()
        app_obj = getattr(og_obj, "app", None)
        task = existing if existing is not None else cls(ex, app_obj)
        if config_updates and isinstance(getattr(task, "config", None), dict):
            task.config.update(config_updates)
        ok, msg = actions.start(task)
        append_log(f"[调试探针] {msg}")
        _show_notice("ok" if ok else "warn", msg)

    def _load_latest_record_summary() -> None:
        summary = frame_recorder.latest_session_summary()
        if summary:
            probe_output_box.setPlainText(summary)
            return
        rec_root = frame_recorder.default_record_dir()
        probe_output_box.setPlainText(
            f"暂无带 reads.jsonl 的有效录帧会话（目录：{rec_root}）。"
        )

    def _load_latest_probe_text() -> None:
        pdir = probe_output_dir()
        candidates = sorted(pdir.glob("*_latest.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        rec_summary = frame_recorder.latest_session_summary()
        if not candidates:
            if rec_summary:
                probe_output_box.setPlainText(rec_summary)
                return
            probe_output_box.setPlainText(f"暂无探针或录帧报告（探针目录：{pdir}）。")
            return
        latest = candidates[0]
        parts = [f"# {latest.name}\n\n" + latest.read_text(encoding="utf-8", errors="replace")]
        if rec_summary:
            parts.append("\n\n---\n# 最新录帧轨迹摘要\n\n" + rec_summary)
        probe_output_box.setPlainText("".join(parts))

    btn_rec = Button("开启全流程录帧 (NK_RECORD_FRAMES)", "secondary", "play", "sm")
    rec_status = Text("当前未录制", "muted", wrap=True)

    def _is_recording_on() -> bool:
        return bool(frame_recorder.is_active() or frame_recorder.configured_enabled())

    def _refresh_record_ui() -> None:
        stats = frame_recorder.session_stats()
        persisted = frame_recorder.configured_enabled()
        if stats["active"] or persisted:
            btn_rec.set_label("关闭全流程录帧")
            btn_rec.set_icon_name("square")
            if stats["active"]:
                rec_status.set_text(
                    f"录制已开启（桌面分身与重启同步生效）：{stats['dir']} · "
                    f"已存 {stats['frames']} 张截图 / {stats['reads']} 条识别与动作"
                )
            else:
                rec_status.set_text(
                    f"录制开关已启用（将在任务启动 / 桌面分身内自动录帧，保存至 {frame_recorder.default_record_dir()}）"
                )
        else:
            btn_rec.set_label("开启全流程录帧 (NK_RECORD_FRAMES)")
            btn_rec.set_icon_name("play")
            rec_status.set_text("当前未录制")

    def _toggle_recording() -> None:
        turning_off = _is_recording_on()
        frame_recorder.set_configured_enabled(not turning_off)
        if on_record_toggled is not None:
            on_record_toggled(not turning_off)
        if turning_off:
            prev = frame_recorder.stop_recording()
            if prev is not None and prev.exists():
                append_log(f"[帧录制] 已关闭全流程录帧，有效数据保留在 {prev}")
            else:
                append_log("[帧录制] 已关闭全流程录帧开关")
        else:
            session = frame_recorder.start_recording(frame_recorder.default_record_dir())
            append_log(
                f"[帧录制] 已开启全流程录帧（已同步配置，本地与桌面分身均生效）：{session}"
            )
        _refresh_record_ui()

    btn_rec.clicked.connect(_toggle_recording)

    probe_buttons_box, _probe_flow = flow_container(
        [
            Button(
                "截图 OCR 探针",
                "primary",
                "eye",
                "sm",
                on_click=lambda: _run_debug_task(("yes_nk.tasks.NKProbeTask", "NKProbeTask")),
            ),
            Button(
                "鼠标单击前后对比",
                "secondary",
                "mouse",
                "sm",
                on_click=lambda: _run_debug_task(
                    ("yes_nk.tasks.NKInputTestTask", "NKMouseClickInputTestTask"),
                    {"点击 X 百分比": float(spin_x.value()), "点击 Y 百分比": float(spin_y.value())},
                ),
            ),
            Button(
                "滚轮前后对比",
                "secondary",
                "sliders-horizontal",
                "sm",
                on_click=lambda: _run_debug_task(
                    ("yes_nk.tasks.NKInputTestTask", "NKMouseWheelInputTestTask")
                ),
            ),
            Button(
                "Seize ESC 按键测试",
                "secondary",
                "zap",
                "sm",
                on_click=lambda: _run_debug_task(
                    ("yes_nk.tasks.NKInputTestTask", "NKKeyInputTestTask"),
                    {"按键名称": "ESC"},
                ),
            ),
            Button(
                "性能诊断",
                "secondary",
                "stethoscope",
                "sm",
                on_click=lambda: _run_debug_task(
                    ("yes_nk.tasks.NKDiagnosisTask", "NKDiagnosisTask")
                ),
            ),
        ],
        spacing=8,
    )
    pr_col.addWidget(probe_buttons_box)

    rec_buttons_box, _rec_flow = flow_container(
        [
            btn_rec,
            Button("读取最新录帧摘要", "secondary", "scroll-text", "sm", on_click=_load_latest_record_summary),
            Button("读取最新探针结果", "secondary", "file-text", "sm", on_click=_load_latest_probe_text),
        ],
        spacing=8,
    )
    pr_col.addWidget(rec_buttons_box)
    pr_col.addWidget(rec_status)
    pr_col.addWidget(probe_output_box)
    root_col.addWidget(probe_card)

    # 4. 最近问题摘要 / 失败现场包
    rep_card = Card()
    r_col = vbox(rep_card, (18, 16, 18, 16), 12)
    rep_header = hbox(None, (0, 0, 0, 0), 12)
    rep_header.addWidget(IconTile("bug", 36, 18, kind="plain"), 0, Qt.AlignmentFlag.AlignVCenter)
    rep_header.addWidget(Text("最近运行的问题摘要与失败现场包", "h2"), 1)
    btn_refresh_rep = Button("刷新记录", "secondary", "refresh-cw", "sm")
    rep_header.addWidget(btn_refresh_rep)
    r_col.addLayout(rep_header)

    rep_summary_box = QTextEdit()
    rep_summary_box.setReadOnly(True)
    rep_summary_box.setMinimumHeight(140)
    _style_input_widget(rep_summary_box)
    theme.on_theme_changed(rep_summary_box, lambda: _style_input_widget(rep_summary_box))
    rep_preview_lbl = _ResponsivePreviewLabel("未选中含失败截图的记录")

    rep_btn_row = hbox(None, (0, 0, 0, 0), 8)
    btn_copy_rep = Button("复制当前诊断文本", "secondary", "copy", "sm")
    btn_open_rep_img = Button("查看原图 (1:1)", "secondary", "maximize-2", "sm")
    btn_open_rep_dir = Button("打开本条现场目录", "secondary", "folder-open", "sm")
    rep_btn_row.addWidget(btn_copy_rep)
    rep_btn_row.addWidget(btn_open_rep_img)
    rep_btn_row.addWidget(btn_open_rep_dir)
    rep_btn_row.addStretch(1)

    list_wrap = Inset()
    list_layout = vbox(list_wrap, (12, 10, 12, 10), 4)

    r_col.addWidget(list_wrap)
    r_col.addWidget(Separator())
    r_col.addLayout(rep_btn_row)
    r_col.addWidget(rep_summary_box)
    r_col.addWidget(rep_preview_lbl)
    root_col.addWidget(rep_card)

    if wrap_scroll_page is None:
        root_col.addStretch(1)

    current_record: dict[str, Any] = {"item": None}

    def _select_record(rec: dict[str, Any]) -> None:
        current_record["item"] = rec
        rep_summary_box.setPlainText(problem_report.format_record_summary(rec))
        frame_path = rec.get("frame_path")
        if frame_path and Path(frame_path).is_file():
            pix = QPixmap(frame_path)
            if not pix.isNull():
                rep_preview_lbl.set_source_pixmap(pix)
                return
        rep_preview_lbl.set_source_pixmap(None, "本次运行无失败截图（或成功结束）")

    def _copy_current() -> None:
        text = rep_summary_box.toPlainText().strip()
        if not text:
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(text)
        append_log("[问题排查] 已复制诊断摘要到剪贴板。")
        _show_notice("ok", "已复制当前诊断文本到剪贴板。")

    def _open_current_image() -> None:
        rec = current_record.get("item")
        frame_path = rec.get("frame_path") if rec else None
        if frame_path and Path(frame_path).is_file():
            _open_local_file_or_folder(Path(frame_path))

    def _open_current_dir() -> None:
        rec = current_record.get("item")
        target = Path(rec["path"]).parent if rec and rec.get("path") else problem_report.root()
        _open_local_file_or_folder(target)

    btn_copy_rep.clicked.connect(_copy_current)
    btn_open_rep_img.clicked.connect(_open_current_image)
    btn_open_rep_dir.clicked.connect(_open_current_dir)

    def refresh_page() -> None:
        _refresh_record_ui()
        clear_layout(list_layout)
        recs = problem_report.records(12)
        if not recs:
            list_layout.addWidget(
                Text(
                    "暂无问题摘要包。每次通过引擎运行任务结束后（尤其是失败/卡死时），"
                    "会自动在此保存定格截图、前序图、识别读数与运行日志。",
                    "muted",
                    wrap=True,
                )
            )
            rep_summary_box.clear()
            rep_preview_lbl.set_source_pixmap(None, "暂无失败截图")
            return
        for rec in recs:
            fin = float(rec.get("finished") or 0)
            tstr = datetime.fromtimestamp(fin).strftime("%m-%d %H:%M:%S") if fin else "-"
            ended = problem_report.ENDED_TEXT.get(str(rec.get("ended") or ""), str(rec.get("ended") or ""))
            prob = rec.get("problem") or {}
            where = f" · 停在「{prob.get('task')}/{prob.get('stage') or '-'}」" if prob else ""
            full_label = f"{tstr} · {rec.get('label') or '任务'} · {ended}{where}"
            row_w = QWidget()
            row_w.setCursor(Qt.CursorShape.PointingHandCursor)
            row_h = hbox(row_w, (6, 4, 6, 4), 8)
            row_h.addWidget(StateIcon("fail" if prob else "done", 14), 0, Qt.AlignmentFlag.AlignVCenter)
            row_txt = Text(full_label, "sub", row_w, elide=True)
            row_txt.setToolTip(full_label)
            row_h.addWidget(row_txt, 1)
            btn_pick = Button("查看", "flat", "eye", "sm", row_w, on_click=lambda r=rec: _select_record(r))
            row_h.addWidget(btn_pick)
            row_w.mouseReleaseEvent = lambda _e, r=rec: _select_record(r)  # type: ignore[method-assign]
            list_layout.addWidget(row_w)
        _select_record(recs[0])

    btn_refresh_rep.clicked.connect(refresh_page)

    return scroll, refresh_page
