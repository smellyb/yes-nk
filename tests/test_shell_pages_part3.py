"""Part C Shell 页面与弹窗离屏功能 / 双主题 / 几何适配单元测试。"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QHBoxLayout, QStackedWidget, QWidget

from tests import ui_fit_audit
from yes_nk.gui import quest_theme, theme
from yes_nk.gui.controller import DesktopClientController
from yes_nk.gui.shell import (
    accounts_ui,
    actions,
    clone_flow,
    clone_guide_page,
    home_page,
    run_confirm,
    run_notify_dialog,
    schedule_ui,
    schedule_week,
    settings_page,
    sidebar,
    wait_settings_dialog,
)
from yes_nk.tasks import run_history, run_report
from yes_nk.gui.shell.widgets import Text as ShellText
from yes_nk.gui.shell import hotkeys as hotkeys_mod
from yes_nk.utils import (
    accounts,
    click_jitter,
    desktop_clone as clone_desktop,
    disk_cleanup,
    frame_recorder,
    game_sound,
    game_status_bar,
    player_call,
    run_notify,
    tray_mode,
    wait_settings,
)


def _shell_window(side: sidebar.Sidebar, page: QWidget, width: int, height: int) -> QWidget:
    root = QWidget()
    root.resize(width, height)
    layout = QHBoxLayout(root)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    layout.addWidget(side)
    stack = QStackedWidget()
    stack.addWidget(page)
    layout.addWidget(stack, 1)
    root.show()
    QApplication.processEvents()
    return root


def _dialog_host(width: int = 1200, height: int = 760) -> QWidget:
    host = QWidget()
    host.resize(width, height)
    host.show()
    QApplication.processEvents()
    return host


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class _FakeDialog:
    """可记录构造参数并返回固定 exec 结果的模态对话框替身。"""

    instances: list["_FakeDialog"] = []
    next_result = 1

    def __init__(self, *args, **kwargs) -> None:
        self.args = args
        self.kwargs = kwargs
        self.exec_calls = 0
        _FakeDialog.instances.append(self)

    def exec(self) -> int:
        self.exec_calls += 1
        return self.next_result


def _sample_report(
    *,
    ended: str = "failed",
    label: str = "全量日常一条龙",
    finished: float | None = None,
    images: dict | None = None,
) -> dict:
    now = time.time() if finished is None else finished
    return {
        "label": label,
        "started": now - 120,
        "finished": now,
        "ended": ended,
        "rows": [
            {"key": "邮箱一键领取", "name": "邮箱一键领取", "state": "done", "duration": 12.0},
            {
                "key": "竞技场（新人 + 特殊 + 冠军）",
                "name": "竞技场（新人 + 特殊 + 冠军）",
                "state": "fail" if ended in ("failed", "error") else "done",
                "duration": 20.0,
                "note": "未找到对手战力" if ended in ("failed", "error") else "",
            },
            {
                "key": "付费商店免费礼包领取",
                "name": "付费商店免费礼包领取",
                "state": "skip",
                "duration": 0.0,
            },
        ],
        "images": images or {},
    }


class ShellPagesPart3Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        quest_theme.apply_app_font("zh_CN")

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        theme.set_theme("light")
        accounts.set_root(self.tmp / "accounts_root")
        run_history.set_default_path(self.tmp / "history.json")
        run_report.set_storage_dir(self.tmp / "reports")
        self._run_notify_file = run_notify.SETTINGS_FILE
        self._wait_file = wait_settings.SETTINGS_FILE
        run_notify.SETTINGS_FILE = self.tmp / "run_notify.json"
        wait_settings.SETTINGS_FILE = self.tmp / "wait_settings.json"
        self._schedule_file = schedule_ui.SETTINGS_FILE
        schedule_ui.set_settings_file(self.tmp / "scheduled_start.json")
        schedule_ui.reset_fired()
        schedule_ui.problem = ""
        self._logs_dir = settings_page.LOGS_DIR
        settings_page.LOGS_DIR = self.tmp / "logs"
        settings_page._fallback_flags.clear()
        settings_page._fallback_hotkeys.clear()
        settings_page._fallback_hotkeys.update(settings_page.DEFAULT_HOTKEYS)
        self._iso_files = {
            "player_call": player_call.SETTINGS_FILE,
            "click_jitter": click_jitter.SETTINGS_FILE,
            "hotkeys": hotkeys_mod.KEYS_FILE,
            "tray_mode": tray_mode.SETTINGS_FILE,
            "game_sound": game_sound.SETTINGS_FILE,
            "game_status_bar": game_status_bar.SETTINGS_FILE,
        }
        player_call.SETTINGS_FILE = self.tmp / "player_call.json"
        click_jitter.SETTINGS_FILE = self.tmp / "click_jitter.json"
        hotkeys_mod.KEYS_FILE = self.tmp / "hotkeys.json"
        tray_mode.SETTINGS_FILE = self.tmp / "tray_mode.json"
        game_sound.SETTINGS_FILE = self.tmp / "game_sound.json"
        game_status_bar.SETTINGS_FILE = self.tmp / "game_status_bar.json"
        self._frame_cfg_patch = mock.patch.object(
            frame_recorder,
            "_override_config_path",
            lambda config_path=None: self.tmp / "frame_config.json",
        )
        self._frame_cfg_patch.start()
        self.controller = DesktopClientController(config_path=self.tmp / "yes_nk_config.json")
        _FakeDialog.instances = []
        _FakeDialog.next_result = 1

    def tearDown(self) -> None:
        theme.set_theme("light")
        accounts.set_root(None)
        accounts.reset_cache()
        run_history.set_default_path(None)
        run_report.set_storage_dir(None)
        run_notify.SETTINGS_FILE = self._run_notify_file
        wait_settings.SETTINGS_FILE = self._wait_file
        schedule_ui.stop_watch()
        schedule_ui.reset_fired()
        schedule_ui.set_settings_file(self._schedule_file)
        settings_page.LOGS_DIR = self._logs_dir
        self._frame_cfg_patch.stop()
        player_call.SETTINGS_FILE = self._iso_files["player_call"]
        click_jitter.SETTINGS_FILE = self._iso_files["click_jitter"]
        hotkeys_mod.KEYS_FILE = self._iso_files["hotkeys"]
        tray_mode.SETTINGS_FILE = self._iso_files["tray_mode"]
        game_sound.SETTINGS_FILE = self._iso_files["game_sound"]
        game_status_bar.SETTINGS_FILE = self._iso_files["game_status_bar"]
        self._tmp.cleanup()

    # ------------------------------------------------------------ helpers

    def _audit_page(self, page: QWidget, label: str, sizes=((1200, 760), (960, 640))) -> None:
        for width, height in sizes:
            side = sidebar.Sidebar()
            win = _shell_window(side, page, width, height)
            try:
                for mode in ("light", "dark"):
                    theme.set_theme(mode)
                    self.app.processEvents()
                    issues = ui_fit_audit.audit_widget(win)
                    self.assertEqual(
                        issues,
                        [],
                        f"{label} @ {width}x{height} ({mode}) 几何问题: {issues}",
                    )
            finally:
                win.close()

    def _audit_dialog(self, dlg, label: str) -> None:
        try:
            for mode in ("light", "dark"):
                theme.set_theme(mode)
                self.app.processEvents()
                issues = ui_fit_audit.audit_widget(dlg)
                self.assertEqual(
                    issues, [], f"{label} ({mode}) 几何问题: {issues}"
                )
        finally:
            dlg.close()

    # ================================================================ run_notify_dialog

    def test_run_notify_dialog_wechat_and_webhook(self) -> None:
        host = _dialog_host()
        key = "SCT1234567890abcdef"
        dlg = run_notify_dialog.RunNotifyDialog(key, host)
        dlg.show()
        self.app.processEvents()

        self.assertEqual(dlg.key(), key)
        self.assertTrue(dlg.send_test_button.isEnabled())
        self.assertIn("已识别", dlg.key_status.full_text())

        # 显示 / 隐藏 SendKey
        self.assertEqual(dlg.key_edit.echoMode().name, "PasswordEchoOnEdit")
        dlg.show_key_button.click()
        self.assertEqual(dlg.show_key_button.text(), "隐藏")
        self.assertEqual(dlg.sendkey_edit.echoMode().name, "Normal")
        dlg.show_key_button.click()
        self.assertEqual(dlg.sendkey_edit.echoMode().name, "Password")

        # 无效 SendKey 时禁止测试并给出格式提示
        dlg.sendkey_edit.setText("not-a-key")
        self.app.processEvents()
        self.assertFalse(dlg.send_test_button.isEnabled())
        self.assertIn("SCT", dlg.key_status.full_text())
        dlg.sendkey_edit.setText(key)
        self.app.processEvents()

        # 启用微信通知并持久化
        dlg.wechat_toggle.setChecked(True)
        self.app.processEvents()
        self.assertTrue(run_notify.enabled())
        self.assertEqual(run_notify.sendkey(), key)

        # 测试消息（后台线程 + 模拟网络）
        with mock.patch.object(run_notify, "send_test", return_value="") as send_test:
            dlg.test_button.click()
            self.assertTrue(_wait_until(lambda: not dlg._sending))
            send_test.assert_called_once_with(key)
            self.assertIn("送达", dlg.status_label.full_text())
            self.assertTrue(_wait_until(lambda: dlg.test_button.state == "ok", timeout=1.5))
            dlg.test_button.reset()

        # 测试失败提示
        with mock.patch.object(run_notify, "send_test", return_value=run_notify.BAD_KEY):
            dlg._test_send()
            self.assertTrue(_wait_until(lambda: not dlg._sending))
            self.assertIn("测试未能送达", dlg.status_label.full_text())

        # Webhook 校验 / 开关 / 测试
        dlg.webhook_edit.setText("ftp://bad")
        self.app.processEvents()
        self.assertFalse(dlg.webhook_test_button.isEnabled())
        self.assertIn("http", dlg.webhook_status.full_text())
        dlg.webhook_edit.setText("https://hooks.example.com/yesnk")
        self.app.processEvents()
        self.assertTrue(dlg.webhook_test_button.isEnabled())
        dlg.webhook_toggle.setChecked(True)
        self.app.processEvents()
        self.assertTrue(run_notify.webhook_on())
        self.assertEqual(run_notify.webhook_url(), "https://hooks.example.com/yesnk")
        with mock.patch.object(run_notify, "send_webhook", return_value="") as send_hook:
            dlg._test_webhook()
            self.assertTrue(_wait_until(lambda: not dlg._sending_webhook))
            send_hook.assert_called_once()
            self.assertIn("2xx", dlg.webhook_result_label.full_text())

        # 关闭时保存并接受
        dlg._done()
        host.close()

        # 双主题几何审计
        host2 = _dialog_host()
        dlg2 = run_notify_dialog.RunNotifyDialog(key, host2)
        dlg2.show()
        self.app.processEvents()
        self._audit_dialog(dlg2, "RunNotifyDialog")
        host2.close()

    # ================================================================ wait_settings_dialog

    def test_wait_settings_dialog_profiles_and_persistence(self) -> None:
        host = _dialog_host()
        values = {setting: wait_settings.get(setting) for setting in wait_settings.SETTINGS}
        dlg = wait_settings_dialog.WaitSettingsDialog(values, host)
        dlg.show()
        self.app.processEvents()
        self.assertEqual(len(dlg.spins), 4)
        self.assertEqual(dlg.speed_switch.value(), "normal")
        self.assertEqual(dlg.values()[wait_settings.START_TIMEOUT], 180)

        # 切换档位
        dlg.speed_switch.button("fast").click()
        self.assertEqual(dlg.speed_mode_value(), "fast")
        self.assertIn("0.75", dlg.scale_note.full_text())

        # 修改滑块并保存
        dlg.spins[wait_settings.START_TIMEOUT].setValue(240)
        dlg.spins[wait_settings.START_RETRIES].setValue(2)
        dlg.spins[wait_settings.LOGIN_HOME_WAIT].setValue(420)
        dlg.spins[wait_settings.LOGIN_GIVE_UP].setValue(5)
        dlg.save_button.click()
        self.app.processEvents()
        self.assertEqual(wait_settings.get(wait_settings.START_TIMEOUT), 240)
        self.assertEqual(wait_settings.get(wait_settings.START_RETRIES), 2)
        self.assertEqual(wait_settings.get(wait_settings.LOGIN_HOME_WAIT), 420)
        self.assertEqual(wait_settings.get(wait_settings.LOGIN_GIVE_UP), 5)
        self.assertEqual(wait_settings.speed_mode(), "fast")
        self.assertTrue(wait_settings.SETTINGS_FILE.is_file())

        # 恢复默认
        dlg2 = wait_settings_dialog.WaitSettingsDialog(host)
        dlg2.show()
        self.app.processEvents()
        self.assertEqual(dlg2.values()[wait_settings.START_TIMEOUT], 240)
        dlg2.reset_button.click()
        self.assertEqual(dlg2.values()[wait_settings.START_TIMEOUT], 180)
        self.assertEqual(dlg2.speed_mode_value(), "normal")
        self._audit_dialog(dlg2, "WaitSettingsDialog")
        dlg.close()
        host.close()

    # ================================================================ accounts_ui

    def test_accounts_dialog_crud_switch_and_unreadable(self) -> None:
        host = _dialog_host()
        accounts.add("主号")
        dlg = accounts_ui.AccountsDialog(host)
        dlg.show()
        self.app.processEvents()
        self.assertEqual(len(dlg.account_rows), 2)
        self.assertEqual(dlg.current_name_label.full_text(), "账号 1")

        # 新增账号
        dlg.add_edit.setText("小号")
        dlg.add_button.click()
        self.app.processEvents()
        self.assertEqual(len(dlg.account_rows), 3)
        self.assertEqual(dlg.account_rows[-1].name_edit.text(), "小号")
        self.assertEqual(len(accounts.accounts()), 3)

        # 行内改名
        row = dlg.account_rows[-1]
        row.name_edit.setText("国际服小号")
        row.name_edit.editingFinished.emit()
        self.app.processEvents()
        self.assertEqual(accounts.accounts()[-1].name, "国际服小号")

        # 切换账号并显示 WeGame/NIKKE 同步提醒
        switched: list[str] = []
        dlg.switched.connect(switched.append)
        row.switch_button.click()
        self.app.processEvents()
        self.assertEqual(accounts.current_id(), "3")
        self.assertEqual(switched, ["3"])
        self.assertTrue(dlg.reminder.isVisible())
        self.assertIn("WeGame", dlg.reminder_text.full_text())

        # 默认账号不可删除；其他账号二次确认删除
        dlg.refresh()
        self.assertFalse(dlg.account_rows[0].delete_button.isEnabled())
        victim = next(r for r in dlg.account_rows if r.account.id == "2")
        victim.delete_button.click()
        self.assertEqual(victim.delete_button.text(), "确认删除？")
        self.assertEqual(len(accounts.accounts()), 3)
        victim.delete_button.click()
        self.app.processEvents()
        self.assertEqual(len(accounts.accounts()), 2)

        # 达到上限 5 个后禁用新增
        for name in ("三号", "四号", "五号"):
            dlg.add_edit.setText(name)
            dlg.add_button.click()
            self.app.processEvents()
        self.assertEqual(len(accounts.accounts()), 5)
        self.assertFalse(dlg.add_button.isEnabled())

        # 损坏的账号列表显示 Alert
        accounts_file = accounts.ACCOUNTS_FILE
        if not accounts_file.is_absolute():
            accounts_file = self.tmp / "accounts_root" / accounts_file
        accounts_file.parent.mkdir(parents=True, exist_ok=True)
        accounts_file.write_text("{not valid json", encoding="utf-8")
        accounts.reset_cache()
        dlg.refresh()
        self.app.processEvents()
        self.assertTrue(dlg.unreadable_alert.isVisible())
        self.assertIn("损坏", dlg.unreadable_text.full_text())
        self._audit_dialog(dlg, "AccountsDialog")
        host.close()

    # ================================================================ schedule

    def test_schedule_models_persistence_and_next_run(self) -> None:
        self.assertEqual(schedule_ui.next_text(), ("", ""))
        slot = schedule_ui.Slot(kind="reset", days=[0, 1, 2, 3, 4, 5, 6])
        self.assertEqual(slot.effective_time(), (schedule_ui.RESET_HOUR, schedule_ui.RESET_MINUTE))
        plan = schedule_ui.Settings(
            enabled=True,
            wake=True,
            in_clone=True,
            close_game=True,
            shutdown=False,
            slots=[
                schedule_ui.Slot(hour=21, minute=0, days=[2], account=""),
                schedule_ui.Slot(hour=9, minute=30, days=[2], kind="reset"),
            ],
        )
        self.assertEqual(schedule_ui.store(plan), "")
        loaded = schedule_ui.settings()
        self.assertTrue(loaded.enabled)
        self.assertTrue(loaded.wake)
        self.assertTrue(loaded.in_clone)
        self.assertEqual(len(loaded.slots), 2)
        self.assertEqual(loaded.slots[1].kind, "reset")
        self.assertEqual(loaded.slots[1].effective_time(), (4, 5))

        now = datetime(2026, 12, 16, 10, 0)  # 周三
        moment = schedule_ui.next_run(loaded, now)
        self.assertIsNotNone(moment)
        assert moment is not None
        self.assertEqual(moment.strftime("%H:%M"), "21:00")
        clock, day = schedule_ui.next_text(now)
        self.assertEqual(clock, "21:00")
        self.assertIn("今天", day)
        self.assertEqual(len(schedule_ui.slots_at(loaded, moment)), 1)

        past = schedule_ui.next_run(loaded, datetime(2026, 12, 16, 22, 0))
        assert past is not None
        # 04:05 每日重置后的时段次日触发
        self.assertEqual(past.strftime("%H:%M"), "04:05")
        self.assertEqual(past.day, 17)

        why = schedule_ui.set_enabled(False)
        self.assertEqual(why, "")
        self.assertFalse(schedule_ui.settings().enabled)
        self.assertEqual(schedule_ui.next_text(now), ("", ""))

    def test_slot_editor_dialog_fields_and_validation(self) -> None:
        host = _dialog_host()
        accounts.add("主号")
        accounts.add("副号")
        slot = schedule_ui.Slot(hour=20, minute=30, days=[0, 2, 4], account="1", on=True)
        editor = schedule_week.SlotEditorDialog(slot, host, new=True, known=accounts.accounts())
        editor.show()
        self.app.processEvents()
        self.assertEqual(len(editor.day_chips), 7)
        self.assertEqual(editor.minute_select.currentData(), 30)
        self.assertEqual(editor.slot.days, [0, 2, 4])

        # 取消全部星期 -> 禁止确认并显示原因
        for chip in editor.day_chips:
            if chip.isChecked():
                chip.click()
        self.app.processEvents()
        self.assertFalse(editor.ok_button.isEnabled())
        self.assertTrue(editor.problem.isVisible())
        editor.day_chips[5].click()
        self.assertTrue(editor.ok_button.isEnabled())

        # 切换到每日重置后 04:05 锚点（每天运行，星期自动全选并锁定）
        editor.kind_switch.button("reset").click()
        self.app.processEvents()
        self.assertEqual(editor.slot.kind, "reset")
        self.assertEqual(editor.slot.effective_time(), (4, 5))
        self.assertEqual(editor.slot.days, list(range(7)))
        self.assertFalse(editor.hour_select.isEnabled())
        self.assertFalse(editor.day_chips[0].isEnabled())
        self.assertIn("04:05", editor.time_note.full_text())

        # 切回指定时间并设置 15 分钟步进
        editor.kind_switch.button("time").click()
        self.app.processEvents()
        self.assertTrue(editor.day_chips[0].isEnabled())
        for chip in editor.day_chips:
            if chip.day != 5 and chip.isChecked():
                chip.click()
        editor.hour_select.setCurrentText("22")
        editor.minute_select.setCurrentText("45")
        self.app.processEvents()
        self.assertEqual(editor.slot.effective_time(), (22, 45))

        # 自定义任务覆写列表
        self.assertFalse(editor.tasks_scroll.isVisible())
        editor.override_toggle.setChecked(True)
        self.app.processEvents()
        self.assertTrue(editor.tasks_scroll.isVisible())
        self.assertGreaterEqual(len(editor.task_checkboxes), 10)
        keys = list(editor.task_checkboxes)[:2]
        for key in keys:
            editor.task_checkboxes[key].setChecked(True)
        self.app.processEvents()
        self.assertTrue(set(keys).issubset(set(editor.slot.tasks or [])))
        editor.override_toggle.setChecked(False)
        self.assertIsNone(editor.slot.tasks)

        # 关闭启用开关并确认
        editor.enabled_toggle.setChecked(False)
        editor.ok_button.click()
        result = editor.result_slot()
        self.assertFalse(result.on)
        self.assertEqual(result.effective_time(), (22, 45))
        self.assertEqual(result.days, [5])
        self.assertIsNone(result.tasks)
        account_texts = [
            editor.account_select.itemData(i) for i in range(editor.account_select.count())
        ]
        self.assertIn("2", account_texts)

        editor2 = schedule_week.SlotEditorDialog(slot, host, new=False, known=accounts.accounts())
        editor2.show()
        self.app.processEvents()
        self.assertIsNotNone(editor2.delete_button)
        editor2.delete_button.click()
        self.assertTrue(editor2.deleted)
        self._audit_dialog(editor2, "SlotEditorDialog")
        host.close()

    def test_schedule_dialog_and_watcher(self) -> None:
        host = _dialog_host()
        accounts.add("主号")
        dlg = schedule_week.ScheduleDialog(host)
        dlg.show()
        self.app.processEvents()
        self.assertFalse(dlg.working.enabled)
        self.assertFalse(dlg.body.isEnabled())
        self.assertIsNotNone(dlg.week)

        # 打开总开关并新增时段
        dlg.master.setChecked(True)
        self.app.processEvents()
        self.assertTrue(dlg.working.enabled)
        self.assertTrue(dlg.body.isEnabled())

        saved_slot = schedule_ui.Slot(hour=21, minute=0, days=[0, 2, 4], on=True)
        fake_editor = SimpleNamespace(
            exec=lambda: 1,
            deleted=False,
            result_slot=lambda: saved_slot,
        )
        with mock.patch.object(schedule_week, "SlotEditorDialog", return_value=fake_editor):
            dlg.add_button.click()
            self.app.processEvents()
        self.assertEqual(len(dlg.working.slots), 1)
        self.assertEqual(dlg.week.slot_blocks(), 1)
        self.assertGreaterEqual(dlg.week.slot_count(), 3)

        # 选项与保存
        dlg.wake.setChecked(True)
        dlg.in_clone.setChecked(True)
        dlg.close_game.setChecked(True)
        dlg.shutdown.setChecked(False)
        for mode in ("light", "dark"):
            theme.set_theme(mode)
            self.app.processEvents()
            issues = ui_fit_audit.audit_widget(dlg)
            self.assertEqual(issues, [], f"ScheduleDialog ({mode}): {issues}")
        theme.set_theme("light")
        dlg.save_button.click()
        self.app.processEvents()
        plan = schedule_ui.settings()
        self.assertTrue(plan.enabled)
        self.assertTrue(plan.wake)
        self.assertTrue(plan.in_clone)
        self.assertTrue(plan.close_game)
        self.assertFalse(plan.shutdown)
        self.assertEqual(len(plan.slots), 1)
        self.assertTrue(schedule_ui.SETTINGS_FILE.is_file())

        # 周历点击发出信号
        canvas = dlg.week.canvas
        self.assertGreaterEqual(canvas.block_count(), 1)
        slot_rects = canvas.slot_rects()
        self.assertEqual(slot_rects[0][0].hour, 21)

        # 运行时检查器：到期触发一次且去重
        now = datetime(2026, 12, 16, 21, 0)  # 周三
        with mock.patch.object(actions, "start", return_value=(True, "已启动")) as start_mock:
            with mock.patch.object(clone_flow, "available", return_value=False):
                triggered = schedule_ui.check_due(shell=None, now=now)
                self.assertEqual(len(triggered), 1)
                start_mock.assert_called_once()
                # 同一分钟重复检查不重复触发
                self.assertEqual(schedule_ui.check_due(shell=None, now=now), [])
                # 非匹配星期不触发
                schedule_ui.reset_fired()
                other_day = datetime(2026, 12, 17, 21, 0)  # 周四
                self.assertEqual(schedule_ui.check_due(shell=None, now=other_day), [])

        class _FakeShell(QWidget):
            pass

        shell = _FakeShell()
        timer = schedule_ui.start_watch(shell)
        self.assertIsNotNone(timer)
        self.assertEqual(timer.interval(), schedule_ui.WATCH_MS)
        self.assertTrue(timer.isActive())
        schedule_ui.stop_watch()

        dlg.close()
        shell.close()
        host.close()

    # ================================================================ clone_guide_page

    def test_clone_guide_page_self_check_fixes_and_qa(self) -> None:
        host = _dialog_host()
        checks = [
            clone_desktop.CloneCheck("Windows", "ok", "专业版，支持桌面分身"),
            clone_desktop.CloneCheck("第一次设定", "warn", "尚未完成设定", "第一次设定"),
            clone_desktop.CloneCheck("远程桌面服务", "warn", "已被禁用", "帮我打开"),
            clone_desktop.CloneCheck("Windows Hello", "warn", "只允许 Windows Hello 登录", "帮我关掉"),
            clone_desktop.CloneCheck("要打的密码", "ok", "微软账号的密码，不是 PIN"),
        ]
        conflicts = [{"name": "wegame.exe", "pid": 1}, {"name": "nikke.exe", "pid": 2}]
        with (
            mock.patch.object(clone_desktop, "check_this_pc", return_value=checks),
            mock.patch.object(clone_desktop, "main_session_conflicts", return_value=conflicts),
            mock.patch.object(clone_desktop, "microsoft_account", return_value=True),
        ):
            page = clone_guide_page.CloneGuidePage(self.controller)
            win = _shell_window(sidebar.Sidebar(), page, 1200, 760)
            try:
                self.app.processEvents()
                self.assertEqual([b.text() for b in page.step_buttons], [
                    "1. 第一次设定",
                    "2. 在桌面分身跑",
                    "3. 结束 / 还原分身",
                ])
                button_texts = [b.text() for b in page.fix_buttons]
                self.assertIn("帮我打开远程桌面服务", button_texts)
                self.assertIn("帮我关掉仅限 Windows Hello", button_texts)
                self.assertIn("第一次设定", button_texts)
                self.assertIn("不是 PIN", page.password_hint.full_text())
                self.assertEqual(page.conflict_button.text(), "关闭主桌面冲突 WeGame")
                self.assertTrue(page.conflict_row.isVisible())
                self.assertIn("wegame.exe", page.conflict_text.full_text())

                # 一键修复按钮
                with (
                    mock.patch.object(clone_desktop, "enable_remote_desktop_service", return_value=True) as enable_svc,
                    mock.patch.object(clone_desktop, "turn_off_hello_only", return_value=True) as hello,
                    mock.patch.object(clone_desktop, "run_setup", return_value=True) as setup,
                ):
                    page._fix("帮我打开")
                    enable_svc.assert_called_once()
                    self.assertIn("已经打开", page.note.full_text())
                    page._fix("帮我关掉")
                    hello.assert_called_once()
                    self.assertIn("已关闭", page.note.full_text())
                    page._fix("第一次设定")
                    setup.assert_called_once()
                    self.assertIn("管理员确认", page.note.full_text())
                with mock.patch.object(
                    clone_desktop, "close_main_session_conflicts", return_value=["wegame.exe"]
                ) as close_conflicts:
                    page.conflict_button.click()
                    close_conflicts.assert_called_once()
                    self.assertIn("wegame.exe", page.note.full_text())

                # Q&A 手风琴：Lucide 箭头而非文本字符
                self.assertEqual(len(page._qa_cards), len(clone_desktop.CLONE_TROUBLESHOOT_QA))
                card = page._qa_cards[0]
                self.assertFalse(card.is_expanded())
                self.assertEqual(card.arrow._icon, "chevron-right")
                self.assertFalse(card.answer.isVisible())
                card.toggle()
                self.assertTrue(card.is_expanded())
                self.assertEqual(card.arrow._icon, "chevron-down")
                for widget in page.findChildren(ShellText):
                    value = widget.full_text()
                    self.assertNotIn("▸", value)
                    self.assertNotIn("▾", value)

                # 打开分身目录
                with mock.patch.object(clone_desktop, "open_clone_folder", return_value=True) as open_folder:
                    page.open_folder_button.click()
                    open_folder.assert_called_once()

                # 查看日志抽屉
                with mock.patch.object(
                    clone_desktop, "read_log_tail", return_value="viewer log line 1\nline 2"
                ):
                    self.assertFalse(page.log_box.isVisible())
                    page.log_toggle_button.click()
                    self.app.processEvents()
                    self.assertTrue(page.log_box.isVisible())
                    self.assertIn("viewer log line 1", page.log_text.full_text())
                    page.log_toggle_button.click()
                    self.app.processEvents()
                    self.assertFalse(page.log_box.isVisible())

                # 双主题 + 双尺寸几何审计
                for width, height in ((1200, 760), (960, 640)):
                    win.resize(width, height)
                    for mode in ("light", "dark"):
                        theme.set_theme(mode)
                        self.app.processEvents()
                        issues = ui_fit_audit.audit_widget(win)
                        self.assertEqual(
                            issues, [], f"CloneGuidePage @ {width}x{height} ({mode}): {issues}"
                        )
            finally:
                win.close()
        host.close()

    # ================================================================ settings_page

    def test_settings_page_sections_actions_and_fit(self) -> None:
        page = settings_page.SettingsPage(self.controller)
        side = sidebar.Sidebar()
        win = _shell_window(side, page, 1200, 760)
        try:
            # 主题信号
            emitted: list[tuple[str, object]] = []
            page.theme_requested.connect(lambda mode, origin: emitted.append((mode, origin)))
            page.theme_switch.button("dark").click()
            self.app.processEvents()
            self.assertEqual(emitted[-1][0], "dark")
            self.assertIsInstance(emitted[-1][1], QPoint)
            self.assertEqual(self.controller.state.theme_mode, "dark")
            theme.set_theme("light")
            page._sync_theme_switch()

            # 自动运行开关与持久化
            page.autorun_toggle.setChecked(True)
            page.autorun_clone_toggle.setChecked(True)
            self.app.processEvents()
            self.assertTrue(self.controller.state.autorun_enabled)
            self.assertTrue(self.controller.state.autorun_in_clone)
            saved = json.loads(self.controller.config_path.read_text(encoding="utf-8"))
            self.assertTrue(saved["ui"]["autorun_enabled"])

            # 运行模式
            page.mode_switch.button("background_post_message").click()
            self.app.processEvents()
            self.assertEqual(self.controller.state.run_mode, "background_post_message")
            self.assertIn("后台窗口消息", page.mode_row.sub.full_text())

            # 点击微抖
            with mock.patch("yes_nk.utils.click_jitter.set_enabled") as jitter_set:
                page.jitter_toggle.setChecked(True)
                self.app.processEvents()
                jitter_set.assert_called_once_with(True)

            # 等待设置弹窗
            _FakeDialog.instances = []
            with mock.patch.object(
                wait_settings_dialog, "WaitSettingsDialog", _FakeDialog
            ):
                page.wait_button.click()
                self.app.processEvents()
            self.assertEqual(len(_FakeDialog.instances), 1)

            # 玩家呼救提示音
            with (
                mock.patch.object(player_call, "set_sound_on") as sound_set,
                mock.patch.object(player_call, "set_volume") as volume_set,
            ):
                page.call_sound_toggle.setChecked(not page.call_sound_toggle.isChecked())
                self.app.processEvents()
                sound_set.assert_called_once()
                page.call_volume_slider.setValue(35)
                self.app.processEvents()
                volume_set.assert_called_once_with(35)

            # 热键下拉：修改与冲突回退
            page.hotkey_pause_select.setCurrentText("F10")
            self.app.processEvents()
            self.assertEqual(settings_page._read_hotkeys()["pause"], "F10")
            page.hotkey_stop_select.setCurrentText("F10")
            self.app.processEvents()
            self.assertEqual(settings_page._read_hotkeys()["stop"], "F9")
            self.assertIn("不能共用热键", page.hotkey_note.full_text())

            # 通知状态与配置弹窗
            run_notify.set_sendkey("SCT1234567890abcdef")
            run_notify.set_enabled(True)
            page.refresh()
            self.assertEqual(page.notify_status_pill.full_text(), "已开启")
            self.assertIn("SCT12", page.notify_row.sub.full_text())
            _FakeDialog.instances = []
            with mock.patch.object(run_notify_dialog, "RunNotifyDialog", _FakeDialog):
                page.notify_button.click()
                self.app.processEvents()
            self.assertEqual(len(_FakeDialog.instances), 1)
            with mock.patch.object(schedule_week, "ScheduleDialog", _FakeDialog):
                page.schedule_button.click()
                self.app.processEvents()
            with mock.patch.object(accounts_ui, "AccountsDialog", _FakeDialog):
                page.accounts_button.click()
                self.app.processEvents()
            self.assertEqual(len(_FakeDialog.instances), 3)

            # 游戏路径保存与自动检测
            game_exe = str(self.tmp / "nikke.exe")
            page.game_path_edit.setText(game_exe)
            page.game_path_edit.editingFinished.emit()
            self.assertEqual(self.controller.state.game_exe_path, game_exe)
            with mock.patch("yes_nk.game_path.resolve_launcher_exe_path", return_value=game_exe), \
                 mock.patch("yes_nk.game_path.resolve_game_exe_path", return_value=game_exe):
                page.detect_game_button.click()
                self.assertIn(game_exe, page.game_note.full_text())

            # 16:9 校准
            with (
                mock.patch("yes_nk.utils.window_1080p.find_nikke_hwnd", return_value=0),
                mock.patch("yes_nk.utils.window_1080p.resize_client_to_16_9") as resize_mock,
            ):
                page.calibrate_button.click()
                self.assertIn("未检测到", page.game_note.full_text())
                resize_mock.assert_not_called()
            with (
                mock.patch("yes_nk.utils.window_1080p.find_nikke_hwnd", return_value=1234),
                mock.patch("yes_nk.utils.window_1080p.resize_client_to_16_9", return_value=True) as resize_mock,
            ):
                page.resolution_select.setCurrentText("1600×900")
                page.calibrate_button.click()
                resize_mock.assert_called_once_with(1234, target_width=1600, target_height=900)
                self.assertIn("1600×900", page.game_note.full_text())

            # Auto-HDR 写入
            with (
                mock.patch("yes_nk.compat.auto_hdr_registry.get_game_auto_hdr", return_value="unset"),
                mock.patch("yes_nk.compat.auto_hdr_registry.set_game_auto_hdr") as hdr_set,
            ):
                page.refresh()
                self.assertFalse(page.hdr_toggle.isChecked())
                page.hdr_toggle.setChecked(True)
                self.app.processEvents()
                hdr_set.assert_called_once_with(game_exe, "disable")

            # 桌面分身维护
            with mock.patch.object(clone_desktop, "open_clone_folder", return_value=True):
                page.clone_folder_button.click()
                self.assertIn("已打开分身目录", page.clone_note.full_text())
            with mock.patch.object(clone_desktop, "run_setup", return_value=True) as undo_setup:
                page.clone_restore_button.click()
                self.assertIn("再次点击", page.clone_restore_button.text())
                undo_setup.assert_not_called()
                page.clone_restore_button.click()
                undo_setup.assert_called_once_with(undo=True)

            # 日志目录 / 缓存清理 / 录帧开关
            with mock.patch.object(settings_page, "_open_folder", return_value=True):
                page.logs_button.click()
                self.assertIn("已打开日志目录", page.dev_note.full_text())
            with mock.patch.object(disk_cleanup, "clean_up", return_value=4096):
                page.cleanup_button.click()
                self.assertIn("4.0 KB", page.dev_note.full_text())
            with mock.patch("yes_nk.utils.frame_recorder.set_configured_enabled", return_value=True) as rec_set:
                page.frame_recorder_toggle.setChecked(True)
                self.app.processEvents()
                rec_set.assert_called_once_with(True)

            # MaaNikke 折叠卡片
            self.assertFalse(page.maa_body.isVisible())
            page.maa_toggle_button.click()
            self.app.processEvents()
            self.assertTrue(page.maa_body.isVisible())
            maa_dir = self.tmp / "maa_images"
            maa_dir.mkdir()
            page.maa_dir_edit.setText(str(maa_dir))
            report = SimpleNamespace(matched_features=[1, 2], missing_features=[3])
            with mock.patch.object(
                self.controller, "import_maa_assets", return_value=report
            ) as import_mock:
                page.maa_import_button.click()
                import_mock.assert_called_once_with(maa_dir)
                self.assertIn("匹配 2 项", page.maa_note.full_text())
            page.maa_pipeline_edit.setText(str(maa_dir))
            analysis = SimpleNamespace(
                scanned_files=3, total_nodes=30, referenced_templates=["a"], mapped_tasks=["b", "c"]
            )
            with mock.patch.object(
                self.controller, "analyze_maa_pipelines", return_value=analysis
            ):
                page.maa_analyze_button.click()
                self.assertIn("扫描 3 个 JSON", page.maa_note.full_text())

            # 日志预览抽屉
            settings_page.LOGS_DIR.mkdir(parents=True, exist_ok=True)
            (settings_page.LOGS_DIR / "yes-nk.log").write_text(
                "line-one\nline-two latest", encoding="utf-8"
            )
            self.assertFalse(page.log_preview_box.isVisible())
            page.log_preview_button.click()
            self.app.processEvents()
            self.assertTrue(page.log_preview_box.isVisible())
            self.assertIn("latest", page.log_preview_text.full_text())
            page.log_preview_button.click()
            self.assertFalse(page.log_preview_box.isVisible())

            # 双主题 + 双尺寸审计
            for width, height in ((1200, 760), (960, 640)):
                win.resize(width, height)
                for mode in ("light", "dark"):
                    theme.set_theme(mode)
                    self.app.processEvents()
                    issues = ui_fit_audit.audit_widget(win)
                    self.assertEqual(
                        issues, [], f"SettingsPage @ {width}x{height} ({mode}): {issues}"
                    )
        finally:
            win.close()

    # ================================================================ home_page

    def test_home_page_idle_tiles_and_controls(self) -> None:
        opened: list[tuple] = []
        navs: list[str] = []
        history = run_history.default_store()
        history.record("邮箱一键领取", True, duration=20.0)
        history.record("竞技场（新人 + 特殊 + 冠军）", True, duration=30.0)

        # 定时计划启用一条，验证卡片联动
        schedule_ui.store(
            schedule_ui.Settings(
                enabled=True,
                slots=[schedule_ui.Slot(hour=21, minute=0, days=list(range(7)))],
            )
        )
        page = home_page.HomePage(
            lambda *args: opened.append(args),
            navs.append,
            self.controller,
        )
        win = _shell_window(sidebar.Sidebar(), page, 1200, 760)
        try:
            self.app.processEvents()
            self.assertEqual(page.current_view(), "idle")
            self.assertTrue(page.stack.currentWidget() is page.idle)
            self.assertGreaterEqual(len(page._tiles), 20)
            self.assertTrue(page.schedule_card.value.full_text() == "21:00")
            self.assertTrue(page.schedule_card.unit.full_text().startswith("下次"))

            # 今日完成数与进度环
            self.assertEqual(page.ring._done, 2)
            enabled_count = sum(1 for v in page._toggles().values() if v)
            self.assertEqual(page.ring._total, enabled_count)
            self.assertIn("预计约", page.eta_pill.full_text())
            self.assertTrue(page.eta_pill.isVisible())

            # 点击磁贴切换开启 / 关闭
            key = "邮箱一键领取"
            tile = page._tiles[key]
            before = tile.included
            QTest.mouseClick(tile, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertEqual(page._toggles()[key], not before)
            saved = json.loads(self.controller.config_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["daily_toggles"][key], not before)

            # 点击右上角齿轮跳转任务参数且不切换勾选
            page.refresh()
            tile = page._tiles[key]
            included_before = tile.included
            QTest.mouseClick(tile.gear, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertEqual(opened[-1], ("tasks", key))
            self.assertEqual(page._toggles()[key], included_before)

            # 游戏窗口卡片：正常 16:9 / 非 16:9 / 校准
            card = page.game_size_card
            card._probe_window = lambda: None
            card.refresh()
            self.assertIn("未检测到", card.status.full_text())
            self.assertFalse(card.calibrate())
            card._message = ""
            card._probe_window = lambda: (1, 1920, 1080)
            card.refresh()
            self.assertIn("16:9 正常", card.status.full_text())
            card._probe_window = lambda: (1, 1600, 1000)
            card.refresh()
            self.assertIn("非 16:9", card.status.full_text())
            with mock.patch("yes_nk.utils.window_1080p.resize_client_to_16_9", return_value=True) as resize_mock:
                self.assertTrue(card.calibrate())
                resize_mock.assert_called_once_with(1, target_width=1600, target_height=900)

            # 启动日常：通过 RunConfirm 模态确认（替身直接确认）
            class _FakeConfirm:
                instances: list["_FakeConfirm"] = []

                def __init__(self, parent, items, **kwargs) -> None:
                    self.items = items
                    self.kwargs = kwargs
                    self._on_confirm = kwargs.get("on_confirm")
                    _FakeConfirm.instances.append(self)

                def exec(self) -> int:
                    if self._on_confirm is not None:
                        self._on_confirm(
                            {
                                "mode": "incomplete",
                                "ticks": {item["key"]: item["included"] for item in self.items},
                                "run_keys": [item["key"] for item in self.items if item["included"]],
                                "in_clone": bool(self.kwargs.get("in_clone")),
                                "close_game": False,
                                "continue_on_failure": False,
                            }
                        )
                    return 1

            with (
                mock.patch.object(run_confirm, "RunConfirm", _FakeConfirm),
                mock.patch.object(actions, "start", return_value=(True, "已启动日常")) as start_mock,
            ):
                page.start_daily_button.click()
                self.app.processEvents()
                self.assertEqual(len(_FakeConfirm.instances), 1)
                self.assertFalse(_FakeConfirm.instances[0].kwargs["in_clone"])
                start_mock.assert_called_once()
                self.assertEqual(start_mock.call_args.kwargs["run_mode"], "incomplete")

            # 在桌面分身跑（确认 in_clone=True）
            with (
                mock.patch.object(run_confirm, "RunConfirm", _FakeConfirm),
                mock.patch.object(
                    clone_flow, "open_clone_for_task", return_value=(True, "已打开分身")
                ) as clone_mock,
            ):
                page.start_clone_button.click()
                self.app.processEvents()
                self.assertTrue(_FakeConfirm.instances[-1].kwargs["in_clone"])
                clone_mock.assert_called_once()
            self.assertIn("已打开分身", page._last_action_message)

            # 崩溃恢复横幅
            page.show_report(
                {
                    "label": "全量日常一条龙",
                    "crashed": True,
                    "finished": time.time() - 60,
                }
            )
            self.app.processEvents()
            self.assertTrue(page.crashed_banner.isVisible())
            self.assertIn("没有正常结束", page.crashed_text.full_text())
            page.crashed_view_button.click()
            self.app.processEvents()
            self.assertEqual(page.current_view(), "summary")

            # 回到日常面板 → 返回上次战报按钮出现
            page.leave_summary()
            self.app.processEvents()
            self.assertEqual(page.current_view(), "idle")
            self.assertTrue(page.resume_summary_button.isVisible())
            page.resume_summary_button.click()
            self.app.processEvents()
            self.assertEqual(page.current_view(), "summary")

            # 双主题 + 双尺寸 idle 态审计
            page.leave_summary()
            for width, height in ((1200, 760), (960, 640)):
                win.resize(width, height)
                for mode in ("light", "dark"):
                    theme.set_theme(mode)
                    self.app.processEvents()
                    issues = ui_fit_audit.audit_widget(win)
                    self.assertEqual(
                        issues, [], f"HomePage idle @ {width}x{height} ({mode}): {issues}"
                    )
        finally:
            win.close()

    def test_home_page_running_cockpit_and_controls(self) -> None:
        page = home_page.HomePage(lambda *a: None, lambda k: None, self.controller)
        win = _shell_window(sidebar.Sidebar(), page, 1200, 760)
        try:
            now = time.time()
            report = {
                "label": "全量日常一条龙",
                "started": now - 45,
                "current": "竞技场（新人 + 特殊 + 冠军）",
                "rows": [
                    {"key": "邮箱一键领取", "name": "邮箱一键领取", "state": "done", "duration": 12.0},
                    {
                        "key": "竞技场（新人 + 特殊 + 冠军）",
                        "name": "竞技场（新人 + 特殊 + 冠军）",
                        "state": "run",
                        "started": now - 8,
                    },
                    {"key": "付费商店免费礼包领取", "name": "付费商店免费礼包领取", "state": "wait"},
                    {"key": "拦截战挑战与快速扫荡", "name": "拦截战挑战与快速扫荡", "state": "fail", "note": "超时"},
                ],
                "logs": [{"text": "进入竞技场页面"}],
            }
            fake_task = SimpleNamespace(name="全量日常一条龙", paused=False, remote=False, start_time=now - 45)

            with mock.patch.object(clone_flow, "active_run", return_value=(report, fake_task)):
                page.refresh()
                self.app.processEvents()
            self.assertEqual(page.current_view(), "running")
            self.assertTrue(page.stack.currentWidget() is page.running)
            self.assertEqual(page.run_title.full_text(), "竞技场（新人 + 特殊 + 冠军）")
            self.assertEqual(page.run_timeline.row_count(), 4)
            self.assertIn("完成", page.run_count.full_text())
            self.assertIn("失败", page.run_count.full_text())
            self.assertTrue(page.seg_bar.isVisible())
            self.assertGreater(len(page.logs()), 0)
            self.assertEqual(page.step_pill.full_text(), "竞技场（新人 + 特殊 + 冠军）")
            self.assertIn("已用时", page.run_elapsed.full_text())
            self.assertIn("预计还需", page.run_eta.full_text())

            # 手动时间线与日志滚动行
            page.set_timeline(report["rows"], now=now)
            page.set_logs(["12:00:01 开始", "12:00:05 完成邮箱", "12:00:08 进入竞技场"])
            self.assertEqual(
                page.log_lines[0].full_text(), "12:00:01 开始"
            )
            self.assertEqual(page.log_lines[2].full_text(), "12:00:08 进入竞技场")
            self.assertEqual(page.log_lines[3].full_text(), "")
            page.append_log("12:00:09 点击挑战")
            self.assertEqual(len(page.logs()), 4)

            # 实时画面：桌面分身 LIVE_FILE 读取
            image_path = self.tmp / "clone-live.jpg"
            image = QImage(96, 54, QImage.Format.Format_RGB32)
            image.fill(QColor(90, 120, 200))
            image.save(str(image_path), "JPG")
            self.assertFalse(page.live_view.has_frame())
            page.live_view.set_remote(image_path)
            page.live_view._load_remote()
            self.app.processEvents()
            self.assertTrue(page.live_view.has_frame())
            page.live_view.set_remote(None)
            page.live_view.set_placeholder("等待游戏画面")
            self.assertFalse(page.live_view.has_frame())

            # 暂停 / 继续 / 停止
            with mock.patch.object(actions, "toggle_pause", return_value=(True, "已暂停")) as pause_mock:
                self.assertTrue(page._pause("test"))
                pause_mock.assert_called_once_with(fake_task)
            remote_task = SimpleNamespace(name="全量日常一条龙", paused=False, remote=True)
            with mock.patch.object(actions, "toggle_pause", return_value=(True, "已暂停")) as pause_mock:
                page._active_task = remote_task
                self.assertTrue(page._pause("hotkey"))
                pause_mock.assert_called_once_with(None)
            with mock.patch.object(actions, "stop", return_value=(True, "已停止")) as stop_mock:
                page._active_task = fake_task
                self.assertTrue(page._stop("ui"))
                stop_mock.assert_called_once_with(fake_task)

            # 运行结束后自动进入战报结算
            finished = _sample_report(ended="done")
            with (
                mock.patch.object(clone_flow, "active_run", return_value=(None, None)),
                mock.patch.object(run_report, "latest", return_value=finished),
            ):
                page._was_active = True
                page.refresh()
                self.app.processEvents()
            self.assertEqual(page.current_view(), "summary")

            # 双主题 + 双尺寸 running 态审计
            page.set_view("running")
            page.set_timeline(report["rows"], now=now)
            page.set_logs(["12:00:01 开始", "12:00:05 完成邮箱"])
            for width, height in ((1200, 760), (960, 640)):
                win.resize(width, height)
                for mode in ("light", "dark"):
                    theme.set_theme(mode)
                    self.app.processEvents()
                    issues = ui_fit_audit.audit_widget(win)
                    self.assertEqual(
                        issues, [], f"HomePage running @ {width}x{height} ({mode}): {issues}"
                    )
        finally:
            win.close()

    def test_home_page_summary_report_and_history(self) -> None:
        navs: list[str] = []
        page = home_page.HomePage(lambda *a: None, navs.append, self.controller)
        win = _shell_window(sidebar.Sidebar(), page, 1200, 760)
        try:
            # 截图文件
            image_path = self.tmp / "settle.png"
            shot = QImage(160, 90, QImage.Format.Format_RGB32)
            shot.fill(QColor(120, 110, 190))
            shot.save(str(image_path), "PNG")
            failed = _sample_report(ended="failed", images={"settle": [str(image_path)]})
            page.show_report(failed)
            self.app.processEvents()
            self.assertEqual(page.current_view(), "summary")
            self.assertTrue(page.stack.currentWidget() is page.summary)
            self.assertEqual(page.title.full_text(), "运行已结束")
            self.assertEqual(page.sum_done.full_text(), "1")
            self.assertEqual(page.sum_skip.full_text(), "1")
            self.assertEqual(page.sum_fail.full_text(), "1")
            self.assertEqual(page.sum_time.full_text(), "2:00")
            self.assertEqual(page.report_banner.property("alert"), "bad")
            self.assertIn("1 项失败", page.report_banner.message_label.full_text())
            self.assertTrue(page.view_report_button.isVisible())
            self.assertTrue(page.problem_report_button.isVisible())
            self.assertTrue(page.shots_card.isVisible())
            self.assertEqual(page.summary_timeline.row_count(), 3)
            self.assertTrue(page.home_button.isVisible())

            page.view_report_button.click()
            self.assertEqual(navs[-1], "report")
            page.problem_report_button.click()
            self.assertEqual(navs[-1], "problem")

            # 全部成功战报
            success = _sample_report(ended="done")
            success["rows"][1]["state"] = "done"
            success["rows"][1]["note"] = ""
            page.show_report(success)
            self.app.processEvents()
            self.assertEqual(page.title.full_text(), "本次日常已完成")
            self.assertEqual(page.report_banner.property("alert"), "ok")
            self.assertIn("全部完成", page.report_banner.message_label.full_text())
            self.assertFalse(page.problem_report_button.isVisible())
            self.assertEqual(page.sum_fail.full_text(), "0")
            self.assertFalse(page.shots_card.isVisible())

            # 当天多次运行切换 Segmented
            reports_path = run_report._report_path()
            reports_path.parent.mkdir(parents=True, exist_ok=True)
            now = time.time()
            second = _sample_report(ended="done", label="快速收菜", finished=now - 5)
            payload = {
                "全量日常一条龙": success,
                "快速收菜": second,
            }
            reports_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            page.refresh()
            self.app.processEvents()
            self.assertIsNotNone(page.summary_switch)
            assert page.summary_switch is not None
            self.assertEqual(set(page.summary_switch._buttons.keys()), {"全量日常一条龙", "快速收菜"})
            page.summary_switch.button("快速收菜").click()
            self.app.processEvents()
            self.assertEqual(page._summary["label"], "快速收菜")

            # 离开并返回上次战报
            page.leave_summary()
            self.app.processEvents()
            self.assertEqual(page.current_view(), "idle")
            self.assertIsNone(page._summary)
            self.assertTrue(page.resume_summary_button.isVisible())
            page.resume_summary_button.click()
            self.app.processEvents()
            self.assertEqual(page.current_view(), "summary")

            # 双主题 + 双尺寸 summary 态审计（带截图）
            page.show_report(failed)
            for width, height in ((1200, 760), (960, 640)):
                win.resize(width, height)
                for mode in ("light", "dark"):
                    theme.set_theme(mode)
                    self.app.processEvents()
                    issues = ui_fit_audit.audit_widget(win)
                    self.assertEqual(
                        issues, [], f"HomePage summary @ {width}x{height} ({mode}): {issues}"
                    )
        finally:
            win.close()


if __name__ == "__main__":
    unittest.main()
