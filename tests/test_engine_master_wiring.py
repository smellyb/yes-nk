"""Wave 5A 核心引擎与运行时总接线回归测试（test_engine_master_wiring）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

import numpy as np

import desktop_launcher
import main as main_mod
import yes_nk
from yes_nk import config as config_mod
from yes_nk import game_path
from yes_nk.compat import ocr_cpu_isa, real_pc_guard
from yes_nk.globals import Globals
from yes_nk.interaction.NikkeInteraction import NikkeInteraction
from yes_nk.tasks import (
    DailyTask as DailyMod,
    hang_watch,
    problem_report,
    recovery,
    run_history,
    run_report,
    scheduler,
    setup_check,
    weekly_ticks,
)
from yes_nk.tasks.AutoLoginTask import AutoLoginTask
from yes_nk.tasks.BaseNikkeTask import (
    BaseNikkeTask,
    BaseNikkeTriggerTask,
    TaskDisabledException,
    task_info_snapshot,
)
from yes_nk.tasks.takeover import PlayerSteppedIn
from yes_nk.utils import (
    click_jitter,
    desktop_clone,
    game_process,
    mouse_guard,
    player_call,
    run_notify,
    scheduled_start,
    wait_settings,
)
from yes_nk.utils.game_day import GAME_TZ


@dataclass
class _FakeHit:
    name: str
    x: float = 100.0
    y: float = 100.0
    width: float = 60.0
    height: float = 30.0
    confidence: float = 0.96


class _DummyCapture:
    width = 1920
    height = 1080

    def get_abs_cords(self, x: int, y: int) -> tuple[int, int]:
        return int(x), int(y)


class _DummyHwndWindow:
    def __init__(self) -> None:
        self.hwnd = 101
        self.top_hwnd = 101
        self.hwnds: list[tuple] = []
        self.visible_monitors: list[object] = []

    def is_foreground(self) -> bool:
        return True

    def get_top_window_cords(self, x: int, y: int) -> tuple[int, int]:
        return x, y


class EngineMasterWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        run_history.set_default_path(self.tmp / "task_run_history.json")
        run_report.set_storage_dir(self.tmp / "run_reports")
        problem_report.set_root(self.tmp / "problem_report")
        scheduler.set_default_store(scheduler.TaskScheduleStore(self.tmp / "task_schedule.json"))
        desktop_clone.mark_in_clone(None)
        scheduled_start.mark_run_pending(False)
        scheduled_start.launched_by_schedule = False
        scheduled_start.opened_at = None

    def tearDown(self) -> None:
        desktop_clone.mark_in_clone(None)
        scheduled_start.mark_run_pending(False)
        scheduled_start.launched_by_schedule = False
        scheduled_start.opened_at = None
        scheduler.set_default_store(None)
        problem_report.uninstall_log_ring()
        problem_report.set_root(None)
        run_report.set_storage_dir(None)
        run_history.set_default_path(None)
        self._tmp.cleanup()

    # --------------------------------------------------------- 1. __init__ & entrypoints

    def test_package_init_installs_guard_path_and_amx_cap(self) -> None:
        self.assertEqual(yes_nk.__version__, "0.1.0")
        self.assertTrue(real_pc_guard.installed())
        self.assertTrue(bool(os.environ.get(ocr_cpu_isa.ISA_ENV, "").strip()))
        # _ensure_system32_in_path is safe and idempotent
        yes_nk._ensure_system32_in_path()

    def test_main_flag_order_and_scheduled_silent_exit(self) -> None:
        order: list[str] = []

        def _rec(label: str, ret: object = None):
            def _fn(*_a, **_kw):
                order.append(label)
                return ret

            return _fn

        # Case 1: scheduled start with existing instance -> exits silently without show_existing()
        with (
            mock.patch.object(main_mod, "use_ascii_paths", side_effect=_rec("ascii")),
            mock.patch.object(main_mod, "quiet_pyside_source_scan", side_effect=_rec("quiet_qt", True)),
            mock.patch("yes_nk.compat.runtime_env.ensure_ok_runtime_on_path", side_effect=_rec("ok_path", True)),
            mock.patch("yes_nk.utils.window_1080p.enable_per_monitor_dpi_awareness", side_effect=_rec("dpi")),
            mock.patch("yes_nk.utils.desktop_clone.take_clone_flag", side_effect=_rec("take_clone", False)),
            mock.patch("yes_nk.utils.scheduled_start.take_flag", side_effect=_rec("take_sched", True)),
            mock.patch("yes_nk.compat.taskbar_icon.set_process_app_id", side_effect=_rec("app_id", True)),
            mock.patch("yes_nk.compat.elevate.relaunch_as_admin", side_effect=_rec("elevate", False)),
            mock.patch("yes_nk.compat.single_instance.acquire", side_effect=_rec("single", False)),
            mock.patch("yes_nk.compat.single_instance.show_existing", side_effect=_rec("show_existing")) as m_show,
        ):
            rc = main_mod.main(["--scheduled-start"])

        self.assertEqual(rc, 0)
        self.assertTrue(scheduled_start.launched_by_schedule)
        m_show.assert_not_called()
        self.assertEqual(
            order,
            ["ascii", "quiet_qt", "ok_path", "dpi", "take_clone", "take_sched", "app_id", "elevate", "single"],
        )

        # Case 2: non-scheduled start with existing instance -> brings existing window forward
        order.clear()
        with (
            mock.patch.object(main_mod, "use_ascii_paths", side_effect=_rec("ascii")),
            mock.patch.object(main_mod, "quiet_pyside_source_scan", side_effect=_rec("quiet_qt", True)),
            mock.patch("yes_nk.compat.runtime_env.ensure_ok_runtime_on_path", side_effect=_rec("ok_path", True)),
            mock.patch("yes_nk.utils.window_1080p.enable_per_monitor_dpi_awareness", side_effect=_rec("dpi")),
            mock.patch("yes_nk.utils.desktop_clone.take_clone_flag", side_effect=_rec("take_clone", False)),
            mock.patch("yes_nk.utils.scheduled_start.take_flag", side_effect=_rec("take_sched", False)),
            mock.patch("yes_nk.compat.taskbar_icon.set_process_app_id", side_effect=_rec("app_id", True)),
            mock.patch("yes_nk.compat.elevate.relaunch_as_admin", side_effect=_rec("elevate", False)),
            mock.patch("yes_nk.compat.single_instance.acquire", side_effect=_rec("single", False)),
            mock.patch("yes_nk.compat.single_instance.show_existing", side_effect=_rec("show_existing")) as m_show2,
        ):
            rc2 = main_mod.main([])

        self.assertEqual(rc2, 0)
        self.assertFalse(scheduled_start.launched_by_schedule)
        m_show2.assert_called_once()

    def test_desktop_launcher_prepares_env_and_font(self) -> None:
        calls: list[str] = []
        with (
            mock.patch("main.use_ascii_paths", side_effect=lambda: calls.append("ascii")),
            mock.patch("main.quiet_pyside_source_scan", side_effect=lambda: calls.append("quiet_qt")),
            mock.patch("yes_nk.utils.window_1080p.enable_per_monitor_dpi_awareness", side_effect=lambda: calls.append("dpi")),
            mock.patch("yes_nk.compat.taskbar_icon.set_process_app_id", side_effect=lambda: calls.append("app_id")),
            mock.patch("yes_nk.gui.quest_theme.apply_app_font", side_effect=lambda: calls.append("font")),
            mock.patch("yes_nk.gui.desktop_client.launch_desktop_client", return_value=0) as m_launch,
        ):
            rc = desktop_launcher.main(["--standalone-ui"])

        self.assertEqual(rc, 0)
        m_launch.assert_called_once()
        self.assertEqual(calls, ["ascii", "quiet_qt", "dpi", "app_id", "font"])

    # --------------------------------------------------------- 2. config, globals, game_path

    def test_config_compat_hooks_and_override_consumption(self) -> None:
        hook_res = config_mod.install_runtime_compat()
        expected_keys = {
            "wgc",
            "bitblt_gdi",
            "hdr_wgc",
            "ocr_memory",
            "ocr_threads",
            "ocr_atexit",
            "startup_speed",
            "wegame_guard",
            "clone_game_start",
            "start_watchdog",
            "main_window_geometry",
            "clone_display_cap",
            "quiet_scheduled_open",
        }
        self.assertTrue(expected_keys <= set(hook_res.keys()))

        self.assertAlmostEqual(config_mod.resolve_template_threshold(0.82), 0.82)
        self.assertAlmostEqual(config_mod.resolve_template_threshold(0.10, 0.7), 0.7)
        self.assertAlmostEqual(config_mod.resolve_template_threshold(1.5, 0.7), 0.7)
        self.assertAlmostEqual(config_mod.resolve_template_threshold(True, 0.7), 0.7)
        self.assertAlmostEqual(config_mod.resolve_template_threshold("bad", 0.7), 0.7)

        self.assertEqual(
            config_mod.resolve_capture_methods("WGC + BitBlt_RenderFull"),
            ["WGC", "BitBlt_RenderFull", "ForegroundBitBlt"],
        )
        self.assertEqual(
            config_mod.resolve_capture_methods("BitBlt_RenderFull"),
            ["BitBlt_RenderFull", "ForegroundBitBlt"],
        )
        self.assertEqual(
            config_mod.resolve_capture_methods("invalid_method"),
            ["WGC", "BitBlt_RenderFull", "ForegroundBitBlt"],
        )

        with mock.patch.object(wait_settings, "get", return_value=240):
            self.assertEqual(config_mod.resolve_start_timeout(120), 240)
        with mock.patch.object(wait_settings, "get", side_effect=RuntimeError("io")):
            self.assertEqual(config_mod.resolve_start_timeout(120), 120)

    def test_globals_on_show_main_window_wires_all_subsystems(self) -> None:
        g = Globals()
        win = object()
        with (
            mock.patch("yes_nk.gui.quest_theme.apply_app_font") as m_font,
            mock.patch("yes_nk.tasks.problem_report.install_log_ring") as m_ring,
            mock.patch("yes_nk.tasks.run_history.install_run_history_recorder") as m_hist,
            mock.patch("yes_nk.tasks.takeover.install_takeover_monitor") as m_take,
            mock.patch("yes_nk.utils.game_sound.restore_left_over") as m_sound,
            mock.patch("yes_nk.gui.shell.install_shell", return_value="shell-ok") as m_shell,
            mock.patch("yes_nk.compat.taskbar_icon.apply_to_main_window") as m_icon,
        ):
            res = g.on_show_main_window(win)

        self.assertEqual(res, "shell-ok")
        m_font.assert_called_once()
        m_ring.assert_called_once()
        m_hist.assert_called_once()
        m_take.assert_called_once()
        m_sound.assert_called_once()
        m_shell.assert_called_once_with(win)
        m_icon.assert_called_once_with(win)

    def test_game_path_guards_value_error_on_corrupted_registry_nul(self) -> None:
        class _FakeWinReg:
            HKEY_CURRENT_USER = 1
            HKEY_LOCAL_MACHINE = 2
            HKEY_CLASSES_ROOT = 3

            def OpenKey(self, *_args):
                raise ValueError("embedded null character")

        with mock.patch.dict(sys.modules, {"winreg": _FakeWinReg()}):
            self.assertEqual(game_path._registry_candidates(), [])
            self.assertEqual(game_path._wegame_registry_candidates(), [])

    # --------------------------------------------------------- 3. NikkeInteraction + mouse_guard

    def test_nikke_interaction_wraps_mouse_guard_tool_pressing(self) -> None:
        hw = _DummyHwndWindow()
        inter = NikkeInteraction(capture=_DummyCapture(), hwnd_window=hw)
        inter.post = lambda *_a, **_kw: None  # type: ignore[method-assign]

        pressing_events: list[bool] = []
        borrow_events: list[str] = []

        with (
            mock.patch.object(mouse_guard, "tool_pressing", side_effect=lambda on: pressing_events.append(bool(on))),
            mock.patch.object(mouse_guard, "borrow_start", side_effect=lambda: borrow_events.append("start")),
            mock.patch.object(mouse_guard, "borrow_stop", side_effect=lambda: borrow_events.append("stop")),
            mock.patch("yes_nk.interaction.NikkeInteraction.GetCursorPos", return_value=(10, 20)),
            mock.patch("yes_nk.interaction.NikkeInteraction.SetCursorPos"),
            mock.patch("yes_nk.interaction.NikkeInteraction.time.sleep"),
        ):
            inter.click(500, 400, move_back=False)
            self.assertEqual(pressing_events[:2], [True, False])

            pressing_events.clear()
            inter.post_swipe(100, 100, 200, 100, steps=2)
            self.assertEqual(pressing_events[:2], [True, False])

            # Exception inside click still releases tool_pressing(False)
            pressing_events.clear()
            with mock.patch("yes_nk.interaction.NikkeInteraction.SetCursorPos", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    inter.click(500, 400)
            self.assertEqual(pressing_events, [True, False])

            # send_foreground_esc -> send_seize_key brackets both tool_pressing and borrow
            pressing_events.clear()
            borrow_events.clear()
            with mock.patch.object(inter, "_live_game_hwnds", return_value=(0, 0, 0)):
                inter.send_foreground_esc()
            self.assertEqual(pressing_events.count(True), pressing_events.count(False))
            self.assertGreaterEqual(pressing_events.count(True), 2)
            self.assertEqual(borrow_events.count("start"), borrow_events.count("stop"))
            self.assertGreaterEqual(borrow_events.count("start"), 2)

    # --------------------------------------------------------- 4. BaseNikkeTask guarded run & helpers

    def test_base_task_standalone_guarded_run_failure_reason_and_recovery_order(self) -> None:
        order: list[str] = []
        watch_seen: list[bool] = []

        class _FailingStandaloneTask(BaseNikkeTask):
            recover_home_on_failure = True

            def __init__(self) -> None:
                super().__init__()
                self.name = "独立失败测试任务"

            def run(self) -> bool:
                watch_seen.append(self._frozen_watch is not None)
                self._why = "入口按钮未响应"
                return False

        t = _FailingStandaloneTask()
        with (
            mock.patch.object(
                problem_report,
                "note_problem",
                side_effect=lambda *a, **kw: order.append(f"problem:{a[1]}:{a[2]}"),
            ),
            mock.patch.object(
                recovery,
                "recover_to_home",
                side_effect=lambda _task: (order.append("recover"), True)[1],
            ),
        ):
            ok = t.run()

        self.assertFalse(ok)
        self.assertEqual(watch_seen, [True])
        self.assertIsNone(t._frozen_watch)  # cleaned up after run
        self.assertIn("入口按钮未响应", str(t.info_snapshot().get("当前阶段", "")))
        self.assertEqual(len(order), 2)
        self.assertTrue(order[0].startswith("problem:fail:"))
        self.assertEqual(order[1], "recover")

    def test_base_task_info_snapshot_thread_safety_and_helpers(self) -> None:
        class _HelperTask(BaseNikkeTask):
            def __init__(self) -> None:
                super().__init__()
                self.name = "辅助测试任务"
                self.logged: list[tuple[str, bool]] = []

            def log_info(self, message: str, notify: bool = False) -> None:
                self.logged.append((str(message), bool(notify)))

            def run(self) -> bool:
                return True

        task = _HelperTask()
        task.done_already("今日已领过")
        self.assertEqual(task.done_already_note, "今日已领过")
        task.log_completion("任务完成提示")
        self.assertEqual(task.logged[-1], ("任务完成提示", True))

        # Thread-safe concurrent info_set and info_snapshot
        errors: list[Exception] = []

        def writer() -> None:
            try:
                for i in range(100):
                    task.info_set(f"k{i % 10}", i)
            except Exception as exc:
                errors.append(exc)

        def reader() -> None:
            try:
                for _ in range(100):
                    snap = task_info_snapshot(task)
                    _ = list(snap.items())
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=5.0)
        self.assertEqual(errors, [])

        # BaseNikkeTriggerTask has full fallback attributes
        trig = BaseNikkeTriggerTask()
        self.assertIsInstance(trig.config_description, dict)
        self.assertIsInstance(trig.config_type, dict)
        self.assertIsInstance(trig.info_snapshot(), dict)

        # hang_watch.note_ocr incremented by BaseNikkeTask.ocr
        before_reads = hang_watch.ocr_reads()
        with mock.patch("ok.BaseTask.ocr", return_value=[]):
            task.ocr(frame=None)
        self.assertGreaterEqual(hang_watch.ocr_reads(), before_reads + 1)

        # PlayerSteppedIn raised from sleep when not paused
        task.player_stepped_in = True
        with mock.patch("ok.BaseTask.sleep", return_value=None):
            with self.assertRaises(PlayerSteppedIn):
                task.sleep(0.01)

    def test_base_task_click_jitter_disabled_vs_enabled(self) -> None:
        clicks: list[tuple[float, float]] = []

        class _ClickTask(BaseNikkeTask):
            def run(self) -> bool:
                return True

        task = _ClickTask()
        with (
            mock.patch.object(mouse_guard, "hooked", return_value=False),
            mock.patch.object(click_jitter, "enabled", return_value=False),
            mock.patch("ok.BaseTask.click_relative", side_effect=lambda x, y, *a, **kw: clicks.append((x, y))),
        ):
            task.click_relative(0.5, 0.5)
        self.assertEqual(clicks, [(0.5, 0.5)])

        clicks.clear()
        with (
            mock.patch.object(mouse_guard, "hooked", return_value=False),
            mock.patch.object(click_jitter, "enabled", return_value=True),
            mock.patch.object(click_jitter, "delay_before", return_value=0.0),
            mock.patch.object(click_jitter, "offset_point", return_value=(964.0, 543.0)),
            mock.patch("ok.BaseTask.click_relative", side_effect=lambda x, y, *a, **kw: clicks.append((x, y))),
        ):
            task.click_relative(0.5, 0.5)
        self.assertNotEqual(clicks[0], (0.5, 0.5))

    # --------------------------------------------------------- 5. DailyTask master lifecycle

    def test_daily_task_stop_propagation_done_already_skip_and_notifications(self) -> None:
        notification_flags: list[bool] = []
        stop_raised: list[bool] = []

        class _DoneAlreadyMail(BaseNikkeTask):
            def run(self) -> bool:
                self.done_already("邮箱已清空")
                self.log_completion("邮箱完成")
                return True

        class _StoppingFriend(BaseNikkeTask):
            def run(self) -> bool:
                # Simulate user stopping DailyTask while child is sleeping
                self._parent_task.disable()
                try:
                    self.sleep(0.05)
                except TaskDisabledException:
                    stop_raised.append(True)
                    raise
                return True

        class _Harness(DailyMod.DailyTask):
            def __init__(self) -> None:
                super().__init__()
                for key, _cat, _def, _cls in DailyMod.ALL_PIPELINE_SPECS:
                    self.config[key] = key in ("邮箱一键领取", "好友友情点互赠", "前哨基地收菜与一举歼灭")

            def ensure_in_lobby(self) -> bool:
                return True

            def _build_subtask(self, task_cls):
                if task_cls is DailyMod.MailTask:
                    sub = _DoneAlreadyMail()
                    sub.log_info = lambda msg, notify=False: notification_flags.append(bool(notify))  # type: ignore[method-assign]
                    return sub
                if task_cls is DailyMod.FriendPointTask:
                    return _StoppingFriend()
                sub = task_cls()
                sub.run = lambda: True  # type: ignore[method-assign]
                return sub

        daily = _Harness()
        summary = daily.run()

        # 1. done_already -> SKIP in run_report (NOT DONE, NOT recorded done_today in run_history)
        latest = run_report.latest()
        assert latest is not None
        mail_row = next(r for r in latest["rows"] if r["key"] == "邮箱一键领取")
        self.assertEqual(mail_row["state"], run_report.SKIP)
        self.assertEqual(mail_row["note"], "邮箱已清空")
        self.assertFalse(run_history.default_store().done_today("邮箱一键领取"))
        # 2. task_notifications suppressed child completion popup
        self.assertEqual(notification_flags, [False])
        # 3. Parent stop propagated to active subtask & interrupted sleep immediately
        self.assertEqual(stop_raised, [True])
        self.assertEqual(summary["好友友情点互赠"], "stopped")
        self.assertNotIn("前哨基地收菜与一举歼灭", summary)
        # 4. Real-time info_set populated
        snap = daily.info_snapshot()
        self.assertEqual(snap.get("状态"), "手动停止")
        self.assertIn("邮箱一键领取", str(snap.get("跳过", "")))
        self.assertIn("/", str(snap.get("任务进度", "")))

    def test_daily_task_scheduler_backoff_weekly_ticks_and_setup_abort(self) -> None:
        # 1. Setup check abort -> ENDED_SETUP
        daily_setup = DailyMod.DailyTask()
        with mock.patch.object(setup_check, "accounts_stop", return_value="账号清单损坏"):
            summary_setup = daily_setup.run()
        self.assertEqual(summary_setup, {})
        latest_setup = run_report.latest()
        assert latest_setup is not None
        self.assertEqual(latest_setup["ended"], run_report.ENDED_SETUP)

        # 2. Scheduler backoff skip in incomplete mode + weekly_ticks mark_done
        scheduler.default_store().delay_after_run("邮箱一键领取", ok=False)
        ran_keys: list[str] = []

        class _WeeklyHarness(DailyMod.DailyTask):
            def __init__(self) -> None:
                super().__init__()
                for key, _cat, _def, _cls in DailyMod.ALL_PIPELINE_SPECS:
                    self.config[key] = key in ("邮箱一键领取", "协同作战自动匹配")

            def ensure_in_lobby(self) -> bool:
                return True

            def _build_subtask(self, task_cls):
                sub = BaseNikkeTask()
                sub.name = task_cls.__name__
                sub.run = lambda: (ran_keys.append(task_cls.__name__), True)[1]  # type: ignore[method-assign]
                return sub

        daily = _WeeklyHarness()
        daily.request_run_mode(DailyMod.RUN_MODE_INCOMPLETE, by_player=False)
        with mock.patch.object(weekly_ticks, "mark_done") as m_weekly_done:
            summary = daily.run()

        self.assertEqual(summary["邮箱一键领取"], "skipped")
        self.assertEqual(summary["协同作战自动匹配"], "ok")
        self.assertEqual(ran_keys, ["CoopOperationTask"])
        m_weekly_done.assert_called_once()
        latest = run_report.latest()
        assert latest is not None
        mail_row = next(r for r in latest["rows"] if r["key"] == "邮箱一键领取")
        self.assertEqual(mail_row["state"], run_report.SKIP)
        self.assertIn("上次失败", mail_row["note"])

    def test_daily_task_post_actions_and_clone_shutdown_guard(self) -> None:
        class _CleanDaily(DailyMod.DailyTask):
            def __init__(self) -> None:
                super().__init__()
                for key, _cat, _def, _cls in DailyMod.ALL_PIPELINE_SPECS:
                    self.config[key] = key == "邮箱一键领取"

            def ensure_in_lobby(self) -> bool:
                return True

            def _build_subtask(self, task_cls):
                sub = BaseNikkeTask()
                sub.run = lambda: True  # type: ignore[method-assign]
                return sub

        # Inside clone: shutdown MUST NOT fire, close_game fires, end_from_inside planned
        desktop_clone.mark_in_clone(True)
        d = _CleanDaily()
        d.config[DailyMod.CLOSE_GAME_KEY] = True
        d.config[DailyMod.AUTO_SHUTDOWN_KEY] = True
        d.config[DailyMod.CLOSE_CLONE_KEY] = False

        with (
            mock.patch.object(game_process, "close_game", return_value=True) as m_close,
            mock.patch.object(DailyMod, "_schedule_system_shutdown", return_value=True) as m_shut,
        ):
            summary = d.run()

        self.assertEqual(summary["邮箱一键领取"], "ok")
        m_close.assert_called_once()
        m_shut.assert_not_called()
        latest = run_report.latest()
        assert latest is not None
        self.assertIn("不会自动关机", latest["notice"])

        # Outside clone: shutdown executes when explicitly enabled
        desktop_clone.mark_in_clone(False)
        d2 = _CleanDaily()
        d2.config[DailyMod.AUTO_SHUTDOWN_KEY] = True
        with mock.patch.object(DailyMod, "_schedule_system_shutdown", return_value=True) as m_shut2:
            d2.run()
        m_shut2.assert_called_once_with(DailyMod.SHUTDOWN_COUNTDOWN_SECONDS)

    # --------------------------------------------------------- 6. AutoLoginTask maintenance & player_call

    def test_auto_login_maintenance_notice_and_player_call(self) -> None:
        # 1. Maintenance notice in active window -> run_notify.after_problem + abort immediately
        login = AutoLoginTask()
        login.sleep = lambda _s: None  # type: ignore[method-assign]
        login.in_lobby = lambda _f=None: False  # type: ignore[method-assign]
        login.capture_frame = lambda: None  # type: ignore[method-assign]

        notice_text = "点击开始 停机维护公告 2026年12月16日 上午8:00 ~ 12:00 v1.2.3"
        login.ocr_in_roi = lambda box, match=None, name="": (  # type: ignore[method-assign]
            [_FakeHit(notice_text)] if name == "login_maintenance_notice" else []
        )

        active_now = datetime(2026, 12, 16, 10, 0, tzinfo=GAME_TZ)
        notified: list[tuple[str, bool]] = []
        with (
            mock.patch.object(
                run_notify,
                "after_problem",
                side_effect=lambda msg, maintenance=False: notified.append((msg, maintenance)) or True,
            ),
            mock.patch.object(
                login,
                "_check_maintenance_notice",
                wraps=lambda: AutoLoginTask._check_maintenance_notice(login, now=active_now),
            ),
        ):
            ok = login.run()

        self.assertFalse(ok)
        self.assertIn("维护", login._why)
        self.assertEqual(len(notified), 1)
        self.assertTrue(notified[0][1])

        # 2. Prolonged customer center / WeGame stall triggers player_call.call
        login2 = AutoLoginTask()
        login2.sleep = lambda _s: None  # type: ignore[method-assign]
        login2._wait_step = lambda _m=1.0: None  # type: ignore[method-assign]
        login2.in_lobby = lambda _f=None: False  # type: ignore[method-assign]
        login2.ensure_in_lobby = lambda: False  # type: ignore[method-assign]
        login2.capture_frame = lambda: None  # type: ignore[method-assign]
        login2.config["清理每日签到与限时礼包弹窗"] = False
        login2.ocr_in_roi = lambda box, match=None, name="": (  # type: ignore[method-assign]
            [_FakeHit("客户中心")] if name == "login_customer_center" else []
        )

        called_msgs: list[str] = []
        with (
            mock.patch.object(wait_settings, "get", side_effect=lambda s: 2 if s is wait_settings.LOGIN_GIVE_UP else 300),
            mock.patch.object(player_call, "call", side_effect=lambda _t, msg: called_msgs.append(msg)),
        ):
            ok2 = login2.run()

        self.assertFalse(ok2)
        self.assertEqual(len(called_msgs), 1)
        self.assertIn("客户中心", called_msgs[0])


if __name__ == "__main__":
    unittest.main()
