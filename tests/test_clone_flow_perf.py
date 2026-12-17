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
from pathlib import Path
from unittest import mock

import cv2
import numpy as np
from PySide6.QtWidgets import QApplication, QWidget

from yes_nk.gui.shell import clone_flow, data
from yes_nk.tasks import run_report
from yes_nk.utils import desktop_clone as clone


class _FakeExecutor:
    def __init__(self, tasks: list[object] | None = None) -> None:
        self.onetime_tasks = list(tasks or [])
        self.trigger_tasks: list[object] = []
        self.current_task: object | None = None
        self._frame = None
        self._last_frame_time = 0.0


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


if __name__ == "__main__":
    unittest.main()