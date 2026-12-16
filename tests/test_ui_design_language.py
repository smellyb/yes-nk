"""YES-NK 统一设计语言门禁与原语组件离屏渲染单元测试。"""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QFont, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication

from tests import ui_fit_audit
from yes_nk.gui import quest_theme, theme
from yes_nk.gui.shell import (
    cover,
    floating,
    icons,
    motion,
    nav_history,
    page,
    problem_image,
    progress_button,
    safe,
    widgets,
)
from yes_nk.tasks import problem_report
from yes_nk.utils import image_io

SHELL_DIR = Path(__file__).resolve().parents[1] / "yes_nk" / "gui" / "shell"
HEX_LITERAL = re.compile(r"#[0-9A-Fa-f]{6}\b")


class DesignLanguageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        quest_theme.apply_app_font("zh_CN")

    def tearDown(self) -> None:
        theme.set_theme("light")

    def test_shell_modules_have_no_hardcoded_hex_colors(self) -> None:
        py_files = sorted(SHELL_DIR.glob("*.py"))
        self.assertGreaterEqual(len(py_files), 10)
        for path in py_files:
            with self.subTest(file=path.name):
                found = HEX_LITERAL.findall(path.read_text(encoding="utf-8"))
                self.assertEqual(
                    found,
                    [],
                    f"{path.name} 不允许出现硬编码色值，请使用 theme.color()/theme.tokens(): {found}",
                )

    def test_light_and_dark_palettes_symmetric_and_compat_aliases(self) -> None:
        self.assertIs(theme.LIGHT_TOKENS, theme.LIGHT)
        self.assertIs(theme.DARK_TOKENS, theme.DARK)
        self.assertEqual(set(theme.LIGHT.keys()), set(theme.DARK.keys()))
        self.assertEqual(theme.get_tokens("light"), theme.LIGHT)
        self.assertEqual(theme.get_tokens("dark"), theme.DARK)

        theme.set_theme("dark")
        self.assertTrue(theme.is_dark())
        self.assertEqual(theme.current_mode(), "dark")
        self.assertEqual(theme.tokens()["bg"], theme.DARK["bg"])

        theme.set_theme("light")
        self.assertFalse(theme.is_dark())
        self.assertEqual(theme.current_mode(), "light")
        self.assertEqual(theme.tokens()["bg"], theme.LIGHT["bg"])

    def test_control_heights_even_ascending_and_in_stylesheets(self) -> None:
        heights = [theme.size(f"control_{name}") for name in ("sm", "md", "lg")]
        self.assertEqual(heights, [28, 32, 38])
        self.assertEqual(sorted(heights), heights)
        self.assertTrue(all(h % 2 == 0 for h in heights))
        self.assertEqual(theme.SHAPES["side_width"], 216)
        self.assertEqual(theme.SHADOW_MARGINS, (6, 3, 6, 10))
        self.assertEqual(theme.BOLD_MIN_PX, 20)

        for sheet in (theme.style_sheet("light"), theme.build_shell_qss("light")):
            for height in heights:
                self.assertIn(f"min-height: {height}px", sheet)

    def test_cjk_bold_min_px_rule_and_font_stack(self) -> None:
        families = quest_theme.font_families("zh_CN")
        self.assertEqual(families[0], "Segoe UI")
        self.assertEqual(families[1], "Microsoft YaHei UI")
        self.assertEqual(families[2], "Microsoft JhengHei UI")

        small_font = QFont()
        small_font.setPixelSize(15)
        theme.strong(small_font)
        self.assertFalse(small_font.bold())

        digit_font = QFont()
        digit_font.setPixelSize(14)
        theme.strong(digit_font, digits=True)
        self.assertTrue(digit_font.bold())

        big_font = QFont()
        big_font.setPixelSize(20)
        theme.strong(big_font)
        self.assertTrue(big_font.bold())

        h2 = widgets.Text("标题文本", "h2")
        self.assertFalse(h2.font().bold())
        h1 = widgets.Text("大标题", "h1")
        self.assertTrue(h1.font().bold())
        kpi = widgets.Text("123", "h2", digits=True)
        self.assertTrue(kpi.font().bold())

    def test_all_106_lucide_svgs_load_and_render_cleanly(self) -> None:
        names = icons.available_icons()
        self.assertEqual(len(names), 106)
        for name in names:
            with self.subTest(icon=name):
                svg_path = icons.ICON_DIR / f"{name}.svg"
                renderer = QSvgRenderer(str(svg_path))
                self.assertTrue(renderer.isValid(), f"SVG 无效: {name}")
                pm = icons.pixmap(name, theme.color("primary"), size=18)
                self.assertFalse(pm.isNull(), f"Pixmap 渲染为空: {name}")

    def test_widgets_and_page_render_offscreen_in_light_and_dark(self) -> None:
        seen_themes: list[str] = []
        p = page.Page("test_design", "设计语言验收页", "副标题验证省略截断与主题切换表现")
        theme.on_theme_changed(p, lambda: seen_themes.append(theme.current_mode()))
        p.resize(960, 720)

        p.set_eyebrow("WAVE 2")
        badge = page.pill("进行中", "run")
        page.set_pill(badge, "已完成", "ok")
        p.add_action(badge)

        card = widgets.Card()
        card_lay = widgets.vbox(card, (16, 14, 16, 14), 10)
        row_btn = widgets.hbox(None, (0, 0, 0, 0), 8)
        btn_pri = widgets.Button("主要动作", "primary", "play", "md")
        btn_sec = widgets.Button("次要", "secondary", "settings", "sm")
        btn_lg = progress_button.ProgressButton(
            "提交上报", "primary", "send", "lg", auto_start=False
        )
        row_btn.addWidget(btn_pri)
        row_btn.addWidget(btn_sec)
        row_btn.addWidget(btn_lg)
        row_btn.addStretch(1)
        card_lay.addLayout(row_btn)

        controls_row = widgets.hbox(None, (0, 0, 0, 0), 10)
        tog = widgets.Toggle(True)
        seg = widgets.Segmented(["light", "dark"], "light", labels={"light": "淡紫", "dark": "深色"})
        sel = widgets.Select()
        sel.addItems(["选项一", "选项二"])
        slider = widgets.Slider(decimals=1)
        slider.setRange(0.0, 1.0)
        slider.setValue(0.8)
        stepper = widgets.Stepper()
        stepper.setRange(1, 10)
        stepper.setValue(3)
        chk = widgets.CheckBox("勾选状态", True)
        controls_row.addWidget(tog)
        controls_row.addWidget(seg)
        controls_row.addWidget(sel)
        controls_row.addWidget(slider, 1)
        controls_row.addWidget(stepper)
        controls_row.addWidget(chk)
        card_lay.addLayout(controls_row)

        status_row = widgets.hbox(None, (0, 0, 0, 0), 10)
        tile = widgets.IconTile("sparkles", 34, kind="claim")
        tile.follow_hover(card)
        state_icon = widgets.StateIcon("run")
        spinner = widgets.Spinner()
        ring = widgets.ProgressRing(96, 8, subtitle="今日完成")
        ring.set_progress(6, 10)
        bar = widgets.Bar()
        bar.set_value(0.6)
        seg_bar = widgets.SegBar()
        seg_bar.set_states(["done", "done", "run", "wait", "fail"])
        dots = widgets.WeekDots()
        dots.set_days([True, True, False, True, None, True, True])
        status_row.addWidget(tile)
        status_row.addWidget(state_icon)
        status_row.addWidget(spinner)
        status_row.addWidget(ring)
        status_row.addWidget(bar, 1)
        status_row.addWidget(seg_bar, 1)
        status_row.addWidget(dots)
        card_lay.addLayout(status_row)

        widgets.attach_hint(btn_pri, "这是一段用于测试悬停提示折行显示的说明文字" * 2)
        card_lay.addWidget(widgets.Separator())
        card_lay.addWidget(widgets.Alert("info", text="这是一条设计语言信息提示横幅"))
        p.body.addWidget(card)

        flow_box, flow = widgets.flow_container(
            [widgets.Button(f"标签 {i}", "chip", size="sm") for i in range(6)]
        )
        p.body.addWidget(flow_box)
        self.assertEqual(flow.count(), 6)

        grid_box, grid = widgets.grid_container(160, spacing=10)
        for i in range(4):
            grid.addWidget(widgets.EmptyState("archive", f"空态 {i}", "暂无记录"))
        p.body.addWidget(grid_box)

        p.show()
        self.app.processEvents()

        # ProgressButton 状态机验证
        btn_lg.start()
        self.assertTrue(btn_lg.working())
        btn_lg.finish(True)
        btn_lg.reset()
        self.assertFalse(btn_lg.working())

        # 验证 Dark 与 Light 下无几何挤压/截断，且均可完整 grab
        for mode in ("dark", "light"):
            theme.set_theme(mode)
            self.app.processEvents()
            issues = ui_fit_audit.audit_widget(p)
            self.assertEqual(issues, [], f"{mode} 模式下发现几何问题: {issues}")
            shot = p.grab()
            self.assertFalse(shot.isNull())

        self.assertEqual(seen_themes, ["dark", "light"])

        # History 与 safe.guarded 验证
        hist = nav_history.History()
        hist.arrived("home")
        hist.arrived("tasks")
        self.assertEqual(hist.go_back(), "home")
        self.assertEqual(hist.go_forward(), "tasks")

        calls: list[str] = []

        def _raise_gone() -> None:
            raise RuntimeError("deleted C++ object")

        safe.guarded("test", _raise_gone, on_gone=lambda: calls.append("gone"))()
        self.assertEqual(calls, ["gone"])

        # draw_fitted 验证
        pm = icons.pixmap("sparkles", theme.color("primary"), 24)
        canvas = QImage(64, 64, QImage.Format.Format_ARGB32)
        painter = QPainter(canvas)
        widgets.draw_fitted(painter, QRectF(0, 0, 64, 64), pm, 1.0)
        painter.end()

        # Floating 验证
        dlg = floating.Floating(p)
        dlg.column.addWidget(widgets.Text("模态面板标题", "h2"))
        dlg.show()
        self.app.processEvents()
        self.assertTrue(dlg.isVisible())
        dlg.close()

        # PageCover / cover 验证
        pc = motion.PageCover(p)
        pc.play(p)
        self.app.processEvents()
        pc._done()

        p.hide()
        p.close()

    def test_problem_image_renders_820_2x_png_and_copies(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            frame_file = tmp_path / "stuck.jpg"
            image_io.write(frame_file, np.full((360, 640, 3), 90, dtype=np.uint8))

            before_paths = []
            now = time.time()
            for idx in range(problem_report.BEFORE_FRAMES):
                bf = tmp_path / f"b{idx + 1}.jpg"
                image_io.write(bf, np.full((180, 320, 3), 40 + idx * 20, dtype=np.uint8))
                before_paths.append({"at": now - (5 - idx) * 2, "path": str(bf)})

            record = {
                "label": "全量日常一条龙",
                "started": now - 45,
                "finished": now,
                "ended": problem_report.FAILED,
                "counts": {"done": 4, "skip": 2, "fail": 1},
                "frame_path": str(frame_file),
                "before_paths": before_paths,
                "problem": {
                    "at": now,
                    "how": "fail",
                    "task": "竞技场（新人 + 特殊 + 冠军）",
                    "stage": "查找对手列表",
                    "note": "未找到对手战力数值",
                    "env": {
                        "version": "0.1.0",
                        "game_size": [1920, 1080],
                        "window_mode": "窗口化",
                        "capture_method": "WGC",
                        "scaling": 100,
                        "clone": False,
                    },
                    "steps": [
                        {"at": now - 12, "task": "竞技场", "text": "进入方舟"},
                        {"at": now - 6, "task": "竞技场", "text": "点击新人竞技场"},
                        {"at": now - 1, "task": "竞技场", "text": "查找对手列表"},
                    ],
                    "reads": [
                        {"key": "对手列表", "text": "未匹配战力区域"},
                    ],
                    "logs": [
                        {"at": now - 3, "level": 20, "text": "等待竞技场加载", "count": 2},
                        {"at": now - 1, "level": 40, "text": "识别对手战力失败", "count": 1},
                    ],
                },
            }

            img = problem_image.render_problem_image(record)
            self.assertFalse(img.isNull())
            self.assertEqual(img.width(), problem_image.WIDTH * problem_image.SCALE)
            self.assertEqual(img.width(), 1640)
            self.assertGreater(img.height(), 800)

            out_png = problem_image.save_problem_image(record, tmp_path / "diag.png")
            self.assertTrue(out_png.is_file())
            loaded = QImage(str(out_png))
            self.assertEqual(loaded.width(), 1640)

            self.assertTrue(problem_image.copy_problem_image(record))


if __name__ == "__main__":
    unittest.main()
