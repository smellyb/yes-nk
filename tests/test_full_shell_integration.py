"""YES-NK 模块化全量 Shell 集成测试（9 大页面 / 导航历史 / 主题 / 分身闭环 / 崩溃恢复）。"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from yes_nk.gui import controller, quest_theme, theme
from yes_nk.gui.desktop_client import create_shell_host
from yes_nk.gui.shell import actions, autorun, clone_flow, data, motion, schedule_ui
from yes_nk.gui.shell.install import LaterPages
from yes_nk.gui.shell.sidebar import Sidebar
from yes_nk.tasks import problem_report, run_alive, run_history, run_report
from yes_nk.utils import desktop_clone as clone
from yes_nk.utils import player_call, scheduled_start
from yes_nk.utils import test_run

EXPECTED_KEYS = {
    "home",
    "tasks",
    "report",
    "guide",
    "problem",
    "clone",
    "debug",
    "settings",
    "about",
}


class _FakeTask:
    def __init__(self, name: str, config: dict | None = None) -> None:
        self.name = name
        self.config = dict(config or {})
        self.enabled = False
        self.paused = False
        self.start_time = 1000.0
        self.current_subtask_name = ""
        self.info: dict[str, object] = {}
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
    def __init__(self, executor: "_FakeExecutor") -> None:
        self._executor = executor

    def start(self, task: _FakeTask) -> None:
        task.enable()
        self._executor.current_task = task


class _FakeExecutor:
    def __init__(self, onetime: list[_FakeTask], triggers: list[_FakeTask] | None = None) -> None:
        self.onetime_tasks = list(onetime)
        self.trigger_tasks = list(triggers or [])
        self.current_task: _FakeTask | None = None
        self._frame = None
        self._last_frame_time = 0.0


class _FakeApp:
    def __init__(self, executor: _FakeExecutor) -> None:
        self.start_controller = _FakeStartController(executor)


class _FakeOg:
    def __init__(self, onetime: list[_FakeTask]) -> None:
        self.executor = _FakeExecutor(onetime)
        self.app = _FakeApp(self.executor)
        self.device_manager = None


class FullShellIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        quest_theme.apply_app_font("zh_CN")

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.hosts: list[object] = []
        run_history.set_default_path(self.tmp / "task_run_history.json")
        run_report.set_storage_dir(self.tmp)
        problem_report.set_root(self.tmp / "problem_report")
        theme.set_theme("light")
        data.set_og_override(None)
        actions.clear_started_callbacks()
        autorun.cancel_autorun()
        schedule_ui.stop_watch()
        clone.mark_in_clone(None)
        scheduled_start.mark_run_pending(False)
        clone_flow._notices.clear()
        clone_flow._notice_watch.update({"timer": None, "since": None})
        clone_flow._last_live.update({"running": False, "frame": None, "own_at": 0.0})
        from yes_nk.gui.shell import player_call_card

        player_call_card._calls["calls"] = None

    def tearDown(self) -> None:
        for host in self.hosts:
            try:
                host.shutdown()
            except Exception:
                pass
        for hook in list(getattr(self, "_patches", [])):
            hook.stop()
        self.hosts.clear()
        clone_flow._notices.clear()
        clone_flow._notice_watch.update({"timer": None, "since": None})
        clone_flow._loop_timers = []
        clone.mark_in_clone(None)
        data.set_og_override(None)
        actions.clear_started_callbacks()
        autorun.cancel_autorun()
        schedule_ui.stop_watch()
        scheduled_start.mark_run_pending(False)
        theme.set_theme("light")
        problem_report.set_root(None)
        run_report.set_storage_dir(None)
        run_history.set_default_path(None)
        self._tmp.cleanup()

    def _create_host(self, **kwargs):
        patch = mock.patch.object(
            controller, "USER_OVERRIDE_CONFIG", self.tmp / "ui_cfg.json"
        )
        patch.start()
        try:
            host = create_shell_host(standalone=True, **kwargs)
        finally:
            patch.stop()
        self.hosts.append(host)
        return host

    # ------------------------------------------------------------ 1. mount/nav/theme

    def test_mounts_nine_pages_sidebar_history_and_theme(self) -> None:
        host = self._create_host()
        self.assertIsInstance(host.sidebar, Sidebar)
        self.assertEqual(set(host.nav_items.keys()), EXPECTED_KEYS)
        self.assertEqual(set(host.pages.keys()), EXPECTED_KEYS)
        for key in EXPECTED_KEYS:
            self.assertIn(key, host.pages)
            self.assertIsNotNone(host.pages[key])
            self.assertIs(host.sidebar.items[key], host.nav_items[key])
        self.assertIsInstance(host.controller, controller.DesktopClientController)
        self.assertIsInstance(host.live_timer, QTimer)
        self.assertIsInstance(host.root_widget, QWidget)
        self.assertIsNotNone(host.stack)

        # 全部 9 页可通过导航切换并更新侧边栏选中态
        for key in ("home", "tasks", "report", "guide", "problem", "clone", "debug", "settings", "about"):
            host.navigate(key)
            self.app.processEvents()
            self.assertIs(host.stack.currentWidget(), host.pages[key])
            self.assertTrue(host.nav_items[key].is_selected())
            self.assertEqual(host.history.current, key)

        # 导航历史前进 / 后退
        host.navigate("home")
        host.navigate("tasks")
        host.navigate("report")
        self.app.processEvents()
        self.assertEqual(host.history.current, "report")
        host.go_back()
        self.app.processEvents()
        self.assertIs(host.stack.currentWidget(), host.pages["tasks"])
        self.assertEqual(host.history.current, "tasks")
        host.go_back()
        self.app.processEvents()
        self.assertIs(host.stack.currentWidget(), host.pages["home"])
        self.assertEqual(host.history.current, "home")
        host.go_forward()
        self.app.processEvents()
        self.assertIs(host.stack.currentWidget(), host.pages["tasks"])
        self.assertEqual(host.history.current, "tasks")

        # 双主题瞬时切换（save=False 不写盘）
        for mode in ("dark", "light", "dark"):
            host.apply_theme(mode, save=False)
            self.app.processEvents()
            self.assertEqual(theme.current_mode(), mode)
            self.assertEqual(host.sidebar.theme_switch.value(), mode)
            self.assertEqual(host.controller.state.theme_mode, mode)
        host.apply_theme("light", save=False)

        # ThemeReveal 圆形揭示：可见窗口 + origin + save=True（非 offscreen 平台）
        host.root_widget.resize(1000, 700)
        host.root_widget.show()
        self.app.processEvents()
        from yes_nk.gui.shell import install as install_mod

        with (
            mock.patch.object(motion, "reduced_motion", return_value=False),
            mock.patch.object(install_mod, "_offscreen_platform", return_value=False),
        ):
            host.apply_theme("dark", save=True, origin=QPoint(120, 120))
            self.app.processEvents()
            reveals = host.root_widget.window().findChildren(motion.ThemeReveal)
            self.assertGreaterEqual(len(reveals), 1)
            for reveal in reveals:
                reveal.finish()
                reveal.setParent(None)
        self.app.processEvents()
        host.apply_theme("light", save=False)

        # offscreen 平台下即便传入 origin 也瞬时切换，不创建揭示遮罩
        theme.set_theme("light")
        host.apply_theme("dark", save=True, origin=QPoint(120, 120))
        self.assertEqual(theme.current_mode(), "dark")
        self.assertEqual(
            host.root_widget.window().findChildren(motion.ThemeReveal), []
        )
        host.apply_theme("light", save=False)

    def test_later_pages_builds_on_demand(self) -> None:
        added: list[object] = []
        pages = LaterPages(added.append)
        first = QWidget()
        pages.add_now("first", first)
        self.assertIn("first", pages)
        self.assertEqual(added, [first])

        def make_second() -> QWidget:
            widget = QWidget()
            widget.setProperty("made", True)
            return widget

        pages.later("second", make_second)
        self.assertEqual(pages.waiting(), ["second"])
        self.assertIn("second", pages)
        # 尚未访问前仅列出已构建页面
        self.assertEqual(list(pages.keys()), ["first"])
        widget = pages["second"]
        self.assertTrue(widget.property("made"))
        self.assertEqual(pages.waiting(), [])
        self.assertIn(widget, added)
        self.assertIs(pages.get("second"), widget)

    # ------------------------------------------------------------ 2. home states / crash

    def test_home_lifecycle_idle_running_summary_and_crashed_banner(self) -> None:
        crashed = {
            "label": "全量日常一条龙",
            "started": time.time() - 300,
            "finished": time.time() - 120,
            "ended": "crashed",
            "crashed": True,
            "rows": [{"key": "邮箱一键领取", "name": "邮箱一键领取", "state": "run"}],
        }
        with mock.patch.object(run_alive, "recover", return_value=crashed) as m_recover:
            host = self._create_host()
            m_recover.assert_called_once()
        home = host.pages["home"]
        self.assertFalse(home.crashed_banner.isHidden())
        self.assertIn("没有正常结束", home.crashed_text.full_text())
        self.assertEqual(home.current_view(), "idle")
        self.assertIs(home.stack.currentWidget(), home.idle)

        now = time.time()
        running_report = {
            "label": "全量日常一条龙",
            "mode": "incomplete",
            "started": now - 40,
            "finished": None,
            "current": "邮箱一键领取",
            "rows": [
                {"key": "启动登录与签到奖励", "name": "启动登录与签到奖励", "state": "done", "started": now - 40, "finished": now - 30, "duration": 10.0},
                {"key": "邮箱一键领取", "name": "邮箱一键领取", "state": "run", "started": now - 30},
                {"key": "前哨基地收菜与一举歼灭", "name": "前哨基地收菜与一举歼灭", "state": "wait"},
            ],
        }
        fake_task = types.SimpleNamespace(
            name="全量日常一条龙",
            current_subtask_name="邮箱一键领取",
            stage="邮箱一键领取",
            paused=False,
            remote=False,
            start_time=now - 40,
        )
        home.set_running_state(running_report, fake_task)
        self.app.processEvents()
        self.assertEqual(home.current_view(), "running")
        self.assertIs(home.stack.currentWidget(), home.running)

        summary = {
            "label": "全量日常一条龙",
            "mode": "incomplete",
            "started": now - 120,
            "finished": now - 20,
            "ended": "done",
            "rows": [
                {"key": "启动登录与签到奖励", "name": "启动登录与签到奖励", "state": "done", "started": now - 120, "finished": now - 100, "duration": 20.0},
                {"key": "邮箱一键领取", "name": "邮箱一键领取", "state": "done", "started": now - 100, "finished": now - 80, "duration": 20.0},
            ],
        }
        with mock.patch.object(clone_flow, "active_run", return_value=(None, None)):
            home.show_report(summary)
            self.app.processEvents()
            self.assertEqual(home.current_view(), "summary")
            self.assertIs(home.stack.currentWidget(), home.summary)
            home.leave_summary()
            self.app.processEvents()
        self.assertEqual(home.current_view(), "idle")
        self.assertIs(home.stack.currentWidget(), home.idle)

    # ------------------------------------------------------------ 3. clone flow

    def test_clone_flow_notices_status_live_frame_relay_and_loops(self) -> None:
        # 3.1 notices 存储 / 过期 / 新通知过滤
        clone_flow.remember_notice("ignored-not-tray", title="x", tray=False)
        self.assertEqual(clone_flow.recent_notices(), [])
        clone_flow.remember_notice("玩家需要操作", title="测试", error=True, tray=True)
        recent = clone_flow.recent_notices()
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0]["message"], "玩家需要操作")
        self.assertTrue(recent[0]["error"])
        for idx in range(8):
            clone_flow.remember_notice(f"通知 {idx}", title="t", tray=True)
        retained = clone_flow.recent_notices()
        self.assertEqual(len(retained), clone_flow.NOTICE_MAX)
        self.assertEqual(retained[-1]["message"], "通知 7")
        future = time.time() + clone_flow.NOTICE_KEEP_SECONDS + 10
        self.assertEqual(clone_flow.recent_notices(now=future), [])

        status = {
            "notices": [
                {"at": 10.0, "message": "旧", "title": ""},
                {"at": 20.0, "message": "新", "title": ""},
                {"at": None, "message": "坏", "title": ""},
                {"at": 30.0, "message": "  ", "title": ""},
            ]
        }
        filtered = clone_flow.new_notices(status, since=15.0)
        self.assertEqual([item["message"] for item in filtered], ["新"])

        # 3.2 build_status_payload 包含 waiting / log / notices
        task = _FakeTask(data.DAILY_TASK_NAME)
        task.current_subtask_name = "邮箱一键领取"
        task.waiting_for_player = True  # type: ignore[attr-defined]
        task.info = {"Log": "recent log line"}
        fake_og = _FakeOg([task])
        fake_og.executor.current_task = task
        data.set_og_override(fake_og)
        payload = clone_flow.build_status_payload()
        self.assertTrue(payload["running"])
        self.assertEqual(payload["task"], data.DAILY_TASK_NAME)
        self.assertEqual(payload["stage"], "邮箱一键领取")
        self.assertTrue(payload["waiting"])
        self.assertEqual(payload["log"], "recent log line")
        self.assertIsInstance(payload["notices"], list)

        # 3.3 publish_live_frame 写出 <=960 宽的 JPEG 到 LIVE_FILE
        live_file = self.tmp / "clone-live.jpg"
        frame = np.full((1080, 1920, 3), 120, dtype=np.uint8)
        fake_og.executor._frame = frame
        fake_og.executor._last_frame_time = time.time()
        clone_flow._last_live.update({"running": True, "frame": None, "own_at": 0.0})
        with mock.patch.object(clone, "LIVE_FILE", live_file):
            self.assertTrue(clone_flow.publish_live_frame())
            self.assertTrue(live_file.is_file())
            decoded = cv2.imdecode(
                np.frombuffer(live_file.read_bytes(), dtype=np.uint8),
                cv2.IMREAD_COLOR,
            )
            self.assertIsNotNone(decoded)
            assert decoded is not None
            self.assertEqual(decoded.shape[1], 960)
            self.assertEqual(decoded.shape[0], 540)
            # 同一帧不重复写入
            self.assertFalse(clone_flow.publish_live_frame())

        # 无运行任务时不发布
        data.set_og_override(None)
        clone_flow._last_live.update({"running": False, "frame": None})
        with mock.patch.object(clone, "write_live") as m_write:
            self.assertFalse(clone_flow.publish_live_frame())
            m_write.assert_not_called()

        # 3.4 relay_notices 展示吐司、播放提示音，并对「需要你操作」联动提示卡
        clone.mark_in_clone(False)
        clone_flow._notice_watch["since"] = 0.0
        status_payload = {
            "running": True,
            "notices": [
                {
                    "at": time.time() + 5,
                    "message": "剧情战斗需要手动",
                    "title": player_call.CALL_TITLE,
                    "error": False,
                }
            ],
        }

        class _FakeWindow:
            def __init__(self) -> None:
                self.calls: list[tuple] = []

            def show_notification(self, message, title="", error=False, tray=False) -> None:
                self.calls.append((message, title, error, tray))

        fake_window = _FakeWindow()
        with (
            mock.patch.object(clone, "read_status", return_value=status_payload),
            mock.patch.object(player_call, "play_sound") as m_sound,
            mock.patch("yes_nk.gui.shell.player_call_card.call_from_clone") as m_card,
        ):
            shown = clone_flow.relay_notices(fake_window)
            self.assertEqual(shown, 1)
            m_sound.assert_called_once()
            m_card.assert_called_once_with("剧情战斗需要手动")
            self.assertEqual(len(fake_window.calls), 1)
            self.assertEqual(fake_window.calls[0][0], "剧情战斗需要手动")
            self.assertIn("需要你操作", fake_window.calls[0][1])
            self.assertTrue(fake_window.calls[0][3])
            # 同一通知不会重复弹出
            self.assertEqual(clone_flow.relay_notices(fake_window), 0)

        # 普通通知不触发呼救音
        clone_flow._notice_watch["since"] = 0.0
        plain = {
            "running": True,
            "notices": [
                {"at": time.time() + 6, "message": "完成任务", "title": "普通", "error": False}
            ],
        }
        with (
            mock.patch.object(clone, "read_status", return_value=plain),
            mock.patch.object(player_call, "play_sound") as m_sound2,
            mock.patch("yes_nk.gui.shell.player_call_card.call_from_clone") as m_card2,
        ):
            self.assertEqual(clone_flow.relay_notices(_FakeWindow()), 1)
            m_sound2.assert_not_called()
            m_card2.assert_not_called()

        # 3.5 watcher 定时器与 clone loops
        parent = QWidget()
        try:
            with mock.patch.object(clone, "restore_paused_startup_when_done", return_value=[]):
                notice_timer = clone_flow.watch_clone_notices(parent)
                self.assertIsInstance(notice_timer, QTimer)
                self.assertTrue(notice_timer.isActive())
                self.assertEqual(notice_timer.interval(), clone_flow.NOTICE_CHECK_MS)
                self.assertIs(clone_flow.watch_clone_notices(parent), notice_timer)
                notice_timer.stop()
                clone_flow._notice_watch["timer"] = None

                startup_timer = clone_flow.watch_paused_startup(parent)
                self.assertIsInstance(startup_timer, QTimer)
                self.assertTrue(startup_timer.isActive())
                self.assertEqual(startup_timer.interval(), clone_flow.STARTUP_SWEEP_MS)
                self.assertIs(clone_flow.watch_paused_startup(parent), startup_timer)
                startup_timer.stop()
                clone_flow._startup_pause_timer = None

            clone.mark_in_clone(True)
            try:
                with (
                    mock.patch.object(clone, "STATUS_FILE", self.tmp / "clone-status.json"),
                    mock.patch.object(clone, "JOB_FILE", self.tmp / "pending-run.json"),
                    mock.patch.object(clone, "CONTROL_FILE", self.tmp / "clone-control.txt"),
                    mock.patch.object(clone, "LIVE_FILE", self.tmp / "clone-live.jpg"),
                    mock.patch.object(clone, "close_startup_programs", return_value=[]),
                    mock.patch.object(clone, "close_remote_tools", return_value=[]),
                ):
                    timers = clone_flow.start_clone_loops(parent)
                    self.assertGreaterEqual(len(timers), 4)
                    intervals = {timer.interval() for timer in timers}
                    self.assertIn(1000, intervals)
                    self.assertIn(2000, intervals)
                    self.assertIn(clone_flow.LIVE_INTERVAL_MS, intervals)
                    self.assertIn(clone_flow.STARTUP_SWEEP_MS, intervals)
                    self.assertTrue(all(timer.isActive() for timer in timers))
                    for timer in timers:
                        timer.stop()
                    clone_flow._loop_timers = []
            finally:
                clone.mark_in_clone(None)

            # front_is_ours / log_remote_press 可安全调用
            self.assertIsInstance(clone_flow.front_is_ours(), bool)
            clone_flow.log_remote_press("pause", "hotkey")
        finally:
            parent.close()

    # ------------------------------------------------------------ 4. actions/autorun

    def test_actions_options_and_autorun_schedule_on_open(self) -> None:
        daily = _FakeTask(
            data.DAILY_TASK_NAME,
            {"邮箱一键领取": True, "好友友情点互赠": True},
        )
        fake_og = _FakeOg([daily])
        data.set_og_override(fake_og)

        ok, msg = actions.start_daily_with_options(
            mode="all",
            selected_keys=["邮箱一键领取"],
            close_game=True,
            continue_on_failure=False,
            in_clone=False,
        )
        self.assertTrue(ok, msg)
        self.assertTrue(daily.config["邮箱一键领取"])
        self.assertFalse(daily.config["好友友情点互赠"])
        self.assertEqual(daily.requested_modes, ["all"])
        self.assertTrue(getattr(daily, "close_game", False))
        self.assertFalse(getattr(daily, "continue_on_failure", True))
        self.assertTrue(daily.enabled)

        # toggle_pause / stop 接受 source 参数
        ok_p, _ = actions.toggle_pause(source="hotkey")
        self.assertTrue(ok_p)
        self.assertTrue(daily.paused)
        ok_r, _ = actions.toggle_pause(source="hud")
        self.assertTrue(ok_r)
        self.assertFalse(daily.paused)
        ok_s, _ = actions.stop(source="tray")
        self.assertTrue(ok_s)
        self.assertFalse(daily.enabled)

        # autorun.schedule_on_open 优先消费定时启动 pending
        state = types.SimpleNamespace(
            autorun_enabled=False,
            autorun_in_clone=False,
            game_exe_path="",
            daily_toggles={"邮箱一键领取": True},
        )
        shell = types.SimpleNamespace(
            controller=types.SimpleNamespace(state=state),
            append_log=[],
        )
        shell.append_log = lambda m: None  # type: ignore[assignment]
        scheduled_start.mark_run_pending(True)
        with mock.patch.object(
            autorun, "trigger_autorun", return_value=(True, "已启动")
        ) as m_trigger:
            res = autorun.schedule_on_open(shell)
            self.assertTrue(res)
            m_trigger.assert_called_once()
            self.assertTrue(m_trigger.call_args.kwargs.get("ignore_enabled"))
        self.assertFalse(scheduled_start.take_run_pending())

        # 未勾选自动运行且无 pending -> 不调度
        self.assertIsNone(autorun.schedule_on_open(shell))

        # 勾选自动运行 -> 交给 schedule_autorun
        state.autorun_enabled = True
        with mock.patch.object(
            autorun, "schedule_autorun", return_value="AUTORUN_TIMER"
        ) as m_schedule:
            self.assertEqual(autorun.schedule_on_open(shell), "AUTORUN_TIMER")
            m_schedule.assert_called_once()

        # 桌面分身内部不触发
        clone.mark_in_clone(True)
        try:
            with mock.patch.object(autorun, "trigger_autorun") as m_trigger2:
                self.assertIsNone(autorun.schedule_on_open(shell))
                m_trigger2.assert_not_called()
        finally:
            clone.mark_in_clone(None)

        # 测试环境处于 test_run.active()，host 侧不额外触发真实 OS 钩子
        self.assertTrue(test_run.active() or os.environ.get("QT_QPA_PLATFORM") == "offscreen")


if __name__ == "__main__":
    unittest.main()
