"""Part B Shell UI 单元测试：22 任务元数据、ConfigForm、TaskPage、ReportPage、DebugPage 与 LiveScreenshot。"""

from __future__ import annotations

import os
from pathlib import Path
import re
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton, QVBoxLayout, QWidget

from tests import ui_fit_audit
from yes_nk.gui import controller, debug_page, live_screenshot, quest_theme, task_config_store as store, theme
from yes_nk.gui.shell import data as shell_data, icons
from yes_nk.gui.shell.config_form import ConfigForm
from yes_nk.gui.shell.report_page import ReportPage, RunDot, TaskRuns
from yes_nk.gui.shell.task_page import TaskPage
from yes_nk.gui.shell.widgets import Alert, EmptyState, Segmented, Select, Slider, Stepper, Toggle, WeekDots
from yes_nk.tasks import problem_report, run_history, run_log, run_report
from yes_nk.tasks.ArenaTask import ArenaTask
from yes_nk.tasks.DailyTask import ALL_PIPELINE_SPECS
from yes_nk.tasks.EquipmentUpgradeTask import EquipmentUpgradeTask
from yes_nk.tasks.LiberationTask import LiberationTask
from yes_nk.tasks.OutpostDefenseTask import OutpostDefenseTask
from yes_nk.utils import image_io

HEX_LITERAL = re.compile(r"#[0-9A-Fa-f]{6}\b")
GUI_ROOT = Path(__file__).resolve().parents[1] / "yes_nk" / "gui"


class ShellPagesPart2Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        quest_theme.apply_app_font("zh_CN")

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        run_history.set_default_path(self.tmp / "task_run_history.json")
        run_report.set_storage_dir(self.tmp)
        problem_report.set_root(self.tmp / "problem_report")
        shell_data.set_og_override(None)
        theme.set_theme("light")

    def tearDown(self) -> None:
        theme.set_theme("light")
        shell_data.set_og_override(None)
        problem_report.set_root(None)
        run_report.set_storage_dir(None)
        run_history.set_default_path(None)
        self._tmp.cleanup()

    def test_zero_hardcoded_hex_colors_in_owned_ui_files(self) -> None:
        targets = [
            GUI_ROOT / "live_screenshot.py",
            GUI_ROOT / "debug_page.py",
            GUI_ROOT / "shell" / "config_form.py",
            GUI_ROOT / "shell" / "task_page.py",
            GUI_ROOT / "shell" / "report_page.py",
        ]
        for path in targets:
            with self.subTest(file=path.name):
                found = HEX_LITERAL.findall(path.read_text(encoding="utf-8"))
                self.assertEqual(found, [], f"{path.name} 不允许包含硬编码颜色: {found}")

    def test_controller_22_task_metadata_and_pinyin_search(self) -> None:
        all_keys = [key for key, _cat, _def, _cls in ALL_PIPELINE_SPECS]
        self.assertEqual(len(all_keys), 22)
        self.assertEqual(set(controller.TASK_UI_META.keys()), set(all_keys))

        available_icons = set(icons.available_icons())
        valid_kinds = {"claim", "fight", "grow", "trade", "week"}
        valid_freqs = {"daily", "weekly", "event"}

        for key in all_keys:
            meta = controller.get_task_ui_meta(key)
            self.assertTrue(meta["short_name"], key)
            self.assertIn(meta["icon"], available_icons, f"{key} icon={meta['icon']}")
            self.assertIn(meta["kind"], valid_kinds, key)
            self.assertIn(meta["frequency"], valid_freqs, key)
            self.assertTrue(meta["pinyin"], key)

        # 高危/安全敏感任务应有明确安全提示
        for key in (
            "前哨基地收菜与一举歼灭",
            "道具商店每日采购",
            "付费商店免费礼包领取",
            "社交点招募（日常 1 抽）",
            "妮姬咨询与好感送礼",
        ):
            self.assertTrue(controller.get_task_ui_meta(key)["safety_note"], key)

        # 拼音首字母 / 中文 / 分类 / 周期检索
        self.assertEqual(controller.filter_tasks("jjc"), ["竞技场（新人 + 特殊 + 冠军）"])
        self.assertEqual(controller.filter_tasks("qsfy"), ["前哨基地收菜与一举歼灭"])
        self.assertEqual(controller.filter_tasks("ljz"), ["拦截战挑战与快速扫荡"])
        self.assertEqual(controller.filter_tasks("商店", category="商店相关"), [
            "付费商店免费礼包领取",
            "道具商店每日采购",
        ])
        self.assertEqual(len(controller.filter_tasks("", frequency="event")), 4)

    def test_task_config_store_depends_on_and_descriptions(self) -> None:
        outpost_specs = {s.key: s for s in store.get_task_param_specs(OutpostDefenseTask)}
        self.assertEqual(
            outpost_specs["钻石一举歼灭次数"].depends_on,
            ("使用钻石一举歼灭", True),
        )
        self.assertTrue(outpost_specs["使用钻石一举歼灭"].safety_warn)

        eq_desc = store.get_task_description(EquipmentUpgradeTask)
        lib_desc = store.get_task_description(LiberationTask)
        self.assertIn("低阶", eq_desc)
        self.assertIn("珠宝", eq_desc)
        self.assertIn("珠宝", lib_desc)

    def test_config_form_widget_mapping_depends_on_and_audit(self) -> None:
        # 1. OutpostDefenseTask: Toggle / Stepper / depends_on / safety_warn Alert
        outpost_specs = store.get_task_param_specs(OutpostDefenseTask)
        form = ConfigForm(outpost_specs, store.load_task_config(OutpostDefenseTask, config_dir=self.tmp))
        form.resize(620, 480)
        form.show()
        self.app.processEvents()

        self.assertIsInstance(form.param_widgets["使用钻石一举歼灭"], Toggle)
        self.assertIsInstance(form.param_widgets["钻石一举歼灭次数"], Stepper)
        self.assertFalse(form.is_row_enabled("钻石一举歼灭次数"))

        # 打开钻石一举歼灭 -> 联动启用次数框并显示警告 Alert
        form.param_widgets["使用钻石一举歼灭"].setValue(True)
        self.app.processEvents()
        self.assertTrue(form.is_row_enabled("钻石一举歼灭次数"))
        self.assertTrue(any(a.isVisibleTo(form) for a in form.findChildren(Alert)))

        # 高级参数区折叠展开
        self.assertTrue(form.advanced_card.isHidden())
        form.btn_toggle_advanced.click()
        self.assertFalse(form.advanced_card.isHidden())

        for mode in ("light", "dark"):
            theme.set_theme(mode)
            self.app.processEvents()
            self.assertEqual(ui_fit_audit.audit_widget(form), [])
        form.close()

        # 2. ArenaTask: Segmented (<=4 short choices) + Slider (float)
        arena_specs = store.get_task_param_specs(ArenaTask)
        arena_form = ConfigForm(arena_specs, store.load_task_config(ArenaTask, config_dir=self.tmp))
        self.assertIsInstance(arena_form.param_widgets["新人竞技场对手策略"], Segmented)
        self.assertIsInstance(arena_form.param_widgets["新人竞技场战力压制系数"], Slider)
        self.assertFalse(arena_form.is_row_enabled("新人竞技场战力压制系数"))
        arena_form.param_widgets["新人竞技场对手策略"].setValue("战力压制优先")
        self.assertTrue(arena_form.is_row_enabled("新人竞技场战力压制系数"))

        # 3. InterceptionTask: Select (>4 choices)
        from yes_nk.tasks.InterceptionTask import InterceptionTask

        inter_form = ConfigForm(
            store.get_task_param_specs(InterceptionTask),
            store.load_task_config(InterceptionTask, config_dir=self.tmp),
        )
        self.assertIsInstance(inter_form.param_widgets["特殊拦截战Boss"], Select)
        self.assertIsInstance(inter_form.param_widgets["目标拦截模式"], Segmented)

    def test_task_page_filter_search_presets_weekdots_and_drawer(self) -> None:
        run_history.default_store().record("竞技场（新人 + 特殊 + 冠军）", ok=True, duration=42.5)
        cfg_file = self.tmp / "yes_nk_config.json"
        ctrl = controller.DesktopClientController(config_path=cfg_file)

        host = QWidget()
        host_lay = QVBoxLayout(host)
        host_lay.setContentsMargins(0, 0, 0, 0)
        page = TaskPage(ctrl, config_dir=self.tmp / "configs")
        host_lay.addWidget(page)
        host.resize(1040, 760)
        host.show()
        self.app.processEvents()

        # 搜索拼音 jjc
        page.search_input.setText("jjc")
        self.app.processEvents()
        self.assertEqual(list(page._rows.keys()), ["竞技场（新人 + 特殊 + 冠军）"])

        # 清空搜索并切到 ArenaTask 验证 WeekDots 与高级参数别名
        page.search_input.setText("")
        page.select_task("竞技场（新人 + 特殊 + 冠军）")
        self.app.processEvents()
        self.assertIn("新人竞技场对手策略", page.task_param_widgets)
        self.assertTrue(page.detail_advanced_card.isHidden())
        page.btn_toggle_advanced_params.click()
        self.assertFalse(page.detail_advanced_card.isHidden())
        self.assertGreaterEqual(len(page.findChildren(WeekDots)), 1)

        # 快捷预设
        page.btn_preset_basic.click()
        self.assertEqual(
            sum(1 for v in (ctrl.state.daily_toggles or {}).values() if v),
            len(controller.BASIC_DAILY_KEYS),
        )
        page.btn_preset_all.click()
        self.assertEqual(sum(1 for v in (ctrl.state.daily_toggles or {}).values() if v), 22)
        page.btn_preset_clear.click()
        self.assertEqual(sum(1 for v in (ctrl.state.daily_toggles or {}).values() if v), 0)
        page.btn_preset_basic.click()

        # 懒加载实时画面抽屉
        self.assertIsNone(page._live_widget)
        page._live_drawer_btn.click()
        self.app.processEvents()
        self.assertIsNotNone(page._live_widget)
        self.assertFalse(page._live_drawer_wrap.isHidden())

        # 重置默认（无阻塞弹窗）
        reset_btn = next(b for b in page.detail_card.findChildren(QPushButton) if b.text() == "重置默认")
        reset_btn.click()
        self.app.processEvents()
        self.assertFalse(page._feedback_alert_wrap.isHidden())

        for mode in ("light", "dark"):
            theme.set_theme(mode)
            self.app.processEvents()
            self.assertEqual(ui_fit_audit.audit_widget(host), [])

        host.hide()
        host.close()

    def test_report_page_empty_grouped_timeline_diff_guard_and_audit(self) -> None:
        log_dir = self.tmp / "run_log_dir"
        log_dir.mkdir(parents=True, exist_ok=True)
        jumped: list[str] = []

        host = QWidget()
        host_lay = QVBoxLayout(host)
        host_lay.setContentsMargins(0, 0, 0, 0)
        page = ReportPage(
            on_go_home=lambda: jumped.append("home"),
            on_open_problem=lambda t: jumped.append(f"problem:{t}"),
            run_log_folder=log_dir,
        )
        host_lay.addWidget(page)
        host.resize(1040, 760)
        host.show()
        self.app.processEvents()

        # 1. 空状态展示 + 去首页运行日常按钮
        self.assertFalse(page.empty_card.isHidden())
        self.assertTrue(page.list_card.isHidden())
        empty_btn = next(b for b in page.empty_card.findChildren(QPushButton) if "首页" in b.text())
        empty_btn.click()
        self.assertEqual(jumped, ["home"])

        # 2. 写入当日多条执行记录（含失败与截图）
        shot_file = self.tmp / "shot.png"
        image_io.write(shot_file, np.full((180, 320, 3), 120, dtype=np.uint8))
        now = time.time()
        run_log.add("邮箱一键领取", run_log.DONE, started=now - 20, finished=now - 10, via="全量日常一条龙", folder=log_dir)
        run_log.add(
            "竞技场（新人 + 特殊 + 冠军）",
            run_log.FAIL,
            started=now - 10,
            finished=now - 5,
            note="未找到对手列表",
            via="单独执行",
            images={"fail": [str(shot_file)]},
            folder=log_dir,
        )
        run_log.add(
            "竞技场（新人 + 特殊 + 冠军）",
            run_log.DONE,
            started=now - 4,
            finished=now,
            via="单独执行",
            folder=log_dir,
        )

        page.refresh()
        self.app.processEvents()
        self.assertTrue(page.empty_card.isHidden())
        self.assertFalse(page.list_card.isHidden())
        self.assertEqual(page.stat_tasks.text(), "2")
        self.assertEqual(page.stat_done.text(), "2")
        self.assertEqual(page.stat_fail.text(), "0")
        self.assertEqual(page.stat_runs.text(), "3")
        self.assertEqual(len(page.findChildren(TaskRuns)), 2)
        self.assertEqual(len(page.findChildren(RunDot)), 3)

        # 3. 差异守卫：数据未变时再次 refresh() 不重建列表
        before_rebuilds = page._rebuild_count
        page.refresh()
        page.refresh()
        self.assertEqual(page._rebuild_count, before_rebuilds)

        # 4. 点击失败原因跳往问题排查
        err_btn = next(b for b in page.list_card.findChildren(QPushButton) if "未找到对手列表" in b.text())
        err_btn.click()
        self.assertIn("problem:竞技场（新人 + 特殊 + 冠军）", jumped)

        for mode in ("light", "dark"):
            theme.set_theme(mode)
            self.app.processEvents()
            self.assertEqual(ui_fit_audit.audit_widget(host), [])

        host.hide()
        host.close()

    def test_upgraded_debug_page_health_card_and_live_screenshot_black_screen(self) -> None:
        # 1. DebugPage 独立挂载 + 真机环境一键体检 + 无阻塞探针提示
        host = QWidget()
        host_lay = QVBoxLayout(host)
        host_lay.setContentsMargins(0, 0, 0, 0)
        page, refresh_cb = debug_page.build_debug_workbench_page()
        host_lay.addWidget(page)
        host.resize(1040, 780)
        host.show()
        refresh_cb()
        self.app.processEvents()

        health_btn = next(b for b in page.findChildren(QPushButton) if b.text() == "立即体检")
        health_btn.click()
        self.app.processEvents()

        # 点击 OCR 探针在无引擎时应显示非阻塞 Alert，而不是弹出 QMessageBox
        ocr_btn = next(b for b in page.findChildren(QPushButton) if b.text() == "截图 OCR 探针")
        ocr_btn.click()
        self.app.processEvents()
        self.assertTrue(any(a.isVisibleTo(page) for a in page.findChildren(Alert)))

        # 仅有一个“录帧摘要”按钮
        rec_summary_btns = [b for b in page.findChildren(QPushButton) if "录帧摘要" in b.text()]
        self.assertEqual(len(rec_summary_btns), 1)

        self.assertEqual(ui_fit_audit.audit_widget(host), [])

        host.hide()
        host.close()

        # 2. LiveScreenshotWidget 保持 1600x900 与黑屏告警
        black_frame = np.zeros((900, 1600, 3), dtype=np.uint8)

        class _FakeMethod:
            def connected(self) -> bool:
                return True

            def get_name(self) -> str:
                return "WGC"

            def get_frame(self):
                return black_frame

        class _FakeDM:
            capture_method = _FakeMethod()

            def get_preferred_device(self):
                return object()

        class _FakeOg:
            executor = None
            device_manager = _FakeDM()

        live = live_screenshot.create_live_screenshot_widget()
        shell_data.set_og_override(_FakeOg())
        try:
            qimg, status = live._capture_image(None)
            self.assertIsNotNone(qimg)
            assert qimg is not None
            self.assertEqual((qimg.width(), qimg.height()), (1600, 900))
            self.assertIn("疑似黑屏", status or "")
            live._display_frame(qimg, status or "")
            self.assertFalse(live.black_screen_alert.isHidden())
        finally:
            shell_data.set_og_override(None)
            live.close()


if __name__ == "__main__":
    unittest.main()
