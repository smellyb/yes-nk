"""YES-NK 第二步对齐测试：引擎配置、NikkeScene、NikkeInteraction、HDR/GDI/OCR/单实例/防休眠。"""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

import numpy as np

import main as main_mod
from yes_nk.capture import hdr_wgc
from yes_nk.compat import ocr_memory, safe_json, single_instance, windows_graphics
from yes_nk.config import config, resolve_windows_interactions
from yes_nk.interaction.NikkeInteraction import (
    CLONE_AFTER_UP_SECONDS,
    CLONE_DOWN_SECONDS,
    DESKTOP_AFTER_UP_SECONDS,
    DESKTOP_DOWN_SECONDS,
    WM_LBUTTONUP,
    NikkeInteraction,
)
from yes_nk.process_feature import process_feature
from yes_nk.scene.NikkeScene import NikkeScene
from yes_nk.utils import desktop_clone as clone
from yes_nk.utils import keep_awake


class _DummyCapture:
    width = 1920
    height = 1080

    def get_abs_cords(self, x: int, y: int) -> tuple[int, int]:
        return int(x) + 100, int(y) + 50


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


class EngineCompatTests(unittest.TestCase):
    def setUp(self) -> None:
        clone.mark_in_clone(None)
        single_instance.release()

    def tearDown(self) -> None:
        clone.mark_in_clone(None)
        single_instance.release()

    def test_engine_config_matches_yes_bd2_spec(self) -> None:
        self.assertNotIn("coco_feature_json", config)
        tm = config["template_matching"]
        self.assertTrue(str(tm["coco_feature_json"]).endswith("assets/result.json"))
        self.assertTrue(callable(tm["feature_processor"]))
        sentinel = object()
        self.assertIs(process_feature("test", sentinel), sentinel)

        self.assertEqual(config["ocr"]["default"]["lib"], "onnxocr")
        self.assertTrue(config["ocr"]["default"]["params"]["use_openvino"])
        self.assertFalse(config["ocr"]["default"]["params"]["use_npu"])

        self.assertEqual(config["scene"], ["yes_nk.scene.NikkeScene", "NikkeScene"])
        self.assertFalse(config["check_mutex"])
        self.assertEqual(config["windows"]["interaction"], [NikkeInteraction])
        self.assertIn("ForegroundBitBlt", config["windows"]["capture_method"])
        self.assertEqual(config["supported_resolution"]["min_size"], (1280, 720))

        self.assertEqual(resolve_windows_interactions("desktop_clone"), [NikkeInteraction])
        self.assertEqual(resolve_windows_interactions("background_post_message"), [NikkeInteraction])
        self.assertEqual(resolve_windows_interactions("foreground_compat"), ["Pynput"])

    def test_nikke_scene_state_methods(self) -> None:
        scene = NikkeScene()
        self.assertFalse(scene.logged_in())
        self.assertIsNone(scene.in_combat())
        scene.set_logged_in(True)
        self.assertTrue(scene.logged_in())
        self.assertTrue(scene.set_in_combat())
        self.assertTrue(scene.in_combat())
        self.assertFalse(scene.set_not_in_combat())
        self.assertFalse(scene.in_combat())
        scene.mark("shop")
        scene.record_popup_dismissed()
        scene.reset()
        self.assertEqual(scene.last_scene, "unknown")
        self.assertEqual(scene.popup_dismissed_count, 0)
        self.assertIsNone(scene.in_combat())
        self.assertTrue(scene.logged_in())

    def test_nikke_interaction_timings_cursor_and_exception_cleanup(self) -> None:
        hw = _DummyHwndWindow()
        inter = NikkeInteraction(capture=_DummyCapture(), hwnd_window=hw)
        self.assertIn(inter, hw.visible_monitors)

        posted: list[tuple[int, int, int]] = []
        cursor_moves: list[tuple[int, int]] = []
        sleeps: list[float] = []
        inter.post = lambda msg, wp, lp: posted.append((msg, wp, lp))  # type: ignore[method-assign]

        # 1. 主桌面点击：使用 DESKTOP 时长且恢复光标
        clone.mark_in_clone(False)
        with (
            mock.patch("yes_nk.interaction.NikkeInteraction.GetCursorPos", return_value=(12, 34)),
            mock.patch(
                "yes_nk.interaction.NikkeInteraction.SetCursorPos",
                side_effect=lambda pt: cursor_moves.append(pt),
            ),
            mock.patch(
                "yes_nk.interaction.NikkeInteraction.time.sleep",
                side_effect=lambda s: sleeps.append(s),
            ),
        ):
            inter.click(500, 400, move_back=True)

        self.assertIn(DESKTOP_DOWN_SECONDS, sleeps)
        self.assertIn(DESKTOP_AFTER_UP_SECONDS, sleeps)
        self.assertEqual(cursor_moves[-1], (12, 34))
        self.assertEqual(posted[-1][0], WM_LBUTTONUP)

        # 2. 桌面分身点击：使用 CLONE 时长且不恢复光标
        posted.clear()
        cursor_moves.clear()
        sleeps.clear()
        clone.mark_in_clone(True)
        with (
            mock.patch("yes_nk.interaction.NikkeInteraction.GetCursorPos", return_value=(12, 34)),
            mock.patch(
                "yes_nk.interaction.NikkeInteraction.SetCursorPos",
                side_effect=lambda pt: cursor_moves.append(pt),
            ),
            mock.patch(
                "yes_nk.interaction.NikkeInteraction.time.sleep",
                side_effect=lambda s: sleeps.append(s),
            ),
        ):
            inter.click(500, 400, move_back=True)

        self.assertIn(CLONE_DOWN_SECONDS, sleeps)
        self.assertIn(CLONE_AFTER_UP_SECONDS, sleeps)
        self.assertEqual(cursor_moves, [(600, 450)])

        # 3. click 按住期间发生异常时 finally 仍必须发 WM_LBUTTONUP
        posted.clear()

        def sleep_fail_on_hold(s: float) -> None:
            if s >= DESKTOP_DOWN_SECONDS:
                raise RuntimeError("stopped mid-click")

        with (
            mock.patch("yes_nk.interaction.NikkeInteraction.GetCursorPos", return_value=(10, 20)),
            mock.patch("yes_nk.interaction.NikkeInteraction.SetCursorPos"),
            mock.patch("yes_nk.interaction.NikkeInteraction.time.sleep", side_effect=sleep_fail_on_hold),
        ):
            with self.assertRaises(RuntimeError):
                inter.click(300, 200)
        self.assertTrue(any(msg == WM_LBUTTONUP for msg, _wp, _lp in posted))

        # 4. post_swipe 滑动中断异常时 finally 仍释放左键并恢复光标
        posted.clear()
        cursor_moves.clear()
        sleep_calls = 0

        def sleep_fail_mid_swipe(_s: float) -> None:
            nonlocal sleep_calls
            sleep_calls += 1
            if sleep_calls >= 3:
                raise RuntimeError("stopped mid-swipe")

        with (
            mock.patch("yes_nk.interaction.NikkeInteraction.GetCursorPos", return_value=(99, 88)),
            mock.patch(
                "yes_nk.interaction.NikkeInteraction.SetCursorPos",
                side_effect=lambda pt: cursor_moves.append(pt),
            ),
            mock.patch("yes_nk.interaction.NikkeInteraction.time.sleep", side_effect=sleep_fail_mid_swipe),
        ):
            with self.assertRaises(RuntimeError):
                inter.post_swipe(100, 100, 300, 100, steps=4)

        self.assertTrue(any(msg == WM_LBUTTONUP for msg, _wp, _lp in posted))
        self.assertEqual(cursor_moves[-1], (99, 88))

        # 5. wait_until_idle 锁互斥检测
        locked_evt = threading.Event()
        release_evt = threading.Event()

        def hold_lock() -> None:
            with inter._input_lock:
                locked_evt.set()
                release_evt.wait(timeout=1.0)

        t = threading.Thread(target=hold_lock, daemon=True)
        t.start()
        self.assertTrue(locked_evt.wait(timeout=1.0))
        self.assertFalse(inter.wait_until_idle(timeout=0.05))
        release_evt.set()
        t.join(timeout=1.0)
        self.assertTrue(inter.wait_until_idle(timeout=0.5))

    def test_nikke_interaction_seize_esc_transient_foreground_and_restore(self) -> None:
        from yes_nk.interaction.NikkeInteraction import VK_ESCAPE

        hw = _DummyHwndWindow()
        inter = NikkeInteraction(capture=_DummyCapture(), hwnd_window=hw)

        # 1. 后台游戏窗：强拉游戏到前台 -> SendInput ESC -> 切回原前台窗口（非最小化窗口绝不 SW_RESTORE）
        state = {"fg": 999, "iconic": {101: False, 999: False}}
        calls: list[tuple[str, Any]] = []

        class _FakeUser32:
            def IsWindow(self, hwnd: int) -> int:
                return 1 if hwnd in (101, 999) else 0

            def GetForegroundWindow(self) -> int:
                return state["fg"]

            def GetWindowThreadProcessId(self, hwnd: int, _pid: Any) -> int:
                return 2000 + int(hwnd)

            def AttachThreadInput(self, cur: int, tid: int, attach: bool) -> int:
                calls.append(("attach", (cur, tid, bool(attach))))
                return 1

            def IsIconic(self, hwnd: int) -> int:
                return 1 if state["iconic"].get(int(hwnd), False) else 0

            def ShowWindow(self, hwnd: int, cmd: int) -> int:
                calls.append(("show", (int(hwnd), int(cmd))))
                return 1

            def BringWindowToTop(self, hwnd: int) -> int:
                calls.append(("top", int(hwnd)))
                return 1

            def SetForegroundWindow(self, hwnd: int) -> int:
                calls.append(("fg", int(hwnd)))
                state["fg"] = int(hwnd)
                return 1

            def SetFocus(self, hwnd: int) -> int:
                calls.append(("focus", int(hwnd)))
                return 1

        class _FakeKernel32:
            def GetCurrentThreadId(self) -> int:
                return 1000

        inter.user32 = _FakeUser32()
        inter.kernel32 = _FakeKernel32()
        sent_keys: list[tuple[int, float]] = []

        def fake_send_kbd(vk: int, down_time: float = 0.05) -> bool:
            # 发键瞬间前台必须是游戏窗口 101
            self.assertEqual(state["fg"], 101)
            sent_keys.append((vk, down_time))
            return True

        with (
            mock.patch.object(inter, "_send_keyboard_input", side_effect=fake_send_kbd),
            mock.patch("yes_nk.interaction.NikkeInteraction.time.sleep"),
        ):
            inter.send_key("ESC")

        self.assertEqual(len(sent_keys), 1)
        self.assertEqual(sent_keys[0][0], VK_ESCAPE)
        self.assertEqual(state["fg"], 999)  # 已切回原前台窗口
        self.assertNotIn(("show", (999, 9)), calls)  # 最大化/正常原窗口不调用 SW_RESTORE
        self.assertEqual([c for c in calls if c[0] == "fg"], [("fg", 101), ("fg", 999)])

        # 2. 最小化游戏窗且 SendInput 抛异常时：先 SW_RESTORE 激活游戏，异常后 finally 仍切回原前台窗口
        calls.clear()
        state["fg"] = 999
        state["iconic"][101] = True
        with (
            mock.patch.object(inter, "_send_keyboard_input", side_effect=RuntimeError("send boom")),
            mock.patch("yes_nk.interaction.NikkeInteraction.time.sleep"),
        ):
            with self.assertRaises(RuntimeError):
                inter.send_foreground_esc()

        self.assertIn(("show", (101, 9)), calls)
        self.assertEqual(state["fg"], 999)

        # 3. 已经在前台时不重复强拉切换
        calls.clear()
        sent_keys.clear()
        state["fg"] = 101
        with (
            mock.patch.object(inter, "_send_keyboard_input", side_effect=fake_send_kbd),
            mock.patch("yes_nk.interaction.NikkeInteraction.time.sleep"),
        ):
            ok = inter.send_foreground_esc()
        self.assertTrue(ok)
        self.assertEqual(len(sent_keys), 1)
        self.assertEqual([c for c in calls if c[0] == "fg"], [])

    def test_hdr_wgc_lut_and_rgba_to_bgra(self) -> None:
        white = 3.0  # 240 nits
        lut = hdr_wgc.srgb_lut_for_float16(white)
        self.assertEqual(lut.dtype, np.uint8)
        self.assertEqual(lut.shape, (65536,))

        # Float16 RGBA: (0.0, 1.5, 3.0, 1.0) and (5.0, NaN, -1.0, 1.0)
        f16 = np.array(
            [
                [[0.0, 1.5, 3.0, 1.0], [5.0, float("nan"), -1.0, 1.0]],
            ],
            dtype=np.float16,
        )
        raw_u16 = f16.view(np.uint16)
        bgra = hdr_wgc.float16_rgba_to_bgra(raw_u16, lut)
        self.assertEqual(bgra.shape, (1, 2, 4))
        self.assertEqual(bgra.dtype, np.uint8)

        # 像素 (0,0): R=0.0->0, G=1.5(linear 0.5)->~188, B=3.0(white)->255 => BGRA=(255, ~188, 0, 255)
        self.assertEqual(int(bgra[0, 0, 0]), 255)
        self.assertEqual(int(bgra[0, 0, 1]), 188)
        self.assertEqual(int(bgra[0, 0, 2]), 0)
        self.assertEqual(int(bgra[0, 0, 3]), 255)

        # 像素 (0,1): R=5.0(>white)->255, G=NaN->0, B=-1.0->0 => BGRA=(0, 0, 255, 255)
        self.assertEqual(list(bgra[0, 1]), [0, 0, 255, 255])

    def test_windows_graphics_resize_gate_and_frame_checks(self) -> None:
        gate = windows_graphics.ResizeStabilityGate(delay_seconds=0.8)
        self.assertFalse(gate.observe((1920, 1080), 0.0))
        self.assertFalse(gate.observe((1600, 900), 0.5))
        self.assertFalse(gate.observe((1600, 900), 1.2))
        self.assertTrue(gate.observe((1600, 900), 1.31))
        gate.clear()
        self.assertFalse(gate.active)

        class _Size:
            Width = 1920
            Height = 1080

        self.assertTrue(windows_graphics._valid_capture_size((1280, 720)))
        self.assertTrue(windows_graphics._valid_capture_size(_Size()))
        self.assertFalse(windows_graphics._valid_capture_size((1279, 720)))

        blank_bgra = np.zeros((16, 16, 4), dtype=np.uint8)
        blank_bgra[:, :, 3] = 255
        self.assertFalse(windows_graphics._frame_has_visible_pixels(blank_bgra))
        self.assertFalse(windows_graphics._frame_has_visible_pixels(None))
        visible = np.zeros((16, 16, 4), dtype=np.uint8)
        visible[0, 0, 1] = 10
        self.assertTrue(windows_graphics._frame_has_visible_pixels(visible))

    def test_ocr_memory_cap_patch(self) -> None:
        class _FakeCore:
            def __init__(self) -> None:
                self.calls: list[tuple[object, object, object]] = []

            def compile_model(self, model, device_name=None, config=None):
                self.calls.append((model, device_name, config))
                return "COMPILED"

        ocr_memory.patch_core_compile_model(_FakeCore)
        ocr_memory.patch_core_compile_model(_FakeCore)  # idempotent

        core = _FakeCore()
        core.compile_model("m1", "CPU")
        core.compile_model("m2", "CPU", {"CPU_RUNTIME_CACHE_CAPACITY": 25})
        core.compile_model("m3", "GPU", {})

        self.assertEqual(
            core.calls[0],
            ("m1", "CPU", {ocr_memory.CACHE_CAPACITY_KEY: ocr_memory.CPU_RUNTIME_CACHE_CAPACITY}),
        )
        self.assertEqual(core.calls[1], ("m2", "CPU", {ocr_memory.CACHE_CAPACITY_KEY: 25}))
        self.assertEqual(core.calls[2], ("m3", "GPU", {}))

    def test_safe_json_and_single_instance_and_keep_awake_and_startup_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg_file = tmp_path / "settings.json"
            payload = {"开关": True, "列表": [1, 2, 3]}
            self.assertTrue(safe_json.write_json_file(cfg_file, payload))
            self.assertEqual(safe_json.read_json_file(cfg_file), payload)

            # 写入半截坏字节，read_json_file 应备份 .corrupt 并返回 None
            cfg_file.write_bytes(b'{"broken": "\xe4\xb8')
            self.assertIsNone(safe_json.read_json_file(cfg_file))
            self.assertTrue((tmp_path / "settings.json.corrupt").exists())

            # _ascii_root + report_startup_error 测试
            root_pyappify = main_mod._ascii_root(
                r"D:\中文\data\apps\yes-nk\working",
                r"D:\中文\python\python.exe",
            )
            self.assertEqual(root_pyappify, r"D:\中文")

            try:
                raise ValueError("boom-during-startup")
            except ValueError:
                err_path = main_mod.report_startup_error(
                    logs_dir=tmp_path / "logs",
                    show_dialog=False,
                )
            self.assertIsNotNone(err_path)
            assert err_path is not None
            self.assertIn("ValueError: boom-during-startup", Path(err_path).read_text(encoding="utf-8"))

        # single_instance 互斥锁状态流转
        registry: dict[str, int] = {}

        def fake_create(name: str) -> tuple[int, int]:
            if name in registry:
                return 999, single_instance.ERROR_ALREADY_EXISTS
            registry[name] = 1
            return 100, 0

        def fake_close(_h: int) -> None:
            return None

        self.assertTrue(single_instance.acquire(create=fake_create, close=fake_close, sleep=lambda _s: None, folder="C:\\game"))
        # 模拟另一进程读取同一互斥名
        single_instance._handle = None
        self.assertFalse(single_instance.acquire(create=fake_create, close=fake_close, sleep=lambda _s: None, folder="C:\\game"))
        registry.clear()
        self.assertTrue(single_instance.acquire(create=fake_create, close=fake_close, sleep=lambda _s: None, folder="C:\\game"))
        single_instance.release()

        shown_boxes: list[str] = []
        single_instance.show_existing(
            front=lambda: False,
            in_clone=lambda: True,
            message_box=lambda txt: shown_boxes.append(txt),
        )
        self.assertEqual(shown_boxes, [])
        single_instance.show_existing(
            front=lambda: False,
            in_clone=lambda: False,
            message_box=lambda txt: shown_boxes.append(txt),
        )
        self.assertEqual(shown_boxes, [single_instance.ALREADY_OPEN])

        # keep_awake 三状态映射
        self.assertEqual(keep_awake.level_for(True, False, False), keep_awake.DISPLAY)
        self.assertEqual(keep_awake.level_for(True, True, False), keep_awake.NONE)
        self.assertEqual(keep_awake.level_for(False, False, True), keep_awake.SYSTEM)
        self.assertEqual(keep_awake.level_for(False, False, False), keep_awake.NONE)

    def test_runtime_env_keeps_project_root_first_and_launcher_exists(self) -> None:
        from yes_nk.compat.runtime_env import ensure_ok_runtime_on_path

        ensure_ok_runtime_on_path()
        root = Path(__file__).resolve().parent.parent
        self.assertEqual(Path(main_mod.__file__).resolve(), (root / "main.py").resolve())
        self.assertTrue((root / "tools" / "YesNkLauncher.cs").is_file())
        self.assertTrue((root / "YES-NK.exe").is_file())

    def test_cn_nikke_window_matching_game_path_and_clone_dpi(self) -> None:
        from yes_nk import config as cfg_mod
        from yes_nk import game_path
        from yes_nk.gui.controller import DesktopClientController

        win_cfg = config["windows"]
        self.assertTrue(callable(win_cfg["calculate_pc_exe_path"]))
        self.assertIsNone(win_cfg["hwnd_class"])
        self.assertIsNone(cfg_mod.resolve_windows_title_filter(""))
        self.assertIsNone(cfg_mod.resolve_windows_title_filter("NIKKE"))
        self.assertIsNone(cfg_mod.resolve_windows_title_filter("胜利女神：新的希望"))
        self.assertEqual(cfg_mod.resolve_windows_title_filter("NIKKE-Custom"), "NIKKE-Custom")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_exe = tmp_path / "nikke.exe"
            fake_exe.write_bytes(b"MZ")
            uninstaller_exe = tmp_path / "胜利女神：新的希望卸载.exe"
            uninstaller_exe.write_bytes(b"MZ")
            missing_exe = tmp_path / "missing" / "nikke.exe"

            self.assertEqual(game_path._existing_exe_file([uninstaller_exe, fake_exe]), str(fake_exe))
            self.assertEqual(game_path._existing_exe_file([uninstaller_exe], allow_custom_exe_name=True), "")

            with mock.patch.dict(os.environ, {"YES_NK_GAME_PATH": str(fake_exe)}):
                self.assertEqual(game_path.calculate_pc_exe_path(None), str(fake_exe))

            with mock.patch.dict(os.environ, {"YES_NK_GAME_PATH": str(missing_exe)}):
                with mock.patch.object(game_path, "find_running_game_path", return_value=""):
                    with mock.patch.object(game_path, "_configured_override_path", return_value=""):
                        with mock.patch.object(game_path, "_registry_candidates", return_value=[]):
                            with mock.patch.object(game_path, "_common_candidates", return_value=[]):
                                self.assertIsNone(game_path.calculate_pc_exe_path(None))

            cfg_file = tmp_path / "yes_nk_config.json"
            cfg_file.write_text('{"client": {"windowTitle": "NIKKE"}}', encoding="utf-8")
            ctrl = DesktopClientController(config_path=cfg_file)
            self.assertEqual(ctrl.state.window_title, "")

        root = Path(__file__).resolve().parent.parent
        cs_bytes = (root / "tools" / "clone_desktop" / "CloneDesktop.cs").read_bytes()
        self.assertTrue(cs_bytes.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(cs_bytes.count(b"\n"), cs_bytes.count(b"\r\n"))
        cs_text = cs_bytes.decode("utf-8-sig")
        self.assertIn("SetProcessDpiAwarenessContext", cs_text)
        self.assertIn("SetProcessDPIAware", cs_text)
        self.assertIn("DesktopScaleFactor", cs_text)
        self.assertIn("DeviceScaleFactor", cs_text)

    def test_windows_graphics_cross_thread_close_and_bitblt_zero_hwnd(self) -> None:
        import logging
        from yes_nk.compat import bitblt_gdi

        # 1. WGC 跨线程 close 自动派发到工作线程，并安全兜底 0x8001010E (RPC_E_WRONG_THREAD)
        close_threads: list[int] = []
        mode = {"raise_wrong_thread": False}

        class _FakeWGC:
            def __init__(self) -> None:
                self.lock = threading.RLock()
                self.hwnd_window = None
                self.frame_pool = None
                self.session = None
                self.item = object()
                self.contexts = {"x": 1}
                self.capture_hwnd = 123
                self.capture_target_signature = (123,)

            def start_or_stop(self, capture_cursor: bool = False) -> bool:
                _ = capture_cursor
                self.frame_pool = object()
                self.session = object()
                return True

            def frame_arrived_callback(self, *args) -> None:
                _ = args

            def close(self) -> None:
                close_threads.append(threading.get_ident())
                if mode["raise_wrong_thread"]:
                    err = OSError("RPC_E_WRONG_THREAD")
                    err.winerror = -2147417842
                    raise err
                self.frame_pool = None
                self.session = None

        windows_graphics.patch_windows_graphics_capture_class(_FakeWGC)
        cap = _FakeWGC()
        main_tid = threading.get_ident()
        start_tid: list[int] = []

        def _start_worker() -> None:
            start_tid.append(threading.get_ident())
            cap.start_or_stop()

        t_start = threading.Thread(target=_start_worker)
        t_start.start()
        t_start.join(timeout=2.0)
        self.assertEqual(cap._ok_nk_capture_thread_id, start_tid[0])

        # 主线程调用 stable_close：应派发到独立线程而非 main_tid
        cap.close()
        self.assertEqual(len(close_threads), 1)
        self.assertNotEqual(close_threads[0], main_tid)
        self.assertIsNone(cap._ok_nk_capture_thread_id)
        self.assertIsNone(cap.frame_pool)

        # 同线程抛出 0x8001010E 时不崩溃且清空引用
        mode["raise_wrong_thread"] = True
        cap.start_or_stop()
        cap.close()
        self.assertIsNone(cap.frame_pool)
        self.assertIsNone(cap.session)
        self.assertIsNone(cap.item)
        self.assertEqual(cap.contexts, {})
        self.assertEqual(cap.capture_hwnd, 0)

        # 2. bitblt_gdi hwnd=0 / w=0 / h=0 不产生 ERROR 日志
        with mock.patch.object(bitblt_gdi, "logger") as mock_logger:
            res = bitblt_gdi.capture_by_bitblt(object(), 0, 0, 0, 0, 0, False)
        self.assertIsNone(res)
        mock_logger.error.assert_not_called()
        mock_logger.debug.assert_called_once()


if __name__ == "__main__":
    unittest.main()
