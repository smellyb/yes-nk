"""Tests for CN WeGame launcher resolution, login wait guard, and desktop clone coordination."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

from yes_nk import game_path
from yes_nk.compat import wegame_guard
from yes_nk.gui.controller import DesktopClientController
from yes_nk.gui.shell import clone_flow, data
from yes_nk.tasks.AutoLoginTask import AutoLoginTask
from yes_nk.tasks import run_report
from yes_nk.utils import desktop_clone as clone


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += float(seconds)


class _FakeExitEvent:
    def __init__(self) -> None:
        self.stopped = False

    def is_set(self) -> bool:
        return self.stopped


class _FakeHwndWindow:
    def __init__(self, appear_at: float | None = None, clock: _FakeClock | None = None) -> None:
        self.hwnd = 0
        self.width = 0
        self.height = 0
        self._appear_at = appear_at
        self._clock = clock

    def do_update_window_size(self) -> None:
        if self._appear_at is not None and self._clock is not None:
            if self._clock() >= self._appear_at:
                self.hwnd = 123456
                self.width = 1600
                self.height = 900
                return
        self.hwnd = 0
        self.width = 0
        self.height = 0


class _FakeController:
    STARTED_WINDOW_MIN_SIZE = (100, 100)
    STARTED_WINDOW_STABLE_SECONDS = 2.0
    STARTED_WINDOW_POLL_INTERVAL = 1.0

    def __init__(self, start_timeout: float = 5.0) -> None:
        self.start_timeout = start_timeout
        self.exit_event = _FakeExitEvent()

    @staticmethod
    def tr(text: str) -> str:
        return text


class WeGamePathResolutionTests(unittest.TestCase):
    def test_prefers_wegame_launcher_for_cn_install_and_keeps_standalone_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cn_dir = root / "胜利女神：新的希望(2002017)"
            cn_dir.mkdir(parents=True)
            nikke_cn = cn_dir / "nikke.exe"
            nikke_cn.write_bytes(b"MZ")
            launcher_dir = cn_dir / "WeGameLauncher"
            launcher_dir.mkdir()
            launcher_exe = launcher_dir / "launcher.exe"
            launcher_exe.write_bytes(b"MZ")

            wegame_dir = root / "WeGame"
            wegame_dir.mkdir()
            wegame_exe = wegame_dir / "wegame.exe"
            wegame_exe.write_bytes(b"MZ")

            cfg_file = root / "yes_nk_config.json"
            cfg_file.write_text(
                json.dumps({"desktop_clone": {"game_exe_path": str(nikke_cn)}}, ensure_ascii=False),
                encoding="utf-8",
            )

            self.assertEqual(
                game_path.resolve_launcher_exe_path(running_path=nikke_cn, env={}),
                str(launcher_exe),
            )
            with mock.patch.dict(os.environ, {"YES_NK_GAME_PATH": str(nikke_cn)}):
                self.assertEqual(game_path.calculate_pc_exe_path(None), str(launcher_exe))
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("YES_NK_GAME_PATH", None)
                os.environ.pop("YES_NK_LAUNCHER_PATH", None)
                self.assertEqual(
                    game_path.resolve_launcher_exe_path(env={}, config_path=cfg_file),
                    str(launcher_exe),
                )
            with mock.patch.dict(os.environ, {"YES_NK_LAUNCHER_PATH": str(wegame_exe)}):
                self.assertEqual(game_path.calculate_pc_exe_path(None), str(wegame_exe))

            # CN rail_files without WeGameLauncher falls back to wegame.exe
            rail_only_dir = root / "RailOnly"
            (rail_only_dir / "rail_files").mkdir(parents=True)
            rail_nikke = rail_only_dir / "nikke.exe"
            rail_nikke.write_bytes(b"MZ")
            with mock.patch.object(game_path, "resolve_wegame_exe_path", return_value=str(wegame_exe)):
                with mock.patch.dict(os.environ, {"YES_NK_GAME_PATH": str(rail_nikke)}):
                    os.environ.pop("YES_NK_LAUNCHER_PATH", None)
                    self.assertEqual(game_path.calculate_pc_exe_path(None), str(wegame_exe))

            # Standalone/international nikke.exe without WeGame markers still resolves nikke.exe
            intl_dir = root / "NIKKE" / "Game"
            intl_dir.mkdir(parents=True)
            intl_nikke = intl_dir / "nikke.exe"
            intl_nikke.write_bytes(b"MZ")
            with mock.patch.dict(os.environ, {"YES_NK_GAME_PATH": str(intl_nikke)}):
                os.environ.pop("YES_NK_LAUNCHER_PATH", None)
                self.assertEqual(game_path.calculate_pc_exe_path(None), str(intl_nikke))

        self.assertEqual(
            game_path._extract_command_exe_path('"D:\\Program Files\\WeGame\\wegame.exe" "%1"'),
            r"D:\Program Files\WeGame\wegame.exe",
        )


class WeGameGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        wegame_guard.reset_wegame_guard_state()

    def tearDown(self) -> None:
        wegame_guard.reset_wegame_guard_state()

    def test_prepare_launch_command_redirects_cn_nikke_and_strips_dx11(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "胜利女神"
            (root / "WeGameLauncher").mkdir(parents=True)
            nikke_exe = root / "nikke.exe"
            launcher_exe = root / "WeGameLauncher" / "launcher.exe"
            nikke_exe.write_bytes(b"MZ")
            launcher_exe.write_bytes(b"MZ")

            cmd, args, is_wg = wegame_guard.prepare_launch_command(
                str(nikke_exe),
                "-dx11 -d3d11 -force-d3d11",
            )
            self.assertEqual(cmd, str(launcher_exe))
            self.assertIsNone(args)
            self.assertTrue(is_wg)

    def test_wait_extends_while_wegame_login_open_and_succeeds_when_nikke_launches(self) -> None:
        clock = _FakeClock()
        ctrl = _FakeController(start_timeout=5.0)
        # WeGame window stays visible t=0..10s, then minimizes at t=11s and nikke appears at t=14s (beyond base 5s!)
        hwnd = _FakeHwndWindow(appear_at=14.0, clock=clock)
        emitted: list[tuple[bool, str | None, int]] = []
        notifications: list[tuple[list[wegame_guard.WeGameWindow], float]] = []
        seen_stages: list[str] = []

        def find_windows() -> list[wegame_guard.WeGameWindow]:
            if clock() <= 10.0:
                return [wegame_guard.WeGameWindow(100, "wegame.exe", "WeGame 登录", 800, 600)]
            return []

        def emit(finished: bool, msg: str | None, rem: int) -> None:
            emitted.append((finished, msg, rem))
            stage = wegame_guard.current_wait_stage()
            if stage:
                seen_stages.append(stage)

        ok = wegame_guard.wait_for_started_window(
            ctrl,
            get_hwnd_window=lambda: hwnd,
            find_windows=find_windows,
            find_processes=lambda: ["wegame.exe"] if clock() <= 16.0 else [],
            emit_starting=emit,
            notify=lambda wins, elapsed: notifications.append((list(wins), elapsed)),
            clock=clock,
            sleep=clock.sleep,
            grace_seconds=3.0,
            max_wait_seconds=120.0,
            post_login_grace_seconds=15.0,
        )

        self.assertTrue(ok)
        self.assertEqual(len(notifications), 1)
        self.assertTrue(any("WeGame" in s for s in seen_stages))
        self.assertEqual(wegame_guard.current_wait_stage(), "")

    def test_wait_times_out_when_wegame_never_launches_nikke(self) -> None:
        clock = _FakeClock()
        ctrl = _FakeController(start_timeout=4.0)
        hwnd = _FakeHwndWindow(appear_at=None, clock=clock)
        emitted: list[tuple[bool, str | None, int]] = []

        ok = wegame_guard.wait_for_started_window(
            ctrl,
            get_hwnd_window=lambda: hwnd,
            find_windows=lambda: [wegame_guard.WeGameWindow(1, "wegame.exe", "WeGame", 800, 600)],
            find_processes=lambda: ["wegame.exe"],
            emit_starting=lambda f, m, r: emitted.append((f, m, r)),
            notify=lambda *_args: None,
            clock=clock,
            sleep=clock.sleep,
            grace_seconds=2.0,
            max_wait_seconds=10.0,
            post_login_grace_seconds=4.0,
        )

        self.assertFalse(ok)
        self.assertTrue(emitted and emitted[-1][0] is True)
        self.assertIn("WeGame", emitted[-1][1] or "")
        self.assertEqual(wegame_guard.current_wait_stage(), "")

    def test_enable_wegame_launch_guard_patches_fake_start_controller_idempotently(self) -> None:
        calls: list[tuple[object, object, str]] = []
        fake_pkg = types.ModuleType("ok")
        fake_core = types.ModuleType("ok.core")
        fake_sc = types.ModuleType("ok.core.start_controller")

        def _fake_execute(cmd, arguments=None, start_method="start"):
            calls.append((cmd, arguments, start_method))
            return True

        class _FakeStartController:
            def _wait_until_started_window_stable(self):
                return True

        fake_sc.execute = _fake_execute
        fake_sc.StartController = _FakeStartController
        fake_pkg.core = fake_core
        fake_core.start_controller = fake_sc

        with mock.patch.dict(
            sys.modules,
            {
                "ok": fake_pkg,
                "ok.core": fake_core,
                "ok.core.start_controller": fake_sc,
            },
        ):
            self.assertTrue(wegame_guard.enable_wegame_launch_guard())
            self.assertTrue(wegame_guard.enable_wegame_launch_guard())
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "Game"
                (root / "WeGameLauncher").mkdir(parents=True)
                nikke_exe = root / "nikke.exe"
                launcher_exe = root / "WeGameLauncher" / "launcher.exe"
                nikke_exe.write_bytes(b"MZ")
                launcher_exe.write_bytes(b"MZ")
                fake_sc.execute(str(nikke_exe), "-dx11")
                self.assertEqual(calls, [(str(launcher_exe), None, "start")])


class WeGameLaunchButtonDetectionTests(unittest.TestCase):
    """针对 125% DPI 缩放、OCR 兜底与禁止词拦截的启动按钮检测单测。"""

    def setUp(self) -> None:
        wegame_guard.reset_wegame_guard_state()

    def tearDown(self) -> None:
        wegame_guard.reset_wegame_guard_state()

    @staticmethod
    def _draw_scaled_gold_pill_with_text_holes() -> tuple[object, tuple[int, int, int, int]]:
        import numpy as np

        # 864x486 对应 1080x608 在 125% DPI 缩放下的窗口尺寸
        frame = np.full((486, 864, 3), 32, dtype=np.uint8)
        x1, x2 = int(0.727 * 864), int(0.930 * 864)
        y1, y2 = int(0.891 * 486), int(0.960 * 486)
        frame[y1:y2, x1:x2] = (35, 185, 250)  # BGR 金橙色
        # 模拟「⚡ 启动」文字与图标在按钮内部形成的暗色空洞
        hole_y1, hole_y2 = y1 + 7, y2 - 7
        for stroke_x in range(x1 + 24, x2 - 20, 9):
            frame[hole_y1:hole_y2, stroke_x : stroke_x + 4] = (20, 20, 20)
        return frame, (x1, y1, x2, y2)

    def test_detects_scaled_gold_pill_with_text_holes_at_125_percent_dpi(self) -> None:
        frame, (x1, y1, x2, y2) = self._draw_scaled_gold_pill_with_text_holes()

        hit = wegame_guard.find_wegame_launch_button(frame, ocr_fn=lambda _crop: ["启动"])
        self.assertIsNotNone(hit)
        cx, cy, bw, bh = hit  # type: ignore[misc]
        self.assertGreaterEqual(cx, x1)
        self.assertLessEqual(cx, x2)
        self.assertGreaterEqual(cy, y1)
        self.assertLessEqual(cy, y2)
        self.assertGreaterEqual(bw, int((x2 - x1) * 0.8))
        self.assertGreaterEqual(bh, int((y2 - y1) * 0.8))

    def test_ocr_fallback_detects_launch_button_when_color_path_misses(self) -> None:
        import numpy as np

        # 画面无金橙色按钮（模拟 CEF 渲染偏色/黑色帧抓图后仅剩蓝色按钮），颜色路径不命中
        frame = np.full((486, 864, 3), 40, dtype=np.uint8)
        frame[410:450, 660:820] = (210, 120, 40)  # BGR 蓝色按钮

        # ROI (0.55..0.99, 0.72..0.99) -> rx1=475, ry1=349, rx2=855, ry2=481
        roi_x1, roi_y1 = int(0.55 * 864), int(0.72 * 486)
        rel_box = (200, 60, 330, 95)  # 相对 ROI 的 (x1, y1, x2, y2)
        abs_x1, abs_y1 = roi_x1 + rel_box[0], roi_y1 + rel_box[1]
        abs_x2, abs_y2 = roi_x1 + rel_box[2], roi_y1 + rel_box[3]

        def ocr_boxes(_crop):
            return [(rel_box, ("启动", 0.99))]

        hit = wegame_guard.find_wegame_launch_button(frame, ocr_fn=ocr_boxes)
        self.assertIsNotNone(hit)
        cx, cy, bw, bh = hit  # type: ignore[misc]
        self.assertEqual(cx, (abs_x1 + abs_x2) // 2)
        self.assertEqual(cy, (abs_y1 + abs_y2) // 2)
        self.assertEqual(bw, abs_x2 - abs_x1)
        self.assertEqual(bh, abs_y2 - abs_y1)

        # 也支持「开始游戏」与 dict 框格式
        hit2 = wegame_guard.find_wegame_launch_button(
            frame,
            ocr_fn=lambda _crop: [{"box": rel_box, "text": "开始游戏"}],
        )
        self.assertIsNotNone(hit2)
        self.assertEqual(hit2, (cx, cy, bw, bh))  # type: ignore[arg-type]

    def test_ocr_fallback_reuses_ok_script_initialized_ocr_libs(self) -> None:
        import numpy as np

        frame = np.full((486, 864, 3), 40, dtype=np.uint8)
        roi_x1, roi_y1 = int(0.55 * 864), int(0.72 * 486)
        poly = [[200, 60], [330, 60], [330, 95], [200, 95]]

        class _FakeOcrLib:
            def __init__(self) -> None:
                self.calls = 0

            def ocr(self, crop):
                self.calls += 1
                return [[(poly, ("启动", 0.99))]]

        fake_lib = _FakeOcrLib()
        fake_og = types.SimpleNamespace(executor=types.SimpleNamespace(ocr_libs={"default": fake_lib}))
        fake_ok = types.ModuleType("ok")
        fake_ok.og = fake_og  # type: ignore[attr-defined]

        with mock.patch.dict(sys.modules, {"ok": fake_ok}):
            hit = wegame_guard.find_wegame_launch_button(frame)

        self.assertEqual(fake_lib.calls, 1)
        self.assertIsNotNone(hit)
        cx, cy, bw, bh = hit  # type: ignore[misc]
        self.assertEqual(cx, roi_x1 + (200 + 330) // 2)
        self.assertEqual(cy, roi_y1 + (60 + 95) // 2)
        self.assertEqual(bw, 130)
        self.assertEqual(bh, 35)

    def test_ocr_fallback_never_clicks_forbidden_button_texts(self) -> None:
        import numpy as np

        frame = np.full((486, 864, 3), 40, dtype=np.uint8)
        rel_box = (200, 60, 330, 95)

        for blocked in (
            "启动中",
            "启动中...",
            "更新游戏",
            "账号登录",
            "登录",
            "正在下载",
            "修复游戏",
            "校验文件",
            "运行中",
            "暂停下载",
            "预约",
        ):
            with self.subTest(blocked=blocked):
                hit = wegame_guard.find_wegame_launch_button(
                    frame,
                    ocr_fn=lambda _crop, t=blocked: [(rel_box, (t, 0.99))],
                )
                self.assertIsNone(hit)

        # 同一 ROI 内同时出现禁止词与合法词时，只允许命中合法文本框、绝不命中禁止词框
        legal_box = (40, 20, 120, 50)
        hit = wegame_guard.find_wegame_launch_button(
            frame,
            ocr_fn=lambda _crop: [(rel_box, ("启动中", 0.99)), (legal_box, ("启动", 0.95))],
        )
        self.assertIsNotNone(hit)
        roi_x1, roi_y1 = int(0.55 * 864), int(0.72 * 486)
        expected_cx = roi_x1 + (legal_box[0] + legal_box[2]) // 2
        expected_cy = roi_y1 + (legal_box[1] + legal_box[3]) // 2
        self.assertEqual(hit[0], expected_cx)  # type: ignore[index]
        self.assertEqual(hit[1], expected_cy)  # type: ignore[index]

    def test_try_auto_click_logs_reason_with_throttle(self) -> None:
        win = wegame_guard.WeGameWindow(
            5332, "wegame.exe", "WeGame", 864, 486, hwnd=1770234, left=528, top=282
        )
        with mock.patch.object(wegame_guard.logger, "info") as m_log:
            self.assertFalse(
                wegame_guard.try_auto_click_wegame_launch(
                    [win],
                    capture_fn=lambda _w: None,
                    detect_fn=lambda _f: None,
                    click_fn=lambda _w, _x, _y: False,
                )
            )
            # 节流间隔内第二次不重复记录
            self.assertFalse(
                wegame_guard.try_auto_click_wegame_launch(
                    [win],
                    capture_fn=lambda _w: None,
                    detect_fn=lambda _f: None,
                    click_fn=lambda _w, _x, _y: False,
                )
            )
        self.assertEqual(m_log.call_count, 1)
        message = str(m_log.call_args[0][0])
        self.assertIn("capture returned None", message)
        self.assertIn("wegame.exe", message)
        self.assertIn("864", message)
        self.assertIn("486", message)
        self.assertIn("1770234", message)


class CloneWeGameCoordinationTests(unittest.TestCase):
    def tearDown(self) -> None:
        data.set_og_override(None)
        wegame_guard.reset_wegame_guard_state()
        run_report.finish(run_report.ENDED_DONE)

    def test_keep_names_and_status_payload_include_wegame_wait(self) -> None:
        for name in ("wegame.exe", "tgp_daemon.exe", "launcher.exe", "wegameservice.exe", "taslogin.exe"):
            self.assertIn(name, clone.KEEP_NAMES)

        wegame_guard.set_wait_stage("等待 WeGame 登录后启动《胜利女神：新的希望》...")
        with mock.patch.object(data, "busy", return_value=False), mock.patch.object(
            data, "current_task", return_value=None
        ):
            payload = clone_flow.build_status_payload()
        self.assertTrue(payload["running"])
        self.assertEqual(payload["task"], data.DAILY_TASK_NAME)
        self.assertIn("WeGame", payload["stage"])

    def test_launch_in_clone_desktop_handles_main_session_conflict_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "yes_nk_config.json"
            ctrl = DesktopClientController(config_path=cfg)
            fake_conflicts = [{"pid": 999, "name": "wegame.exe", "exe": r"D:\Program Files\WeGame\wegame.exe"}]

            with (
                mock.patch.object(sys, "platform", "win32"),
                mock.patch.object(clone, "supported", return_value=True),
                mock.patch.object(clone, "ready", return_value=True),
                mock.patch.object(clone, "remote_desktop_service", return_value="ok"),
                mock.patch.object(clone, "hello_only", return_value=False),
                mock.patch.object(clone, "main_session_conflicts", return_value=fake_conflicts),
                mock.patch.object(clone, "close_main_session_conflicts", return_value=["wegame.exe"]) as m_close,
                mock.patch.object(
                    clone_flow,
                    "open_clone_for_task",
                    return_value=(True, "opened"),
                ) as m_open,
            ):
                ask_out = ctrl.launch_in_clone_desktop(conflict_policy="ask")
                self.assertFalse(ask_out.ok)
                self.assertEqual(ask_out.status, "main_session_conflict")
                self.assertIn("wegame.exe", ask_out.message)
                m_close.assert_not_called()
                m_open.assert_not_called()

                close_out = ctrl.launch_in_clone_desktop(conflict_policy="close")
                self.assertTrue(close_out.ok)
                m_close.assert_called_once()
                m_open.assert_called_once()

    def test_auto_login_detects_wegame_required_dialog(self) -> None:
        task = AutoLoginTask()

        def _fake_ocr_in_roi(_box, match=None, name=""):
            patterns = [match] if isinstance(match, str) else list(match or [])
            if any("WeGame" in str(p) for p in patterns):
                return [("请先登录WeGame再启动游戏", (100, 100, 300, 40), 0.96)]
            return []

        with mock.patch.object(task, "ocr_in_roi", side_effect=_fake_ocr_in_roi):
            reason = task._check_fatal_login_state()
        self.assertIsNotNone(reason)
        self.assertIn("WeGame", reason or "")

    def test_find_wegame_launch_button_detects_pill_and_rejects_forbidden_states(self) -> None:
        import numpy as np

        self.assertTrue(wegame_guard.get_wegame_auto_click_enabled({}))
        self.assertFalse(wegame_guard.get_wegame_auto_click_enabled({wegame_guard.ENV_WEGAME_AUTO_CLICK: "0"}))

        frame = np.full((608, 1080, 3), 235, dtype=np.uint8)
        # 空白画面不应误检
        self.assertIsNone(wegame_guard.find_wegame_launch_button(frame))

        # 按实机测得比例 (0.727..0.930, 0.891..0.960) 绘制金橙色「⚡ 启动」按钮
        x1, x2 = int(0.727 * 1080), int(0.930 * 1080)
        y1, y2 = int(0.891 * 608), int(0.960 * 608)
        frame[y1:y2, x1:x2] = (35, 185, 250)  # BGR 金橙色

        hit = wegame_guard.find_wegame_launch_button(frame, ocr_fn=lambda _c: ["启动"])
        self.assertIsNotNone(hit)
        cx, cy, bw, bh = hit  # type: ignore[misc]
        self.assertGreaterEqual(cx, x1)
        self.assertLessEqual(cx, x2)
        self.assertGreaterEqual(cy, y1)
        self.assertLessEqual(cy, y2)
        self.assertGreater(bw, 100)
        self.assertGreater(bh, 25)

        # 若按钮文字是更新/登录/启动中，严禁误点
        for blocked in ("更新游戏", "启动中...", "账号登录", "正在下载"):
            self.assertIsNone(
                wegame_guard.find_wegame_launch_button(frame, ocr_fn=lambda _c, t=blocked: [t])
            )

    def test_wait_triggers_auto_click_after_settle_with_cooldown(self) -> None:
        clock = _FakeClock()
        ctrl = _FakeController(start_timeout=6.0)
        hwnd = _FakeHwndWindow(appear_at=20.0, clock=clock)
        click_times: list[float] = []
        seen_stages: list[str] = []

        def fake_try_auto_click(wins: list[wegame_guard.WeGameWindow]) -> bool:
            click_times.append(clock())
            return bool(wins)

        def emit(_finished: bool, _msg: str | None, _rem: int) -> None:
            st = wegame_guard.current_wait_stage()
            if st:
                seen_stages.append(st)

        ok = wegame_guard.wait_for_started_window(
            ctrl,
            get_hwnd_window=lambda: hwnd,
            find_windows=lambda: (
                [wegame_guard.WeGameWindow(101, "wegame.exe", "WeGame", 1080, 608, hwnd=12345)]
                if clock() < 19.0
                else []
            ),
            find_processes=lambda: ["wegame.exe"],
            emit_starting=emit,
            notify=lambda *_args: None,
            try_auto_click=fake_try_auto_click,
            clock=clock,
            sleep=clock.sleep,
            grace_seconds=30.0,
            max_wait_seconds=60.0,
            post_login_grace_seconds=20.0,
        )

        self.assertTrue(ok)
        self.assertGreaterEqual(len(click_times), 1)
        self.assertLessEqual(len(click_times), wegame_guard.AUTO_CLICK_MAX_ATTEMPTS)
        self.assertGreaterEqual(click_times[0], wegame_guard.AUTO_CLICK_SETTLE_SECONDS)
        if len(click_times) >= 2:
            self.assertGreaterEqual(
                click_times[1] - click_times[0],
                wegame_guard.AUTO_CLICK_COOLDOWN_SECONDS,
            )
        self.assertTrue(any("启动" in s for s in seen_stages))
        self.assertEqual(wegame_guard.current_wait_stage(), "")


if __name__ == "__main__":
    unittest.main()
