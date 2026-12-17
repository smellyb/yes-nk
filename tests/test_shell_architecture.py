"""YES-NK 单进程 Shell 注入与桌面分身闭环架构单元测试。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

import desktop_launcher
from yes_nk.config import config
from yes_nk.globals import Globals
from yes_nk.gui.controller import DesktopLauncherState
from yes_nk.gui.shell import actions, autorun, clone_flow, data
from yes_nk.tasks import DailyTask as DailyTaskMod
from yes_nk.tasks import run_history, run_report, scheduler
from yes_nk.utils import desktop_clone as clone


class _FakeHit:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeTask:
    def __init__(self, name: str, config_dict: dict | None = None) -> None:
        self.name = name
        self.config = dict(config_dict or {})
        self.enabled = False
        self.paused = False
        self.start_time = 1000.0
        self.current_subtask_name = ""
        self.requested_modes: list[str] = []

    def request_run_mode(self, mode: str) -> None:
        self.requested_modes.append(mode)

    def enable(self) -> None:
        self.enabled = True

    def disable(self) -> None:
        self.enabled = False

    def pause(self) -> None:
        self.paused = True

    def unpause(self) -> None:
        self.paused = False


class _FakeStartController:
    def __init__(self, executor: _FakeExecutor) -> None:
        self._executor = executor
        self.started_tasks: list[_FakeTask] = []

    def start(self, task: _FakeTask) -> None:
        task.enable()
        self.started_tasks.append(task)
        self._executor.current_task = task


class _FakeExecutor:
    def __init__(self, onetime: list[_FakeTask], triggers: list[_FakeTask] | None = None) -> None:
        self.onetime_tasks = list(onetime)
        self.trigger_tasks = list(triggers or [])
        self.current_task: _FakeTask | None = None


class _FakeApp:
    def __init__(self, executor: _FakeExecutor) -> None:
        self.start_controller = _FakeStartController(executor)


class _FakeCapture:
    def __init__(self, connected: bool = True, width: int = 1920, height: int = 1080) -> None:
        self._connected = connected
        self.width = width
        self.height = height

    def connected(self) -> bool:
        return self._connected


class _FakeHwndWindow:
    def __init__(self, hwnd: int = 12345, width: int = 1920, height: int = 1080) -> None:
        self.hwnd = hwnd
        self.width = width
        self.height = height


class _FakeDeviceManager:
    def __init__(self, connected: bool = True, width: int = 1920, height: int = 1080) -> None:
        self.capture_method = _FakeCapture(connected, width, height)
        self.hwnd_window = _FakeHwndWindow(12345 if connected else 0, width, height)


class _FakeOg:
    def __init__(self, onetime: list[_FakeTask], triggers: list[_FakeTask] | None = None) -> None:
        self.executor = _FakeExecutor(onetime, triggers)
        self.app = _FakeApp(self.executor)
        self.device_manager = _FakeDeviceManager(connected=True)


class ShellArchitectureTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        run_history.set_default_path(self.tmp_path / "task_run_history.json")
        run_report.set_storage_dir(self.tmp_path)
        scheduler.set_default_store(scheduler.TaskScheduleStore(self.tmp_path / "task_schedule.json"))
        data.set_og_override(None)
        actions.clear_started_callbacks()
        clone.mark_in_clone(None)

    def tearDown(self) -> None:
        autorun.cancel_autorun()
        actions.clear_started_callbacks()
        data.set_og_override(None)
        clone.mark_in_clone(None)
        run_history.set_default_path(None)
        run_report.set_storage_dir(None)
        scheduler.set_default_store(None)
        self._tmp.cleanup()

    def test_config_registers_my_app_and_globals_hook(self) -> None:
        self.assertEqual(config.get("my_app"), ["yes_nk.globals", "Globals"])

        bound: list[object] = []

        class _FakeExitEvent:
            def bind_stop(self, obj: object) -> None:
                bound.append(obj)

        g = Globals(_FakeExitEvent())
        self.assertEqual(bound, [g])

        fake_window = object()
        with mock.patch("yes_nk.gui.shell.install.install_shell", return_value="SHELL_OK") as m_install, \
             mock.patch("yes_nk.compat.taskbar_icon.apply_to_main_window", return_value=True) as m_taskbar:
            res = g.on_show_main_window(fake_window)
        self.assertEqual(res, "SHELL_OK")
        m_install.assert_called_once_with(fake_window)
        m_taskbar.assert_called_once_with(fake_window)

        from yes_nk.compat import taskbar_icon

        # 进程内无 QApplication 上下文时（例如本文件单独运行）必须安全早退，
        # 不能在构造 QIcon 时触发 Qt 原生 fail-fast 崩溃。
        self.assertFalse(taskbar_icon.apply_to_main_window(object()))

    def test_run_history_game_day_boundary_and_mtime_refresh(self) -> None:
        # 2026-11-23 03:59:00+08:00 属于前一个游戏日 2026-11-22（04:00 UTC+8 = 05:00 UTC+9 切日）
        before_reset = datetime(2026, 11, 23, 3, 59, 0, tzinfo=run_history.GAME_TZ).timestamp()
        # 2026-11-23 04:00:00+08:00 属于新游戏日 2026-11-23
        at_reset = datetime(2026, 11, 23, 4, 0, 0, tzinfo=run_history.GAME_TZ).timestamp()

        self.assertEqual(run_history.game_day_key(before_reset), "2026-11-22")
        self.assertEqual(run_history.game_day_key(at_reset), "2026-11-23")
        self.assertLess(run_history.day_start_ts(before_reset), run_history.day_start_ts(at_reset))

        hist_file = self.tmp_path / "shared_history.json"
        store_outside = run_history.RunHistoryStore(hist_file)
        store_in_clone = run_history.RunHistoryStore(hist_file)

        self.assertFalse(store_outside.done_today("邮箱一键领取", now=at_reset))
        store_in_clone.record("邮箱一键领取", ok=True, finished=at_reset + 10, duration=1.5)

        # 主桌面旧实例通过 mtime 检测自动刷新跨进程写入
        self.assertTrue(store_outside.done_today("邮箱一键领取", now=at_reset + 20))
        self.assertFalse(store_outside.done_today("邮箱一键领取", now=at_reset + 86400))
        self.assertTrue(store_outside.done_this_week("邮箱一键领取", now=at_reset + 20))

    def test_run_report_lifecycle_and_today_entries(self) -> None:
        rep = run_report.begin(
            "全量日常一条龙",
            "all",
            [("邮箱一键领取", "邮箱一键领取"), ("好友友情点互赠", "好友友情点互赠")],
        )
        self.assertEqual(rep["label"], "全量日常一条龙")
        self.assertIsNotNone(run_report.active())

        run_report.row_started("邮箱一键领取")
        active = run_report.active()
        assert active is not None
        self.assertEqual(active["current"], "邮箱一键领取")
        self.assertEqual(active["rows"][0]["state"], run_report.RUN)

        run_report.row_ended("邮箱一键领取", run_report.DONE, "领取 3 封")
        run_report.row_ended("好友友情点互赠", run_report.SKIP, "今日已完成")
        finished = run_report.finish(run_report.ENDED_DONE)

        self.assertIsNotNone(finished)
        self.assertIsNone(run_report.active())
        latest = run_report.latest()
        assert latest is not None
        self.assertEqual(latest["ended"], run_report.ENDED_DONE)

        entries = run_report.today_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["key"], "邮箱一键领取")
        self.assertEqual(entries[0]["state"], run_report.DONE)
        self.assertEqual(entries[0]["note"], "领取 3 封")

    def test_daily_task_incomplete_mode_skips_done_today(self) -> None:
        # 预先标记「邮箱一键领取」今日已完成
        run_history.default_store().record("邮箱一键领取", ok=True)

        class _MinimalDailyHarness(DailyTaskMod.DailyTask):
            def __init__(self) -> None:
                super().__init__()
                for key, _cat, _def, _cls in DailyTaskMod.ALL_PIPELINE_SPECS:
                    self.config[key] = key in (
                        "邮箱一键领取",
                        "好友友情点互赠",
                    )
                self.ran: list[str] = []

            def ensure_in_lobby(self) -> bool:
                return True

            def _build_subtask(self, task_cls):
                outer = self

                class _FakeSub(task_cls):
                    def run(self_inner) -> bool:
                        outer.ran.append(self_inner.name)
                        return True

                return _FakeSub()

        harness = _MinimalDailyHarness()
        harness.request_run_mode("incomplete")
        summary = harness.run()

        self.assertEqual(summary["邮箱一键领取"], "skipped")
        self.assertEqual(summary["好友友情点互赠"], "ok")
        self.assertEqual(harness.ran, ["好友友情点互赠"])

        latest = run_report.latest()
        assert latest is not None
        self.assertEqual(latest["mode"], "incomplete")
        mail_row = next(r for r in latest["rows"] if r["key"] == "邮箱一键领取")
        self.assertEqual(mail_row["state"], run_report.SKIP)
        self.assertEqual(mail_row["note"], "今日已完成")
        self.assertTrue(run_history.default_store().done_today("好友友情点互赠"))

    def test_shell_data_and_actions_local_lifecycle(self) -> None:
        daily = _FakeTask(data.DAILY_TASK_NAME, {"邮箱一键领取": True, "好友友情点互赠": True})
        trigger = _FakeTask("突发弹窗与断线重连守护")
        fake_og = _FakeOg([daily], [trigger])
        data.set_og_override(fake_og)

        # 触发任务自身被 executor 临时设为 current_task 时，不算作 busy
        fake_og.executor.current_task = trigger
        self.assertFalse(data.busy())
        fake_og.executor.current_task = None

        conn = data.game_connection_status()
        self.assertTrue(conn["connected"])
        self.assertEqual(conn["resolution"], "1920×1080")

        started_events: list[str] = []
        actions.on_started(lambda: started_events.append("started"))

        ok, msg = actions.start(
            daily,
            run_mode="incomplete",
            toggles={"邮箱一键领取": False, "好友友情点互赠": True},
        )
        self.assertTrue(ok, msg)
        self.assertEqual(started_events, ["started"])
        self.assertFalse(daily.config["邮箱一键领取"])
        self.assertTrue(daily.config["好友友情点互赠"])
        self.assertEqual(daily.requested_modes, ["incomplete"])
        self.assertTrue(data.busy())

        # 运行中互斥保护
        ok2, _msg2 = actions.start(daily)
        self.assertFalse(ok2)

        # 暂停与继续
        ok_p, _ = actions.toggle_pause()
        self.assertTrue(ok_p)
        self.assertTrue(daily.paused)
        ok_r, _ = actions.toggle_pause()
        self.assertTrue(ok_r)
        self.assertFalse(daily.paused)

        # 停止
        ok_s, _ = actions.stop()
        self.assertTrue(ok_s)
        self.assertFalse(daily.enabled)

    def test_clone_flow_end_to_end_ipc_loop(self) -> None:
        daily = _FakeTask(data.DAILY_TASK_NAME, {"邮箱一键领取": True})
        fake_og = _FakeOg([daily])
        data.set_og_override(fake_og)

        job_file = self.tmp_path / "pending-run.json"
        status_file = self.tmp_path / "clone-status.json"
        ctrl_file = self.tmp_path / "clone-control.txt"

        with (
            mock.patch.object(clone, "JOB_FILE", job_file),
            mock.patch.object(clone, "STATUS_FILE", status_file),
            mock.patch.object(clone, "CONTROL_FILE", ctrl_file),
            mock.patch.object(clone, "tool_running_in_clone", return_value=True),
        ):
            # 1. 主桌面投递任务到分身
            clone.mark_in_clone(False)
            handed = clone_flow.hand_to_clone(daily, run_mode="incomplete")
            self.assertTrue(handed)
            self.assertTrue(job_file.exists())

            # 2. 分身内接单启动并发布实时状态
            clone.mark_in_clone(True)
            polled_ok, _ = clone_flow.poll_pending_job()
            self.assertTrue(polled_ok)
            self.assertFalse(job_file.exists())
            self.assertEqual(daily.requested_modes, ["incomplete"])

            daily.current_subtask_name = "邮箱一键领取"
            run_report.begin(data.DAILY_TASK_NAME, "incomplete", [("邮箱一键领取", "邮箱一键领取")])
            run_report.row_started("邮箱一键领取")
            clone_flow.publish_status()
            self.assertTrue(status_file.exists())

            # 3. 主桌面读取分身状态与报表，并发送暂停/停止指令（模拟另一进程：本地无运行任务与本地活动报表）
            clone.mark_in_clone(False)
            fake_og.executor.current_task = None
            remote = clone_flow.remote_task()
            self.assertIsNotNone(remote)
            assert remote is not None
            self.assertEqual(remote.name, data.DAILY_TASK_NAME)
            self.assertEqual(remote.stage, "邮箱一键领取")

            with mock.patch.object(run_report, "active", return_value=None):
                rep, task_proxy = clone_flow.active_run()
            self.assertIsNotNone(rep)
            self.assertTrue(getattr(task_proxy, "remote", False))

            # 主桌面点击暂停 -> 写入 clone-control.txt
            ok_p, _ = actions.toggle_pause()
            self.assertTrue(ok_p)

            # 分身内消费 pause 并回写状态
            clone.mark_in_clone(True)
            fake_og.executor.current_task = daily
            clone_flow.publish_status()
            self.assertTrue(daily.paused)

            # 主桌面点击停止 -> 写入 clone-control.txt -> 分身内停止
            clone.mark_in_clone(False)
            fake_og.executor.current_task = None
            ok_stop, _ = actions.stop()
            self.assertTrue(ok_stop)

            clone.mark_in_clone(True)
            fake_og.executor.current_task = daily
            cmd_applied = clone_flow.apply_control()
            self.assertEqual(cmd_applied, "stop")
            self.assertFalse(daily.enabled)
            run_report.finish(run_report.ENDED_STOPPED)

    def test_autorun_routing_and_guards(self) -> None:
        daily = _FakeTask(data.DAILY_TASK_NAME)
        fake_og = _FakeOg([daily])
        data.set_og_override(fake_og)

        st = DesktopLauncherState(
            autorun_enabled=False,
            autorun_in_clone=False,
            daily_toggles={"邮箱一键领取": True},
        )
        self.assertEqual(autorun.should_start(st, in_clone=True), "in_clone")
        self.assertEqual(autorun.should_start(st, in_clone=False), "off")

        st.autorun_enabled = True
        clone.mark_in_clone(False)
        self.assertIsNone(autorun.should_start(st, in_clone=False))

        class _Ctrl:
            def __init__(self, state: DesktopLauncherState) -> None:
                self.state = state

        # 分身路由
        st.autorun_in_clone = True
        with (
            mock.patch.object(clone_flow, "available", return_value=True),
            mock.patch.object(
                clone_flow,
                "open_clone_for_task",
                return_value=(True, "opened"),
            ) as m_open,
        ):
            ok, _ = autorun.trigger_autorun(_Ctrl(st))
        self.assertTrue(ok)
        m_open.assert_called_once_with(
            data.DAILY_TASK_NAME,
            run_mode="incomplete",
            move_uri=None,
        )

        # 本地路由
        st.autorun_in_clone = False
        ok_local, _ = autorun.trigger_autorun(_Ctrl(st))
        self.assertTrue(ok_local)
        self.assertEqual(daily.requested_modes[-1], "incomplete")

        # 今日全部完成后不再重复触发
        run_history.default_store().record("邮箱一键领取", ok=True)
        fake_og.executor.current_task = None
        self.assertEqual(autorun.should_start(st, in_clone=False), "nothing_left_today")

    def test_desktop_launcher_single_process_routing(self) -> None:
        fake_ok_mod = types.ModuleType("ok")

        with (
            mock.patch.dict(sys.modules, {"ok": fake_ok_mod}),
            mock.patch("main.main", return_value=0) as m_main,
            mock.patch("yes_nk.gui.desktop_client.launch_desktop_client", return_value=0) as m_ui,
        ):
            # 1. 有 ok-script 时默认直接单进程拉起 main.main
            rc1 = desktop_launcher.main([])
            self.assertEqual(rc1, 0)
            m_main.assert_called_once_with([])
            m_ui.assert_not_called()

            # 2. --standalone-ui 显式预览独立窗体
            m_main.reset_mock()
            rc2 = desktop_launcher.main(["--standalone-ui"])
            self.assertEqual(rc2, 0)
            m_ui.assert_called_once()
            m_main.assert_not_called()

            # 3. 兼容旧 --ok-core 参数
            m_ui.reset_mock()
            rc3 = desktop_launcher.main(["--ok-core", "--debug"])
            self.assertEqual(rc3, 0)
            m_main.assert_called_once_with(["--debug"])

        # 4. 无 ok-script 时回退 launch_desktop_client
        with (
            mock.patch.object(desktop_launcher, "_has_ok_runtime", return_value=False),
            mock.patch("yes_nk.gui.desktop_client.launch_desktop_client", return_value=0) as m_ui_fallback,
        ):
            rc4 = desktop_launcher.main([])
            self.assertEqual(rc4, 0)
            m_ui_fallback.assert_called_once()


if __name__ == "__main__":
    unittest.main()
