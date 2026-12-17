"""桌面分身 clone_flow 性能、线程边界与可观测性回归测试。

覆盖：
1. Qt GUI 主线程发布实时帧时绝不调用 capture_method.get_frame()；
2. JPEG 缩放/编码/写盘只在单一后台守护线程完成，同一帧不重复编码写盘；
3. _safe_sweep 在单一后台线程执行、不重复并发、正确处理 COM 初始化/释放；
4. startup_programs() 结果在 close_startup_programs() 路径被缓存，动态入口保持原样；
5. sweep_timer 超过 300 秒窗口后自动 stop 并记录 info 日志；
6. _safe_poll / _safe_publish / _safe_live / _safe_sweep 异常限频 warning 且不崩溃。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
import tempfile
import threading
import time
import types
import unittest
import json
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget

from yes_nk.gui.shell import clone_flow, data
from yes_nk.gui.shell import install as shell_install
from yes_nk.tasks import run_report
from yes_nk.utils import desktop_clone as clone
from yes_nk.utils import window_1080p


class _FakeExecutor:
    def __init__(self, tasks: list[object] | None = None) -> None:
        self.onetime_tasks = list(tasks or [])
        self.trigger_tasks: list[object] = []
        self.current_task: object | None = None
        self._frame = None
        self._last_frame_time = 0.0


class _PausedBlockingExecutor(_FakeExecutor):
    """模拟真实 ok TaskExecutor：paused=True 时访问 .frame 会卡死，这里直接抛错。"""

    def __init__(self, paused: bool = True) -> None:
        super().__init__()
        self.paused = bool(paused)
        self.frame_reads = 0

    def nullable_frame(self):
        return self._frame

    @property
    def frame(self):
        self.frame_reads += 1
        raise AssertionError("GUI 线程不得访问 executor.frame 阻塞属性")


class _FakeStack:
    def __init__(self, pages: list[object]) -> None:
        self._pages = list(pages)

    def count(self) -> int:
        return len(self._pages)

    def widget(self, index: int):
        return self._pages[index]


class _FakeOg:
    def __init__(self, executor: _FakeExecutor) -> None:
        self.executor = executor
        self.device_manager = None


def _wait_sweep_idle(timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with clone_flow._sweep_cond:
            if not (clone_flow._sweep_inflight or clone_flow._sweep_requested):
                return True
        time.sleep(0.01)
    return False


class CloneFlowPerfTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        run_report.set_storage_dir(self.tmp)
        data.set_og_override(None)
        clone.mark_in_clone(None)
        self.assertTrue(_wait_sweep_idle())
        clone_flow._reset_live_encoder_state()
        clone_flow._warn_last.clear()
        clone_flow._sweep_window.update(
            {"started_at": 0.0, "deadline": 0.0, "timer": None, "expired_logged": False}
        )
        clone_flow._loop_timers = []
        clone.clear_startup_cache()

    def tearDown(self) -> None:
        self.assertTrue(_wait_sweep_idle())
        clone_flow._warn_last.clear()
        clone_flow._sweep_window.update(
            {"started_at": 0.0, "deadline": 0.0, "timer": None, "expired_logged": False}
        )
        clone_flow._reset_live_encoder_state()
        clone_flow._loop_timers = []
        data.set_og_override(None)
        clone.mark_in_clone(None)
        run_report.set_storage_dir(None)
        clone.clear_startup_cache()
        self._tmp.cleanup()

    # ------------------------------------------------------------------ live

    def test_publish_live_frame_never_calls_capture_get_frame_on_gui_thread(self) -> None:
        executor = _FakeExecutor()
        fake_og = _FakeOg(executor)
        get_frame = mock.Mock(
            side_effect=AssertionError("GUI 线程不允许调用 capture_method.get_frame")
        )
        capture = types.SimpleNamespace(connected=lambda: True, get_frame=get_frame)
        fake_og.device_manager = types.SimpleNamespace(capture_method=capture)
        data.set_og_override(fake_og)
        clone_flow._last_live.update({"running": True, "frame": None, "own_at": 0.0})

        # 无缓存帧时不再兜底抓帧，也不触碰 capture_method
        self.assertIsNone(clone_flow._capture_live_frame())
        self.assertFalse(clone_flow.publish_live_frame())
        self.assertFalse(clone_flow.publish_live_frame(wait=False))
        get_frame.assert_not_called()

        # 有 executor 缓存帧时正常发布，全程仍不碰 capture_method
        frame = np.full((1080, 1920, 3), 90, dtype=np.uint8)
        executor._frame = frame
        executor._last_frame_time = time.time()
        live_file = self.tmp / "clone-live.jpg"
        with mock.patch.object(clone, "LIVE_FILE", live_file):
            self.assertTrue(clone_flow.publish_live_frame())
        self.assertTrue(live_file.is_file())
        get_frame.assert_not_called()
        decoded = cv2.imdecode(
            np.frombuffer(live_file.read_bytes(), dtype=np.uint8),
            cv2.IMREAD_COLOR,
        )
        self.assertIsNotNone(decoded)
        assert decoded is not None
        self.assertEqual(decoded.shape[:2], (540, 960))

    def test_live_frame_encoded_once_in_background_thread(self) -> None:
        executor = _FakeExecutor()
        fake_og = _FakeOg(executor)
        data.set_og_override(fake_og)
        frame = np.full((1080, 1920, 3), 64, dtype=np.uint8)
        executor._frame = frame
        executor._last_frame_time = time.time()
        clone_flow._last_live.update({"running": True, "frame": None, "own_at": 0.0})

        main_thread = threading.current_thread()
        encode_threads: list[str] = []
        write_threads: list[str] = []
        real_imencode = cv2.imencode

        def fake_imencode(ext: str, img: np.ndarray, params=None):
            encode_threads.append(threading.current_thread().name)
            return real_imencode(ext, img, params)

        def fake_write(payload: bytes) -> None:
            write_threads.append(threading.current_thread().name)
            self.assertIsInstance(payload, (bytes, bytearray))
            self.assertGreater(len(payload), 0)

        with (
            mock.patch("cv2.imencode", side_effect=fake_imencode),
            mock.patch.object(clone, "write_live", side_effect=fake_write),
        ):
            self.assertTrue(clone_flow.publish_live_frame())
            self.assertEqual(encode_threads, [clone_flow.LIVE_WORKER_NAME])
            self.assertEqual(write_threads, [clone_flow.LIVE_WORKER_NAME])
            self.assertNotEqual(encode_threads[0], main_thread.name)
            self.assertNotEqual(write_threads[0], main_thread.name)
            # 同一帧对象不重复编码 / 写盘
            self.assertFalse(clone_flow.publish_live_frame())
            self.assertFalse(clone_flow.publish_live_frame(wait=False))
            self.assertEqual(len(encode_threads), 1)
            self.assertEqual(len(write_threads), 1)

        worker = clone_flow._live_worker
        self.assertIsNotNone(worker)
        assert worker is not None
        self.assertTrue(worker.daemon)
        self.assertEqual(worker.name, clone_flow.LIVE_WORKER_NAME)

        # live_timer 路径走非阻塞入队
        with mock.patch.object(clone_flow, "publish_live_frame") as m_pub:
            clone_flow._safe_live()
        m_pub.assert_called_once_with(wait=False)

    def test_running_now_avoids_run_report_active_deep_copy(self) -> None:
        clone_flow._last_live["running"] = False
        data.set_og_override(None)
        run_report._active = {"label": "x", "rows": []}
        try:
            with mock.patch.object(
                run_report, "active", side_effect=AssertionError("不应深拷贝")
            ) as m_active:
                self.assertTrue(clone_flow._running_now())
            m_active.assert_not_called()
        finally:
            run_report._active = None
        with mock.patch.object(
            run_report, "active", side_effect=AssertionError("不应深拷贝")
        ):
            self.assertFalse(clone_flow._running_now())
            clone_flow._last_live["running"] = True
            self.assertTrue(clone_flow._running_now())

    def test_paused_executor_frame_property_is_never_touched(self) -> None:
        executor = _PausedBlockingExecutor(paused=True)
        data.set_og_override(_FakeOg(executor))
        clone_flow._last_live.update({"running": True, "frame": None, "own_at": 0.0})

        # paused=True（等待 WeGame/游戏窗口期间）：直接安全返回 None，绝不触发 .frame getter
        self.assertIsNone(clone_flow._capture_live_frame())
        self.assertFalse(clone_flow.publish_live_frame())
        self.assertFalse(clone_flow.publish_live_frame(wait=False))
        self.assertEqual(executor.frame_reads, 0)

        # paused=False 且已有缓存帧：正常取到帧并完成编码写盘，仍不触碰 .frame
        frame = np.full((360, 640, 3), 120, dtype=np.uint8)
        executor.paused = False
        executor._frame = frame
        executor._last_frame_time = time.time()
        self.assertIs(clone_flow._capture_live_frame(), frame)
        live_file = self.tmp / "clone-live.jpg"
        with mock.patch.object(clone, "LIVE_FILE", live_file):
            self.assertTrue(clone_flow.publish_live_frame())
        self.assertTrue(live_file.is_file())
        self.assertEqual(executor.frame_reads, 0)

    def test_install_in_clone_disables_eco_qos_and_swallows_errors(self) -> None:
        with mock.patch(
            "yes_nk.utils.eco_qos.disable_eco_qos", return_value=True
        ) as m_disable:
            self.assertTrue(clone_flow.install_in_clone())
        m_disable.assert_called_once_with()
        with mock.patch(
            "yes_nk.utils.eco_qos.disable_eco_qos",
            side_effect=RuntimeError("eco_qos boom"),
        ):
            self.assertFalse(clone_flow.install_in_clone())

    def test_silence_hidden_ok_tabs_stops_only_legacy_ok_timers(self) -> None:
        window_host = QWidget()
        old_start = QWidget()
        old_one = QWidget()
        yes_page = QWidget()
        yes_page._shell_page_key = "home"
        child_timer = QTimer(old_start)
        child_timer.start(50)
        old_one_timer = QTimer()  # 无 parent，模拟 TaskTab.timer / ScheduleTaskTab.timer
        old_one_timer.start(5000)
        old_one.timer = old_one_timer
        yes_timer = QTimer(yes_page)
        yes_timer.start(250)
        yes_attr_timer = QTimer()
        yes_attr_timer.start(1000)
        yes_page.timer = yes_attr_timer
        shell_timer = QTimer(window_host)
        shell_timer.start(1000)
        def _safe_stop(timer: QTimer) -> None:
            try:
                timer.stop()
            except RuntimeError:
                pass

        def _safe_close(widget: QWidget) -> None:
            try:
                widget.close()
            except RuntimeError:
                pass

        for timer in (child_timer, old_one_timer, yes_timer, yes_attr_timer, shell_timer):
            self.addCleanup(_safe_stop, timer)
        for widget in (window_host, old_start, old_one, yes_page):
            self.addCleanup(_safe_close, widget)
        window_stub = types.SimpleNamespace(
            start_tab=old_start,
            onetime_tab=old_one,
            stackedWidget=_FakeStack([old_start, old_one, yes_page]),
            live_timer=shell_timer,
        )

        stopped = shell_install._silence_hidden_ok_tabs(window_stub)
        self.assertGreaterEqual(stopped, 2)
        self.assertFalse(child_timer.isActive())
        self.assertFalse(old_one_timer.isActive())
        # YES-NK 页面（带 _shell_page_key）与 window/ShellHost 自身定时器不受影响
        self.assertTrue(yes_timer.isActive())
        self.assertTrue(yes_attr_timer.isActive())
        self.assertTrue(shell_timer.isActive())

    # ----------------------------------------------------------------- sweep

    def test_safe_sweep_runs_in_background_thread_without_overlap(self) -> None:
        self.assertTrue(_wait_sweep_idle())
        started = threading.Event()
        release = threading.Event()
        finished = threading.Event()
        threads: list[threading.Thread] = []
        calls: list[str] = []
        com_events: list[str] = []

        def slow_startup() -> None:
            threads.append(threading.current_thread())
            calls.append("startup")
            started.set()
            self.assertTrue(release.wait(5.0))

        def fake_remote() -> None:
            threads.append(threading.current_thread())
            calls.append("remote")
            finished.set()

        def fake_co_init() -> bool:
            com_events.append("init")
            return True

        def fake_co_uninit() -> None:
            com_events.append("uninit")

        with (
            mock.patch.object(clone_flow, "_co_initialize", side_effect=fake_co_init),
            mock.patch.object(clone_flow, "_co_uninitialize", side_effect=fake_co_uninit),
            mock.patch.object(
                clone_flow, "_close_startup_programs", side_effect=slow_startup
            ),
            mock.patch.object(clone_flow, "_close_remote_tools", side_effect=fake_remote),
        ):
            clone_flow._safe_sweep()
            self.assertTrue(started.wait(2.0))
            self.assertEqual(calls, ["startup"])
            self.assertIsNot(threads[0], threading.current_thread())
            self.assertEqual(threads[0].name, clone_flow.SWEEP_WORKER_NAME)
            self.assertTrue(threads[0].daemon)
            self.assertEqual(com_events, ["init"])

            # 上一轮未结束时，多次派发不会叠加并发执行
            self.assertFalse(clone_flow.dispatch_startup_sweep())
            clone_flow._safe_sweep()
            clone_flow._safe_sweep()
            self.assertEqual(calls, ["startup"])

            release.set()
            self.assertTrue(finished.wait(2.0))
            self.assertTrue(_wait_sweep_idle(2.0))
        self.assertEqual(calls, ["startup", "remote"])
        self.assertEqual(com_events, ["init", "uninit"])

    def test_startup_programs_cached_for_close_sweep(self) -> None:
        clone.clear_startup_cache()
        calls: list[int] = []

        def fake_startup() -> set[str]:
            calls.append(1)
            return {"app.exe"}

        app = mock.Mock()
        app.info = {"pid": 33, "name": "app.exe", "exe": "app.exe"}
        app.children.return_value = []
        app.parent.return_value.name.return_value = "explorer.exe"
        fake_psutil = types.SimpleNamespace(process_iter=lambda _: [app])
        with (
            mock.patch.object(clone, "startup_programs", side_effect=fake_startup) as m_startup,
            mock.patch.object(clone, "in_clone", return_value=True),
            mock.patch.object(clone, "_session_of", return_value=7),
            mock.patch.object(clone, "_sign_in_tasks_once", return_value=frozenset()),
            mock.patch.dict(sys.modules, {"psutil": fake_psutil}),
        ):
            first = clone.close_startup_programs()
            second = clone.close_startup_programs()
            self.assertEqual(first, ["app.exe"])
            self.assertEqual(second, ["app.exe"])
            self.assertEqual(m_startup.call_count, 1)

        # startup_programs() 动态入口保持未缓存
        with mock.patch.object(
            clone,
            "_startup_entries",
            return_value=[("HKCU", "Run", "x", r"C:\Apps\x.exe")],
        ) as m_entries:
            expected = {os.path.normcase(r"C:\Apps\x.exe")}
            self.assertEqual(clone.startup_programs(), expected)
            self.assertEqual(clone.startup_programs(), expected)
            self.assertEqual(m_entries.call_count, 2)

    def test_safe_sweep_stops_timer_after_300s_window(self) -> None:
        parent = QWidget()
        self.addCleanup(parent.close)
        timers: list[object] = []
        clone.mark_in_clone(True)
        try:
            with (
                mock.patch.object(clone, "STATUS_FILE", self.tmp / "clone-status.json"),
                mock.patch.object(clone, "JOB_FILE", self.tmp / "pending-run.json"),
                mock.patch.object(clone, "CONTROL_FILE", self.tmp / "clone-control.txt"),
                mock.patch.object(clone, "LIVE_FILE", self.tmp / "clone-live.jpg"),
                mock.patch.object(
                    clone_flow, "poll_pending_job", return_value=(False, "none")
                ),
                mock.patch.object(
                    clone_flow, "publish_status", return_value={"running": False}
                ),
                mock.patch.object(
                    clone_flow, "dispatch_startup_sweep", return_value=True
                ) as m_dispatch,
                mock.patch.object(clone_flow.logger, "info") as m_info,
            ):
                timers = clone_flow.start_clone_loops(parent)
                sweep_timer = clone_flow._sweep_window.get("timer")
                self.assertIsNotNone(sweep_timer)
                assert sweep_timer is not None
                self.assertIn(sweep_timer, timers)
                self.assertEqual(clone_flow.STARTUP_SWEEP_WINDOW_SECONDS, 300.0)
                self.assertAlmostEqual(
                    float(clone_flow._sweep_window["deadline"])
                    - float(clone_flow._sweep_window["started_at"]),
                    clone_flow.STARTUP_SWEEP_WINDOW_SECONDS,
                    places=3,
                )
                self.assertTrue(sweep_timer.isActive())
                # 启动时只做非阻塞派发（后台执行），不直接同步跑清理
                self.assertEqual(m_dispatch.call_count, 1)

                # 模拟超过 300 秒窗口：下一次 timeout 自动停表并记录 info 日志
                clone_flow._sweep_window["deadline"] = time.monotonic() - 0.01
                sweep_timer.timeout.emit()
                self.assertFalse(sweep_timer.isActive())
                self.assertEqual(m_dispatch.call_count, 1)
                sweep_logs = [
                    call
                    for call in m_info.call_args_list
                    if "sweep_timer" in str(call)
                ]
                self.assertEqual(len(sweep_logs), 1)

                # 再次触发不重复打日志、不再派发
                clone_flow._safe_sweep()
                self.assertEqual(
                    len(
                        [
                            call
                            for call in m_info.call_args_list
                            if "sweep_timer" in str(call)
                        ]
                    ),
                    1,
                )
                self.assertEqual(m_dispatch.call_count, 1)
        finally:
            for timer in timers:
                try:
                    timer.stop()
                except Exception:
                    pass
            clone_flow._loop_timers = []
            clone_flow._sweep_window.update(
                {"started_at": 0.0, "deadline": 0.0, "timer": None, "expired_logged": False}
            )
            clone.mark_in_clone(None)

    def test_sweep_worker_logs_cycle_exceptions(self) -> None:
        self.assertTrue(_wait_sweep_idle())
        with (
            mock.patch.object(clone_flow.logger, "warning") as m_warn,
            mock.patch.object(clone_flow, "_co_initialize", return_value=False),
            mock.patch.object(
                clone_flow,
                "_close_startup_programs",
                side_effect=RuntimeError("startup sweep boom"),
            ),
            mock.patch.object(
                clone_flow,
                "_close_remote_tools",
                side_effect=RuntimeError("remote sweep boom"),
            ),
        ):
            self.assertTrue(clone_flow.dispatch_startup_sweep())
            self.assertTrue(_wait_sweep_idle(2.0))
        joined = " | ".join(str(call.args[0]) for call in m_warn.call_args_list)
        self.assertIn("startup sweep boom", joined)
        self.assertIn("remote sweep boom", joined)

    # ----------------------------------------------------------- observability

    def test_safe_wrappers_log_rate_limited_warning_without_crashing(self) -> None:
        clone_flow._warn_last.clear()
        with mock.patch.object(clone_flow.logger, "warning") as m_warn:
            with mock.patch.object(
                clone_flow, "publish_status", side_effect=RuntimeError("publish boom")
            ):
                clone_flow._safe_publish()
                clone_flow._safe_publish()
            self.assertEqual(m_warn.call_count, 1)
            text = str(m_warn.call_args[0][0])
            self.assertIn("publish", text)
            self.assertIn("RuntimeError", text)
            self.assertIn("publish boom", text)

            # 超过 30 秒限频窗口后再次记录
            clone_flow._warn_last[("publish", "RuntimeError")] = (
                time.monotonic() - clone_flow.WARN_LOG_INTERVAL_SECONDS - 1.0
            )
            with mock.patch.object(
                clone_flow, "publish_status", side_effect=RuntimeError("publish boom")
            ):
                clone_flow._safe_publish()
            self.assertEqual(m_warn.call_count, 2)

            with mock.patch.object(
                clone_flow, "poll_pending_job", side_effect=ValueError("poll boom")
            ):
                clone_flow._safe_poll()
                clone_flow._safe_poll()
            with mock.patch.object(
                clone_flow, "publish_live_frame", side_effect=KeyError("live boom")
            ):
                clone_flow._safe_live()
            clone_flow._sweep_window["deadline"] = 0.0
            with mock.patch.object(
                clone_flow, "dispatch_startup_sweep", side_effect=OSError("sweep boom")
            ):
                clone_flow._safe_sweep()
                clone_flow._safe_sweep()
            # publish x2 + poll x1 + live x1 + sweep x1
            self.assertEqual(m_warn.call_count, 5)
            joined = " | ".join(str(call.args[0]) for call in m_warn.call_args_list)
            for needle in ("poll boom", "live boom", "sweep boom"):
                self.assertIn(needle, joined)


class DesktopCloneIpcCacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        clone.clear_status_cache()

    def tearDown(self) -> None:
        clone.clear_status_cache()
        self._tmp.cleanup()

    def test_read_status_caches_by_stat_and_invalidates_on_change(self) -> None:
        status_path = self.tmp / "clone-status.json"
        now = time.time()
        read_calls = 0
        real_read_text = Path.read_text

        def counting_read_text(path_self, *args, **kwargs):
            nonlocal read_calls
            read_calls += 1
            return real_read_text(path_self, *args, **kwargs)

        with (
            mock.patch.object(clone, "STATUS_FILE", status_path),
            mock.patch.object(Path, "read_text", counting_read_text),
        ):
            clone.write_status({"at": now, "running": True, "stage": "a"})
            first = clone.read_status()
            second = clone.read_status()
            self.assertEqual(read_calls, 1, "mtime_ns/size 未变时不应重复 read_text")
            assert first is not None and second is not None
            self.assertTrue(first["running"])
            self.assertTrue(second["running"])
            self.assertIsNot(first, second, "应返回浅拷贝避免调用方污染缓存")
            first["running"] = False
            self.assertTrue(clone.read_status()["running"])
            self.assertEqual(read_calls, 1)

            # 外部直接写入改变 size/mtime_ns 后缓存立即失效
            status_path.write_text(
                json.dumps({"at": now, "running": False, "stage": "b-外部更新"}),
                encoding="utf-8",
            )
            updated = clone.read_status()
            self.assertIsNotNone(updated)
            assert updated is not None
            self.assertFalse(updated["running"])
            self.assertEqual(read_calls, 2)

        # 过期仍按当前 time.time() 实时判定：缓存命中不绕过 max_age
        stale_path = self.tmp / "stale-status.json"
        stale_path.write_text(
            json.dumps({"at": time.time() - 30.0, "running": True}), encoding="utf-8"
        )
        with mock.patch.object(clone, "STATUS_FILE", stale_path):
            self.assertIsNone(clone.read_status(max_age=5.0))
            self.assertIsNone(clone.read_status(max_age=5.0))
            clone.write_status({"at": time.time(), "running": True})
            self.assertIsNotNone(clone.read_status(max_age=5.0))

    def test_processes_in_session_requests_exe_only_for_name_matches(self) -> None:
        class _Proc:
            def __init__(self, pid: int, name: str) -> None:
                self.info = {"pid": pid, "name": name}
                self.exe_calls = 0

            def exe(self) -> str:
                self.exe_calls += 1
                return rf"C:\Apps\{self.info['name']}"

        unrelated = _Proc(10, "chrome.exe")
        wrong_session = _Proc(11, "nikke.exe")
        match = _Proc(20, "NIKKE.exe")
        fields_seen: list[tuple[str, ...]] = []

        def fake_process_iter(attrs):
            fields_seen.append(tuple(attrs))
            return [unrelated, wrong_session, match]

        fake_psutil = types.SimpleNamespace(process_iter=fake_process_iter)
        with (
            mock.patch.dict(sys.modules, {"psutil": fake_psutil}),
            mock.patch.object(clone, "current_session_id", return_value=7),
            mock.patch.object(clone, "_session_of", side_effect=lambda pid: 7 if pid != 11 else 3),
        ):
            hits = clone.processes_in_session({"nikke.exe"})
        self.assertEqual(fields_seen, [("pid", "name")])
        self.assertEqual(unrelated.exe_calls, 0)
        self.assertEqual(wrong_session.exe_calls, 0)
        self.assertEqual(match.exe_calls, 1)
        self.assertEqual(
            hits, [{"pid": 20, "name": "NIKKE.exe", "exe": r"C:\Apps\NIKKE.exe"}]
        )


class Window1080pHungSkipTests(unittest.TestCase):
    def setUp(self) -> None:
        window_1080p.clear_pid_name_cache()

    def tearDown(self) -> None:
        window_1080p.clear_pid_name_cache()

    def test_find_nikke_hwnd_skips_hung_windows_and_caches_pid_name(self) -> None:
        if sys.platform != "win32":
            self.skipTest("windows-only EnumWindows path")
        import ctypes

        hwnd_hung, hwnd_ok = 101, 202
        pid_hung, pid_ok = 5001, 5002
        hung_checks: list[int] = []
        text_calls: list[tuple[str, int]] = []
        process_calls: list[int] = []

        class _FakeUser32:
            def IsWindowVisible(self, hwnd):
                return True

            def IsWindowEnabled(self, hwnd):
                return True

            def IsHungAppWindow(self, hwnd):
                hung_checks.append(hwnd)
                return hwnd == hwnd_hung

            def EnumWindows(self, cb, lparam):
                for hwnd in (hwnd_hung, hwnd_ok):
                    if not cb(hwnd, lparam):
                        break
                return 1

            def GetWindowThreadProcessId(self, hwnd, ptr):
                pid = pid_hung if hwnd == hwnd_hung else pid_ok
                try:
                    ptr._obj.value = pid
                except Exception:
                    ctypes.cast(ptr, ctypes.POINTER(ctypes.c_ulong)).contents.value = pid
                return 1

            def GetWindowTextLengthW(self, hwnd):
                text_calls.append(("len", hwnd))
                return len("胜利女神：新的希望")

            def GetWindowTextW(self, hwnd, buf, size):
                text_calls.append(("text", hwnd))
                buf.value = "胜利女神：新的希望"
                return len(buf.value)

            def FindWindowW(self, cls, title):
                return 0

        class _FakeProcess:
            def __init__(self, pid):
                self.pid = pid
                process_calls.append(pid)

            def name(self):
                return "other.exe"

        fake_psutil = types.SimpleNamespace(Process=_FakeProcess)
        sizes = {hwnd_hung: (1920, 1080), hwnd_ok: (1280, 720)}
        with (
            mock.patch.object(
                ctypes, "windll", types.SimpleNamespace(user32=_FakeUser32()), create=True
            ),
            mock.patch.dict(sys.modules, {"psutil": fake_psutil}),
            mock.patch.object(
                window_1080p,
                "get_window_client_size",
                side_effect=lambda hwnd: sizes.get(hwnd),
            ),
        ):
            first = window_1080p.find_nikke_hwnd("")
            second = window_1080p.find_nikke_hwnd("")

        self.assertEqual(first, hwnd_ok)
        self.assertEqual(second, hwnd_ok)
        # 挂起窗口在任何标题/进程查询前即被跳过
        self.assertIn(hwnd_hung, hung_checks)
        self.assertNotIn(("len", hwnd_hung), text_calls)
        self.assertNotIn(("text", hwnd_hung), text_calls)
        self.assertNotIn(pid_hung, process_calls)
        # 正常窗口按标题匹配；5s TTL 缓存让第二次调用复用 pid -> name
        self.assertEqual(text_calls.count(("text", hwnd_ok)), 2)
        self.assertEqual(process_calls, [pid_ok])


if __name__ == "__main__":
    unittest.main()