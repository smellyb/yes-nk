"""「任务设定」详细参数存储与 PySide6 可视化调节面板单元测试（零实机配置副作用）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

from yes_nk.gui import task_config_store as store
from yes_nk.gui.shell import data as shell_data
from yes_nk.tasks.DailyTask import ALL_PIPELINE_SPECS


class TaskConfigPanelTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        shell_data.set_og_override(None)
        self._tmp.cleanup()

    def test_all_22_tasks_specs_valid_and_read_without_disk_writes(self) -> None:
        cfg_dir = store.get_default_config_dir()
        before_mtimes = {p.name: p.stat().st_mtime_ns for p in cfg_dir.glob("*.json")} if cfg_dir.exists() else {}

        store._TASK_INFO_CACHE.clear()
        self.assertEqual(len(ALL_PIPELINE_SPECS), 22)
        for key, _cat, _default_on, task_cls in ALL_PIPELINE_SPECS:
            resolved = store.get_task_class_for_key(key)
            self.assertIs(resolved, task_cls)
            desc = store.get_task_description(task_cls)
            self.assertTrue(desc, msg=f"{task_cls.__name__} 缺少 description")

            specs = store.get_task_param_specs(task_cls)
            adv_keys = [s.key for s in specs if s.section == "advanced"]
            self.assertEqual(set(adv_keys), set(store.SHARED_BASE_KEYS))

            for spec in specs:
                if spec.kind == "choice" and not spec.editable_choice:
                    self.assertIn(spec.default, spec.choices, msg=f"{task_cls.__name__}.{spec.key}")
                elif spec.kind in ("int", "float"):
                    if spec.min_val is not None:
                        self.assertGreaterEqual(float(spec.default), float(spec.min_val), msg=f"{task_cls.__name__}.{spec.key}")
                    if spec.max_val is not None:
                        self.assertLessEqual(float(spec.default), float(spec.max_val), msg=f"{task_cls.__name__}.{spec.key}")

        after_mtimes = {p.name: p.stat().st_mtime_ns for p in cfg_dir.glob("*.json")} if cfg_dir.exists() else {}
        self.assertEqual(before_mtimes, after_mtimes)

    def test_store_roundtrip_preserve_unknown_and_live_sync(self) -> None:
        from yes_nk.tasks.ArenaTask import ArenaTask

        temp_cfg_dir = self.tmp / "configs"
        temp_cfg_dir.mkdir(parents=True, exist_ok=True)
        arena_json = temp_cfg_dir / "ArenaTask.json"
        arena_json.write_text(
            json.dumps({"保留字段": "keep_me", "新人竞技场对手策略": "固定最后一名"}, ensure_ascii=False),
            encoding="utf-8",
        )

        fake_live = types.SimpleNamespace(config={})
        loaded = store.load_task_config(ArenaTask, live_task=fake_live, config_dir=temp_cfg_dir)
        self.assertEqual(loaded["新人竞技场对手策略"], "固定最后一名")
        self.assertEqual(loaded["新人竞技场战力压制系数"], 0.846)

        updated = dict(loaded)
        updated["新人竞技场对手策略"] = "战力压制优先"
        updated["新人竞技场战力压制系数"] = 0.81234
        updated["领取方舟排名奖励"] = False
        updated["OCR 匹配阈值"] = 0.72
        store.save_task_config(ArenaTask, updated, live_task=fake_live, config_dir=temp_cfg_dir)

        disk = json.loads(arena_json.read_text(encoding="utf-8"))
        self.assertEqual(disk["保留字段"], "keep_me")
        self.assertEqual(disk["新人竞技场对手策略"], "战力压制优先")
        self.assertEqual(disk["新人竞技场战力压制系数"], 0.812)
        self.assertFalse(disk["领取方舟排名奖励"])
        self.assertEqual(disk["OCR 匹配阈值"], 0.72)

        # 同步到 live_task.config
        self.assertEqual(fake_live.config["新人竞技场对手策略"], "战力压制优先")
        self.assertEqual(fake_live.config["新人竞技场战力压制系数"], 0.812)

        # 恢复默认
        defaults = store.reset_task_config_defaults(ArenaTask, live_task=fake_live, config_dir=temp_cfg_dir)
        self.assertEqual(defaults["新人竞技场对手策略"], "固定最后一名")
        self.assertEqual(fake_live.config["新人竞技场对手策略"], "固定最后一名")
        disk_reset = json.loads(arena_json.read_text(encoding="utf-8"))
        self.assertEqual(disk_reset["保留字段"], "keep_me")
        self.assertEqual(disk_reset["新人竞技场对手策略"], "固定最后一名")

    def test_desktop_client_visual_param_panel_offscreen(self) -> None:
        try:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PySide6.QtWidgets import (
                QApplication,
                QCheckBox,
                QComboBox,
                QDoubleSpinBox,
                QLineEdit,
                QPushButton,
            )
            from yes_nk.gui.desktop_client import create_shell_host
        except Exception:
            self.skipTest("PySide6 / offscreen Qt 不可用")
            return

        app = QApplication.instance() or QApplication([])
        _ = app

        temp_cfg_dir = self.tmp / "configs"
        temp_cfg_dir.mkdir(parents=True, exist_ok=True)

        class _FakeLiveArena:
            def __init__(self) -> None:
                self.name = "竞技场（新人 + 特殊 + 冠军）"
                self.config: dict[str, object] = {}

        live_arena = _FakeLiveArena()
        fake_og = types.SimpleNamespace(
            executor=types.SimpleNamespace(onetime_tasks=[live_arena], trigger_tasks=[], current_task=None),
            device_manager=None,
        )
        shell_data.set_og_override(fake_og)

        with (
            mock.patch("yes_nk.gui.controller.USER_OVERRIDE_CONFIG", self.tmp / "ui_cfg.json"),
            mock.patch.object(store, "get_default_config_dir", return_value=temp_cfg_dir),
        ):
            host = create_shell_host(standalone=True)
            try:
                host.navigate("tasks")

                # 1. 切换至竞技场，调节下拉与浮点微调框 -> 实时写盘与同步内存
                host._select_task_in_page("竞技场（新人 + 特殊 + 冠军）")
                self.assertIn("新人竞技场对手策略", host._task_param_widgets)
                self.assertIn("新人竞技场战力压制系数", host._task_param_widgets)
                self.assertIn("冠军竞技场自动应援", host._task_param_widgets)

                strategy_cb = host._task_param_widgets["新人竞技场对手策略"][1]
                ratio_spin = host._task_param_widgets["新人竞技场战力压制系数"][1]
                self.assertIsInstance(strategy_cb, QComboBox)
                self.assertIsInstance(ratio_spin, QDoubleSpinBox)

                strategy_cb.setCurrentText("战力压制优先")
                ratio_spin.setValue(0.800)

                arena_json = temp_cfg_dir / "ArenaTask.json"
                self.assertTrue(arena_json.exists())
                saved_arena = json.loads(arena_json.read_text(encoding="utf-8"))
                self.assertEqual(saved_arena["新人竞技场对手策略"], "战力压制优先")
                self.assertEqual(saved_arena["新人竞技场战力压制系数"], 0.8)
                self.assertEqual(live_arena.config["新人竞技场对手策略"], "战力压制优先")

                # 2. 点击恢复默认按钮
                reset_btn = next(
                    b for b in host.pages["tasks"].findChildren(QPushButton) if b.text() == "恢复默认"
                )
                reset_btn.click()
                saved_after_reset = json.loads(arena_json.read_text(encoding="utf-8"))
                self.assertEqual(saved_after_reset["新人竞技场对手策略"], "固定最后一名")
                self.assertEqual(saved_after_reset["新人竞技场战力压制系数"], 0.846)

                # 3. 切换至道具商店，修改字符串与布尔值
                host._select_task_in_page("道具商店每日采购")
                elem_edit = host._task_param_widgets["竞技场商店代码元素优先"][1]
                scrap_cb = host._task_param_widgets["兑换废铁商店道具"][1]
                self.assertIsInstance(elem_edit, QLineEdit)
                self.assertIsInstance(scrap_cb, QCheckBox)

                elem_edit.setText("风压,燃烧")
                elem_edit.editingFinished.emit()
                scrap_cb.setChecked(True)

                saved_shop = json.loads((temp_cfg_dir / "ShopTask.json").read_text(encoding="utf-8"))
                self.assertEqual(saved_shop["竞技场商店代码元素优先"], "风压,燃烧")
                self.assertTrue(saved_shop["兑换废铁商店道具"])

                # 4. 切换至无业务参数任务（邮箱）与高级参数折叠展开 + 深浅色主题切换
                host._select_task_in_page("邮箱一键领取")
                self.assertTrue(all(s.section == "advanced" for s, _w in host._task_param_widgets.values()))
                self.assertTrue(host.detail_advanced_card.isHidden())
                host.btn_toggle_advanced_params.click()
                self.assertFalse(host.detail_advanced_card.isHidden())

                host.apply_theme("dark", save=False)
                host.apply_theme("light", save=False)
            finally:
                host.live_timer.stop()
                if host.root_widget is not None:
                    host.root_widget.close()


if __name__ == "__main__":
    unittest.main()
