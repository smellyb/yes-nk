"""YES-NK 移植自 YES-BD2 的全套调试手段单元测试。"""

from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

from yes_nk.config import config as base_config
from yes_nk.debug_profile import configure_debug_profile
from yes_nk.tasks import DailyTask as DailyTaskMod
from yes_nk.tasks import problem_report, run_history, run_report
from yes_nk.tasks.BaseNikkeTask import (
    BaseNikkeTask,
    _StandaloneExecutorStub,
    set_probe_output_dir,
)
from yes_nk.tasks.NKDiagnosisTask import NKDiagnosisTask
from yes_nk.tasks.NKInputTestTask import (
    NKKeyInputTestTask,
    NKMouseClickInputTestTask,
    NKMouseWheelInputTestTask,
)
from yes_nk.tasks.NKProbeTask import NKProbeTask
from yes_nk.tasks.debug_registry import DEBUG_ONETIME_TASKS, install_debug_tasks
from yes_nk.utils import frame_recorder, image_io, near_miss, plain_text
from yes_nk.utils.frozen_screen import FrozenScreen


class _Hit:
    def __init__(
        self,
        name: str,
        x: int = 10,
        y: int = 20,
        width: int = 30,
        height: int = 40,
        confidence: float = 0.91,
    ) -> None:
        self.name = name
        self.x = x
        self.y = y
        self.width = width
        self.height = height
        self.confidence = confidence

    def __str__(self) -> str:
        return f"Box({self.name},{self.x},{self.y},{self.width},{self.height})"


class DebugToolsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        set_probe_output_dir(self.tmp / "probes")
        problem_report.set_root(self.tmp / "problem_report")
        run_history.set_default_path(self.tmp / "task_run_history.json")
        run_report.set_storage_dir(self.tmp)
        near_miss.reset()
        frame_recorder.stop_recording()

    def tearDown(self) -> None:
        frame_recorder.stop_recording()
        problem_report.uninstall_log_ring()
        problem_report.set_root(None)
        set_probe_output_dir(None)
        run_history.set_default_path(None)
        run_report.set_storage_dir(None)
        near_miss.reset()
        self._tmp.cleanup()

    def test_image_io_unicode_path_and_plain_text(self) -> None:
        img = np.full((60, 80, 3), 120, dtype=np.uint8)
        chinese_path = self.tmp / "中文目录" / "测试图.png"
        self.assertTrue(image_io.write(chinese_path, img))
        loaded = image_io.read(chinese_path)
        self.assertIsNotNone(loaded)
        assert loaded is not None
        self.assertEqual(loaded.shape, (60, 80, 3))

        cleaned = plain_text.plain("进入页面失败：ratio=0.412, text=未找到 {'foo': 1}")
        self.assertNotIn("ratio=", cleaned)
        self.assertNotIn("{'foo'", cleaned)
        self.assertIn("进入页面失败", cleaned)

    def test_near_miss_deduplication_and_base_task_hook(self) -> None:
        logs: list[str] = []
        self.assertFalse(near_miss.note(logs.append, "大厅", ["妮姬", "方舟", "大厅"], "大厅", 1, 4))
        self.assertTrue(near_miss.note(logs.append, "大厅", ["妮姬", "方舟", "大厅"], "大厅 妮姬", 2, 3))
        self.assertFalse(near_miss.note(logs.append, "大厅", ["妮姬", "方舟", "大厅"], "大厅 妮姬", 2, 3))
        self.assertEqual(len(logs), 1)
        self.assertIn("差一点对上：大厅 读到 2/3，缺「方舟」", logs[0])

        class _CheckTask(BaseNikkeTask):
            def __init__(self) -> None:
                super().__init__()
                self.warns: list[str] = []

            def _log_warn(self, message: str) -> None:
                self.warns.append(message)

            def ocr(self, *args, **kwargs):
                return [_Hit("妮姬")]

        near_miss.reset()
        t = _CheckTask()
        self.assertEqual(t.check_ocr_keywords((0.0, 0.0, 1.0, 1.0), ["妮姬", "部队", "大厅"], min_match=3, check_name="底栏"), [])
        self.assertTrue(any("差一点对上：底栏 读到 1/3" in w for w in t.warns))

    def test_frame_recorder_saves_unique_frames_and_reads_jsonl(self) -> None:
        rec_root = self.tmp / "records"
        session_dir = frame_recorder.start_recording(rec_root)
        self.assertTrue(frame_recorder.is_active())

        frame_a = np.full((360, 640, 3), 25, dtype=np.uint8)
        frame_same = np.full((360, 640, 3), 26, dtype=np.uint8)
        frame_b = np.full((360, 640, 3), 210, dtype=np.uint8)

        from ok import BaseTask as _OkBaseTask

        class _RecTask(BaseNikkeTask):
            def __init__(self) -> None:
                super().__init__()
                self.name = "录制测试任务"
                self.executor.frame = frame_a

        task = _RecTask()
        # Unwrapped stub guard must still work cleanly after frame_recorder wraps find_one
        self.assertIsNone(task.find_feature_in_roi("lobby_ark_icon"))

        with (
            mock.patch.object(_OkBaseTask, "ocr", return_value=[_Hit("方舟")]),
            mock.patch.object(_OkBaseTask, "find_one", return_value=_Hit("lobby_ark_icon")),
            mock.patch.object(_OkBaseTask, "click_box", return_value=None),
            mock.patch.object(_OkBaseTask, "click_relative", return_value=None),
            mock.patch.object(_OkBaseTask, "send_key", return_value=None),
        ):
            task.executor.frame = frame_a
            task.ocr(frame=frame_a, name="probe_box")
            task.ocr(frame=frame_same, name="probe_box_same")
            # 录帧默认有 MIN_FRAME_INTERVAL(0.5s) 节流：等待窗口过去再切换到新画面 frame_b
            time.sleep(frame_recorder.MIN_FRAME_INTERVAL + 0.05)
            task.executor.frame = frame_b
            hit = task.find_one("lobby_ark_icon", frame=frame_b)
            task.click_box(hit)
            task.click_relative(0.66, 0.54)
            task.send_key("ESC")

        # 录帧为异步后台写盘：先停止录制排空队列，再断言落盘文件与 reads.jsonl
        frame_recorder.stop_recording()
        jpgs = sorted(session_dir.glob("*.jpg"))
        self.assertEqual(len(jpgs), 2)
        jsonl_lines = (session_dir / "reads.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(jsonl_lines), 6)
        parsed = [json.loads(line) for line in jsonl_lines]
        jpg_names = {p.name for p in jpgs}
        referenced_frames = {row["frame"] for row in parsed}
        self.assertTrue(referenced_frames)
        self.assertTrue(referenced_frames.issubset(jpg_names))
        for frame_file in referenced_frames:
            self.assertTrue((session_dir / frame_file).is_file())
        kinds = [row["kind"] for row in parsed]
        self.assertEqual(parsed[0]["kind"], "ocr")
        self.assertIn("find_one", kinds)
        self.assertIn("click_box", kinds)
        self.assertIn("click_relative", kinds)
        self.assertIn("send_key", kinds)

        summary_txt = frame_recorder.latest_session_summary(rec_root)
        self.assertIsNotNone(summary_txt)
        assert summary_txt is not None
        self.assertIn("click_box", summary_txt)
        self.assertIn("key=ESC", summary_txt)

        # 验证持久化开关会同步到 yes_nk_config.json 与桌面分身/启动命令行
        cfg_file = self.tmp / "yes_nk_config.json"
        self.assertFalse(frame_recorder.configured_enabled(cfg_file))
        self.assertTrue(frame_recorder.set_configured_enabled(True, cfg_file))
        self.assertTrue(frame_recorder.configured_enabled(cfg_file))

        from yes_nk.gui.controller import DesktopClientController
        from yes_nk.utils.desktop_clone import build_clone_tool_command

        ctrl = DesktopClientController(cfg_file)
        self.assertTrue(ctrl.state.record_frames)
        self.assertIn("--record-frames", ctrl.build_ok_launch_argv())
        _exe, clone_args = build_clone_tool_command(debug=True, record_frames=True)
        self.assertIn("--record-frames", clone_args)

        # 空目录在 stop_recording 时自动清理，不留空白幽灵会话目录
        empty_session = frame_recorder.start_recording(rec_root)
        self.assertTrue(empty_session.is_dir())
        frame_recorder.stop_recording()
        self.assertFalse(empty_session.exists())

    def test_problem_report_captures_before_frames_and_stuck_frame_before_recovery(self) -> None:
        ring = problem_report.install_log_ring()
        ok_log = logging.getLogger("ok")
        ok_log.setLevel(logging.INFO)
        ok_log.info("测试路径 C:\\Users\\AliceDemo\\Desktop\\file.txt")

        stuck_frame = np.full((360, 640, 3), 77, dtype=np.uint8)
        early_frame = np.full((360, 640, 3), 33, dtype=np.uint8)

        class _FakeExec(_StandaloneExecutorStub):
            _frame = early_frame
            frame = early_frame
            feature_set = None
            trigger_tasks: list = []

            def nullable_frame(self):
                return self._frame

        class _FakeDaily(DailyTaskMod.DailyTask):
            def __init__(self) -> None:
                super().__init__()
                for k, _c, _d, _cls in DailyTaskMod.ALL_PIPELINE_SPECS:
                    self.config[k] = k == "邮箱一键领取"

            def ensure_in_lobby(self) -> bool:
                return True

            def _recover_from_freeze(self, subtask, recover_lobby: bool) -> None:
                # 模拟恢复过程把画面切回白色大厅，但现场截图应保留卡住时的灰色 stuck_frame
                subtask.executor._frame = np.full((360, 640, 3), 240, dtype=np.uint8)

            def _build_subtask(self, task_cls):
                class _FreezeMail(task_cls):
                    def __init__(self_inner) -> None:
                        super().__init__(_FakeExec(), None)
                        self_inner._enabled = True

                    def run(self_inner) -> bool:
                        problem_report.note_frame(early_frame, now=100.0)
                        self_inner.info_set("邮箱列表", "仅读到收件箱")
                        self_inner._last_step_label = "点击全部领取"
                        self_inner.executor._frame = stuck_frame
                        raise FrozenScreen("邮箱弹窗未响应")

                return _FreezeMail()

        self.assertGreaterEqual(len(ring.lines), 1)
        harness = _FakeDaily()
        summary = harness.run()
        self.assertEqual(summary["邮箱一键领取"], "incomplete")

        recs = problem_report.records()
        self.assertEqual(len(recs), 1)
        rec = recs[0]
        self.assertEqual(rec["ended"], problem_report.FAILED)
        prob = rec["problem"]
        self.assertEqual(prob["task"], "邮箱一键领取")
        self.assertEqual(prob["stage"], "点击全部领取")
        self.assertTrue(Path(rec["frame_path"]).is_file())
        saved_img = image_io.read(rec["frame_path"])
        self.assertIsNotNone(saved_img)
        assert saved_img is not None
        # 定格图应是灰色 stuck_frame(~77)，绝不能被 _recover_from_freeze 的 240 覆盖
        self.assertLess(abs(float(saved_img.mean()) - 77.0), 8.0)
        self.assertTrue(Path(rec["log_path"]).is_file())
        log_text = Path(rec["log_path"]).read_text(encoding="utf-8")
        self.assertNotIn("AliceDemo", log_text)
        self.assertGreaterEqual(problem_report.BEFORE_WIDTH, 960)
        summary_txt = problem_report.format_record_summary(rec)
        self.assertIn("停在：邮箱一键领取 / 点击全部领取", summary_txt)

        # 验证同一轮次多个子任务失败时会保留 extra_problems（而非只保留第 1 个）
        class _MultiFailDaily(DailyTaskMod.DailyTask):
            def __init__(self) -> None:
                super().__init__()
                for k, _c, _d, _cls in DailyTaskMod.ALL_PIPELINE_SPECS:
                    self.config[k] = k in ("邮箱一键领取", "好友友情点互赠")

            def ensure_in_lobby(self) -> bool:
                return True

            def _recover_from_freeze(self, subtask, recover_lobby: bool) -> None:
                _ = (subtask, recover_lobby)

            def _build_subtask(self, task_cls):
                class _FailSub(task_cls):
                    def __init__(self_inner) -> None:
                        super().__init__(_FakeExec(), None)
                        self_inner._enabled = True

                    def run(self_inner) -> bool:
                        self_inner._why = f"{self_inner.name}测试失败"
                        self_inner._last_step_label = f"{self_inner.name}步骤"
                        return False

                return _FailSub()

        problem_report.set_root(self.tmp / "problem_report_multi")
        multi_sum = _MultiFailDaily().run()
        self.assertEqual(multi_sum["邮箱一键领取"], "incomplete")
        self.assertEqual(multi_sum["好友友情点互赠"], "incomplete")
        multi_recs = problem_report.records()
        self.assertEqual(len(multi_recs), 1)
        self.assertEqual(len(multi_recs[0].get("extra_problems") or []), 1)
        self.assertEqual(multi_recs[0]["extra_problems"][0]["task"], "好友友情点互赠")
        self.assertIn("其余失败（1 项）", problem_report.format_record_summary(multi_recs[0]))

    def test_probe_input_tests_and_debug_registry(self) -> None:
        cfg_copy = copy.deepcopy(base_config)
        cfg_copy["onetime_tasks"] = list(cfg_copy["onetime_tasks"])
        install_debug_tasks(cfg_copy)
        for entry in DEBUG_ONETIME_TASKS:
            self.assertIn(entry, cfg_copy["onetime_tasks"])

        configure_debug_profile(cfg_copy, version="9.9.9")
        self.assertTrue(cfg_copy["debug"])
        self.assertEqual(cfg_copy["my_app"], ["yes_nk.debug_profile", "DebugGlobals"])
        self.assertIn("开发调试版", cfg_copy["debug_window_title"])

        # 1. NKProbeTask
        class _TestProbe(NKProbeTask):
            def __init__(self) -> None:
                super().__init__()
                self._frame = np.full((720, 1280, 3), 100, dtype=np.uint8)

            def capture_frame(self):
                return self._frame

            def ocr(self, *args, **kwargs):
                return [_Hit("方舟", 845, 478, 35, 24, 0.96), _Hit("大厅", 620, 650, 30, 30, 0.98)]

        probe = _TestProbe()
        self.assertTrue(probe.run())
        probe_txt = (self.tmp / "probes" / "nk_probe_ocr_latest.txt").read_text(encoding="utf-8")
        self.assertIn("resolution=1280x720", probe_txt)
        self.assertIn("text_count=2", probe_txt)
        self.assertIn("方舟", probe_txt)

        # 2. NKMouseClickInputTestTask & NKKeyInputTestTask (Seize ESC)
        class _TestClick(NKMouseClickInputTestTask):
            def __init__(self) -> None:
                super().__init__()
                self._calls: list[tuple[float, float]] = []
                self._step = 0

            def capture_frame(self):
                self._step += 1
                val = 40 if self._step == 1 else 160
                return np.full((360, 640, 3), val, dtype=np.uint8)

            def click_relative(self, x: float, y: float, *args, **kwargs):
                self._calls.append((x, y))

            def ocr(self, *args, **kwargs):
                return [_Hit("测试文字")]

            def sleep(self, seconds: float) -> None:
                _ = seconds

        click_task = _TestClick()
        click_task.config["每步等待秒数"] = 0.0
        self.assertTrue(click_task.run())
        self.assertEqual(len(click_task._calls), 1)
        click_report = (self.tmp / "probes" / "nk_mouse_click_input_test_latest.txt").read_text(encoding="utf-8")
        self.assertIn("visual_delta_mean=120.0000", click_report)

        class _TestWheel(NKMouseWheelInputTestTask):
            def __init__(self) -> None:
                super().__init__()
                self._scrolled: list[tuple[int, int, int]] = []
                self._step = 0
                outer = self

                class _FakeInter:
                    def click(self, *args, **kwargs) -> None:
                        _ = (args, kwargs)

                    def scroll(self, x: int, y: int, amt: int) -> None:
                        outer._scrolled.append((x, y, amt))

                    def operate(self, fn, **kwargs):
                        _ = kwargs
                        return fn()

                self.executor.interaction = _FakeInter()  # type: ignore[assignment]

            def capture_frame(self):
                self._step += 1
                val = 20 if self._step == 1 else 90
                return np.full((360, 640, 3), val, dtype=np.uint8)

            def ocr(self, *args, **kwargs):
                return []

            def sleep(self, seconds: float) -> None:
                _ = seconds

        wheel_task = _TestWheel()
        wheel_task.config["滚轮次数"] = 3
        wheel_task.config["每步等待秒数"] = 0.0
        self.assertTrue(wheel_task.run())
        self.assertEqual(len(wheel_task._scrolled), 3)

        class _TestEscKey(NKKeyInputTestTask):
            def __init__(self) -> None:
                super().__init__()
                self._seized = False
                self._step = 0

            def capture_frame(self):
                self._step += 1
                val = 50 if self._step == 1 else 150
                return np.full((360, 640, 3), val, dtype=np.uint8)

            def send_foreground_esc(self) -> bool:
                self._seized = True
                return True

            def ocr(self, *args, **kwargs):
                return [_Hit("ESC测试")]

            def sleep(self, seconds: float) -> None:
                _ = seconds

        esc_task = _TestEscKey()
        esc_task.config["每步等待秒数"] = 0.0
        self.assertTrue(esc_task.run())
        self.assertTrue(esc_task._seized)
        esc_report = (self.tmp / "probes" / "nk_key_input_test_latest.txt").read_text(encoding="utf-8")
        self.assertIn("action_return=seize_sendinput_esc=True", esc_report)
        self.assertIn("visual_delta_mean=100.0000", esc_report)

        diag = NKDiagnosisTask()
        self.assertIn("诊断", diag.name)

    def test_debug_workbench_ui_mounts_when_pyside6_installed(self) -> None:
        try:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PySide6.QtWidgets import QApplication, QPushButton, QTextEdit
            from yes_nk.gui.desktop_client import create_shell_host
            from yes_nk.gui.live_screenshot import create_live_screenshot_widget
            from yes_nk.gui.shell import data as shell_data
        except Exception:
            self.skipTest("PySide6 / offscreen Qt 不可用")
            return

        app = QApplication.instance() or QApplication([])
        _ = app
        with mock.patch("yes_nk.gui.controller.USER_OVERRIDE_CONFIG", self.tmp / "ui_cfg.json"):
            host = create_shell_host(standalone=True)
            self.assertIn("debug", host.pages)
            self.assertIn("debug", host.nav_items)
            host.navigate("debug")

            # 验证读取最新录帧摘要按钮能实际显示 reads.jsonl 摘要
            rec_session = frame_recorder.start_recording(self.tmp / "ui_rec")
            frame_recorder.note("click_box", np.full((360, 640, 3), 80, dtype=np.uint8), task="邮箱一键领取", target="lobby_mail_icon")
            frame_recorder.stop_recording()
            with mock.patch.object(frame_recorder, "default_record_dir", return_value=self.tmp / "ui_rec"):
                btns = [b for b in host.pages["debug"].findChildren(QPushButton) if "录帧摘要" in b.text()]
                self.assertEqual(len(btns), 1)
                btns[0].click()
                boxes = host.pages["debug"].findChildren(QTextEdit)
                self.assertTrue(any("lobby_mail_icon" in bx.toPlainText() for bx in boxes))

            # 验证 LiveScreenshotWidget 保持原生 1600x900 画质不被缩小到控件预览框尺寸
            raw_1600 = np.full((900, 1600, 3), 140, dtype=np.uint8)

            class _FakeMethod:
                def connected(self) -> bool:
                    return True

                def get_name(self) -> str:
                    return "WGC"

                def get_frame(self):
                    return raw_1600

            class _FakeDM:
                capture_method = _FakeMethod()

                def get_preferred_device(self):
                    return object()

            class _FakeOg:
                executor = None
                device_manager = _FakeDM()

            live = create_live_screenshot_widget()
            live.resize(520, 320)
            shell_data.set_og_override(_FakeOg())
            try:
                qimg, status = live._capture_image(None)
                self.assertIsNotNone(qimg)
                assert qimg is not None
                self.assertEqual((qimg.width(), qimg.height()), (1600, 900))
                self.assertIn("1600×900 原生", status or "")
            finally:
                shell_data.set_og_override(None)
                live.close()

            _ = rec_session
            host.live_timer.stop()
            host.root_widget.close()


if __name__ == "__main__":
    unittest.main()
