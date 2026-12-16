"""Regression tests for the Windows compatibility layer. No real desktop changes."""

import ctypes
import io
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, Mock, call, patch

from yes_nk.compat.runtime_env import ensure_ok_runtime_on_path

ensure_ok_runtime_on_path()

from yes_nk.capture import hdr_wgc as hdr
from yes_nk.compat import (
    elevate, main_window_geometry as geometry, ocr_cpu_isa, qt_messages,
    quiet_scheduled_open, real_pc_guard, start_watchdog as watchdog,
    startup_speed, taskbar_icon, tray_ghost, wegame_guard, windows_graphics as wgc,
)
from yes_nk.utils import desktop_clone as clone


class CaptureTests(unittest.TestCase):
    def capture(self, *frames):
        return NS(lock=threading.RLock(), exit_event=threading.Event(),
                  last_size=(1280, 720), frame_pool=NS(TryGetNextFrame=Mock(side_effect=frames)),
                  convert_dx_frame=Mock(return_value="picture"), reset_framepool=Mock())

    def test_pull_drains_old_frames_and_skips_null_pointer(self):
        old, fresh = (NS(ContentSize=(1280, 720), Close=Mock()) for _ in range(2))
        cap = self.capture(old, ctypes.c_void_p(), fresh)
        self.assertTrue(hdr.HdrAwareWindowsGraphicsCapture.pull_frames)
        self.assertEqual(wgc.pull_frame(cap), "picture")
        old.Close.assert_called_once()
        fresh.Close.assert_called_once()
        cap.convert_dx_frame.assert_called_once_with(fresh)
        self.assertIsNone(wgc._real_frame(None))

    def test_pull_dispatch_and_no_hardware_start(self):
        class Capture:
            pull_frames = True
            def __init__(self):
                self.lock = threading.RLock()
                self.frame_pool = None
            def start_or_stop(self, capture_cursor=False):
                raise AssertionError("callback mode")
            def _do_get_frame(self):
                raise AssertionError("callback mode")
            def close(self):
                pass

        wgc.patch_windows_graphics_capture_class(Capture)
        wgc.patch_windows_graphics_capture_class(Capture)
        cap = Capture()
        with patch.object(wgc, "start_or_stop_pull", return_value=True), \
             patch.object(wgc, "pull_do_get_frame", return_value=42):
            self.assertTrue(cap.start_or_stop())
            self.assertEqual(cap._do_get_frame(), 42)
        cap.exit_event = threading.Event()
        cap.exit_event.set()
        self.assertFalse(wgc.start_or_stop_pull(cap))

    def test_close_before_rebuild_preserves_device_request(self):
        events = []
        frame = NS(ContentSize=(1280, 720), Close=lambda: events.append("closed"))
        cap = self.capture(frame)

        def convert(_):
            wgc.request_reset_after_frame(cap, (1280, 720), True)
            wgc.request_reset_after_frame(cap, (1920, 1080))
            self.assertEqual(events, [])

        cap.convert_dx_frame = convert
        cap.reset_framepool.side_effect = lambda *args: events.append((cap.lock._is_owned(), args))
        self.assertEqual(wgc.process_next_frame(cap, True), (True, None))
        self.assertEqual(events, ["closed", (True, ((1920, 1080), True))])
        self.assertFalse(wgc.apply_pending_reset(cap))

    def test_legacy_converter_reset_is_deferred(self):
        events = []
        class Capture:
            def __init__(self):
                self.lock = threading.RLock()
                self.exit_event = threading.Event()
                self.last_size = (1280, 720)
                frame = NS(ContentSize=self.last_size, Close=lambda: events.append("close"))
                self.frame_pool = NS(TryGetNextFrame=lambda: frame)

            def start_or_stop(self, capture_cursor=False):
                return True

            def close(self):
                pass

            def convert_dx_frame(self, frame):
                self.reset_framepool(frame.ContentSize, True)

            def reset_framepool(self, size, reset_device=False):
                events.append(("reset", reset_device))

        wgc.patch_windows_graphics_capture_class(Capture)
        wgc.process_next_frame(Capture(), True)
        self.assertEqual(events, ["close", ("reset", True)])

    def test_resize_waits_until_stable_and_both_frames_closed(self):
        events = []
        frame = NS(ContentSize=(1920, 1080), Close=lambda: events.append("closed"))
        cap = self.capture(frame, frame)
        cap.reset_framepool.side_effect = lambda size: events.append(wgc._capture_size(size))
        graphics = NS(SizeInt32=lambda *size: size)
        with patch.dict(sys.modules, {"ok.rotypes.Windows.Graphics": graphics}), \
             patch.object(wgc.time, "monotonic", side_effect=[1, 2]):
            wgc.process_next_frame(cap, True)
            wgc.process_next_frame(cap, True)
        self.assertEqual(events, ["closed", "closed", (1920, 1080)])
        cap.convert_dx_frame.assert_not_called()

    def texture(self):
        class Desc(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint) for name in ("Format", "Width", "Height")]

        desc = Desc(87, 2, 2)
        tex, surface = Mock(), Mock()
        tex.GetDesc.return_value = desc
        surface.astype.return_value.GetInterface.return_value.astype.return_value = tex
        size = NS(Width=2, Height=2)
        cap = object.__new__(hdr.HdrAwareWindowsGraphicsCapture)
        cap.dxdevice, cap.immediatedc, cap.d3d11 = Mock(), Mock(), Mock()
        cap.IDirect3DDxgiInterfaceAccess = object()
        cap.last_size, cap.cputex, cap._cputex_key = size, None, None
        cap._stale_surface_frames = 0
        cap._ok_nk_pending_reset = None
        return cap, desc, NS(ContentSize=size, Surface=surface), tex

    def test_texture_reallocated_on_size_and_pitch_checked_before_read(self):
        cap, desc, frame, tex = self.texture()
        with patch.object(hdr.np.ctypeslib, "as_array") as read:
            for width, fmt, pitch, data in [(2, 87, 7, 1), (3, 87, 8, None), (3, 10, 15, 1)]:
                desc.Width, desc.Format = width, fmt
                cap.immediatedc.Map.return_value = NS(pData=data, RowPitch=pitch)
                self.assertIsNone(cap.convert_dx_frame(frame))
                self.assertEqual(cap._cputex_key, (fmt, width, 2))
            read.assert_not_called()
        self.assertEqual(cap.dxdevice.CreateTexture2D.call_count, 3)
        self.assertEqual(cap.immediatedc.Unmap.call_count, 3)
        self.assertEqual(tex.Release.call_count, 3)

    def test_stale_surface_threshold(self):
        cap, desc, frame, tex = self.texture()
        desc.Height = 1
        for n in range(3):
            self.assertIsNone(cap.convert_dx_frame(frame))
            self.assertEqual(bool(cap._ok_nk_pending_reset), n == 2)
        cap.immediatedc.Map.assert_not_called()
        self.assertEqual(tex.Release.call_count, 3)


class CloneTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        names = ["JOB_FILE", "STATUS_FILE", "LIVE_FILE", "STARTUP_PAUSE_FILE",
                 "LAUNCH_RESULT", "CONTROL_FILE", "END_REQUEST"]
        paths = {name: folder / getattr(clone, name).name for name in names}
        self.enterContext(patch.multiple(clone, DATA_DIR=folder, **paths))
        self.addCleanup(clone.mark_in_clone, None)

    def test_clone_flag_and_console_precedence(self):
        args = ["main.py", "--in-clone", "--debug", "--in-clone"]
        with patch.dict(os.environ), patch.object(clone, "_console_session", return_value=1), \
             patch.object(clone, "_session_of", return_value=1) as session:
            self.assertTrue(clone.take_clone_flag(args))
            self.assertEqual(args, ["main.py", "--debug"])
            self.assertEqual(os.environ["YES_NK_IN_CLONE"], "1")
            clone.mark_in_clone(None)
            self.assertFalse(clone.in_clone())
            session.return_value = 7
            clone.mark_in_clone(None)
            self.assertTrue(clone.in_clone())
            clone.mark_in_clone(False)
            self.assertFalse(clone.in_clone())

    def test_registry_pause_restore_keeps_manual_changes_and_retries(self):
        values = {"enabled": b"\x02", "disabled": b"\x03", "changed": b"\x06"}
        entries = [("HKCU", "Run", name, "C:/Apps/app.exe")
                   for name in [*values, "unset"]]
        entries.append(("HKLM", "Run", "game", "C:/Apps/nikke.exe"))
        registry = MagicMock()
        def read(key, name):
            if name not in values:
                raise FileNotFoundError
            return values[name], 3

        registry.QueryValueEx.side_effect = read
        registry.SetValueEx.side_effect = lambda key, n, _, kind, v: values.update({n: v})
        registry.DeleteValue.side_effect = lambda key, n: values.pop(n)
        with patch.dict(sys.modules, {"winreg": registry}), \
             patch.object(clone, "_startup_entries", return_value=entries):
            self.assertEqual(clone.pause_startup_programs(), ["enabled", "changed", "unset"])
            self.assertFalse(clone.startup_on(values["enabled"]))
            self.assertEqual(len(values["unset"]), 12)
            values["changed"] = b"\x07"
            registry.DeleteValue.side_effect = PermissionError()
            self.assertEqual(clone.restore_paused_startup(), ["enabled"])
            self.assertTrue(clone.STARTUP_PAUSE_FILE.exists())
            registry.DeleteValue.side_effect = lambda key, n: values.pop(n)
            with patch.object(clone, "viewer_running", return_value=False), \
                 patch.object(clone.time, "time", return_value=time.time() + 40):
                self.assertEqual(clone.restore_paused_startup_when_done(), ["unset"])
            self.assertFalse(clone.STARTUP_PAUSE_FILE.exists())
        self.assertEqual(values, {"enabled": b"\x02", "disabled": b"\x03", "changed": b"\x07"})

    def test_shortcut_discovery(self):
        folder = clone.DATA_DIR / r"Microsoft\Windows\Start Menu\Programs\Startup"
        folder.mkdir(parents=True)
        (folder / "test.lnk").touch()
        with patch.dict(os.environ, APPDATA=str(clone.DATA_DIR), PROGRAMDATA=str(folder)), \
             patch.dict(sys.modules, {"winreg": NS(HKEY_CURRENT_USER=1, HKEY_LOCAL_MACHINE=2,
                                                  OpenKey=Mock(side_effect=FileNotFoundError))}), \
             patch.object(clone, "_shortcut_target", return_value="app.exe"):
            self.assertEqual(clone.startup_programs(), {"app.exe"})

    def test_remote_respawn_and_session_isolation(self):
        own, desktop = Mock(), Mock()
        for pid, proc in enumerate((own, desktop), 1):
            proc.info = {"pid": pid, "name": "GameViewerServer.exe", "exe": "D:/UU/GameViewerServer.exe"}
        with patch.object(clone, "in_clone", return_value=True), \
             patch.object(clone, "_session_of", side_effect=lambda pid: 1 if pid == 2 else 7), \
             patch.dict(sys.modules, {"psutil": NS(process_iter=lambda _: [desktop, own])}), \
             patch.multiple(clone, _remote_closed_at={}, remote_tools_left_open=set()):
            left = []
            for _ in range(4):
                clone.close_remote_tools(left)
            self.assertEqual(left, ["gameviewerserver.exe"])
            self.assertEqual(own.terminate.call_count, 2)
            desktop.terminate.assert_not_called()
            self.assertFalse(clone._remote_respawned("gameviewer", time.time() + 181))
        for tool in ("ToDesk", "SunloginClient", "RustDesk", "AnyDesk", "TeamViewer",
                     "Parsec", "Sunshine", "RayLink", "UURemote"):
            self.assertTrue(clone.remote_tool(tool + ".exe"))
        self.assertFalse(clone.remote_tool("nikke.exe"))

    def test_startup_process_parent_and_session(self):
        app = Mock()
        app.info = {"pid": 33, "name": "app.exe", "exe": "app.exe"}
        app.children.return_value = []
        with patch.object(clone, "in_clone", return_value=True), \
             patch.object(clone, "_session_of", return_value=7), \
             patch.object(clone, "_sign_in_tasks_once", return_value=set()), \
             patch.object(clone, "startup_programs", return_value={"app.exe"}), \
             patch.dict(sys.modules, {"psutil": NS(process_iter=lambda _: [app])}):
            app.parent.return_value.name.return_value = "wegame.exe"
            self.assertEqual(clone.close_startup_programs(), [])
            app.parent.return_value.name.return_value = "explorer.exe"
            self.assertEqual(clone.close_startup_programs(), ["app.exe"])
            app.terminate.assert_called_once()

    def test_atomic_job_live_and_status(self):
        clone.request_job("日常", record_frames=True)
        self.assertEqual(clone.take_job()["task"], "日常")
        self.assertIsNone(clone.take_job())
        clone.write_live(b"jpeg")
        self.assertEqual(clone.LIVE_FILE.read_bytes(), b"jpeg")
        now = time.time()
        clone.write_status({"at": now})
        self.assertEqual(clone.read_status(since=now), {"at": now})
        self.assertIsNone(clone.read_status(since=now + 1))
        for stamp in (now - 6, None, "nan", "bad"):
            clone.write_status({"at": stamp})
            self.assertIsNone(clone.read_status())
        config = NS(config_file=clone.STATUS_FILE, verify_config=Mock(), default={})
        self.assertTrue(clone.reload_config(config))
        config.verify_config.assert_called_once_with({"at": "bad"}, {})

    def test_failed_open_rolls_back_and_removes_old_control(self):
        clone.send_control("stop")
        with patch.multiple(clone, viewer_running=lambda: False, in_clone=lambda: False,
                            update_viewer=Mock(), write_startup_list=Mock(), saved_sign_in=lambda: True,
                            pause_startup_programs=lambda: ["app"], is_admin=lambda: True, open_paused=[],
                            open_failure={}), patch.object(clone, "restore_paused_startup") as restore, \
             patch.object(clone.subprocess, "Popen", side_effect=OSError), \
             patch("yes_nk.utils.tray_mode", NS(sync_viewer=Mock()), create=True):
            self.assertFalse(clone.open_viewer(launch_tool=False))
            restore.assert_called_once()
            self.assertFalse(clone.CONTROL_FILE.exists())

    def test_end_removes_icon_before_termination(self):
        events = []
        viewer = NS(pid=23, terminate=lambda: events.append("terminate"), wait=Mock())
        with patch.object(clone, "_viewer_processes", return_value=[viewer]), \
             patch.object(clone, "child_session_id", return_value=None), \
             patch.object(tray_ghost, "remove_tray_icons", side_effect=events.append):
            self.assertTrue(clone.end_clone())
        self.assertEqual(events, [23, "terminate"])


class CompatTests(unittest.TestCase):
    def test_taskbar_window_properties_icons_and_qt(self):
        root = Path(__file__).resolve().parents[1]
        props = taskbar_icon.window_properties(root)
        self.assertEqual(props[-1], ("System.AppUserModel.ID", taskbar_icon.APP_USER_MODEL_ID))
        self.assertIn("YES-NK", props[1][1])
        self.assertIn("icon.ico,0", props[2][1])
        window, qt, api, shell = Mock(), Mock(), Mock(), Mock()
        window.winId.return_value = 55
        api.LoadImageW.side_effect = [1, 2]
        with patch.dict(sys.modules, {"PySide6.QtWidgets": NS(QApplication=qt),
                                      "PySide6.QtGui": NS(QIcon=lambda p: p),
                                      "win32com.propsys": NS(propsys=shell),
                                      "pythoncom": NS(VT_LPWSTR=31)}), \
             patch.object(ctypes, "windll", NS(user32=api), create=True):
            self.assertTrue(taskbar_icon.apply_to_main_window(window, root))
        qt.setWindowIcon.assert_called_once()
        window.setWindowIcon.assert_called_once()
        shell.SHGetPropertyStoreForWindow.return_value.Commit.assert_called_once()
        self.assertEqual(api.SendMessageW.call_args_list, [call(55, 128, 1, 1), call(55, 128, 0, 2)])

    def test_geometry_fit_offscreen_and_timer_flush(self):
        self.assertEqual(geometry.fit_first_open_size(1600, 1000, 700, 480, 1000, 800), (920, 736))
        config = dict(window_x=-1400, window_y=0, window_width=800, window_height=600)
        self.assertFalse(geometry.forget_off_screen_position(config, [(-1500, 0, 1500, 900)]))
        self.assertTrue(geometry.forget_off_screen_position(config, [(0, 0, 1500, 900)]))
        self.assertEqual(config["window_x"], 0)
        class Window:
            moveEvent = resizeEvent = closeEvent = eventFilter = Mock()
            update_ok_config = Mock()

        timer = Mock()
        factory = Mock(return_value=timer)
        geometry.patch_main_window_geometry_events(Window, factory)
        win = Window()
        win.moveEvent(None)
        win.resizeEvent(None)
        factory.assert_called_once_with(win)
        timer.setInterval.assert_called_once_with(500)
        timer.timeout.connect.assert_called_once_with(win.update_ok_config)
        self.assertEqual(timer.start.call_count, 2)
        win.update_ok_config.assert_not_called()
        win.closeEvent(None)
        timer.stop.assert_called_once()
        win.update_ok_config.assert_called_once()

    def test_qt_deduplication_and_fatal_flush(self):
        log = Mock()
        crash = io.StringIO()
        with patch.dict(qt_messages._state, installed=False, seen=set()), \
             patch.object(qt_messages, "_logger", return_value=log), \
             patch("PySide6.QtCore.qInstallMessageHandler") as install:
            from PySide6.QtCore import QtMsgType
            self.assertTrue(qt_messages.install(crash))
            self.assertTrue(qt_messages.install(crash))
            install.assert_called_once()
            handler = install.call_args.args[0]
            for _ in range(2):
                handler(QtMsgType.QtCriticalMsg, None, "critical")
                handler(QtMsgType.QtWarningMsg, None, "repeat")
            log.error.assert_called_once()
            log.warning.assert_called_once()
            for i in range(205):
                qt_messages.handle("warning", str(i))
            self.assertEqual(len(qt_messages._state["seen"]), 200)
            handler(QtMsgType.QtFatalMsg, NS(file="paint", line=7), "aborted")
            self.assertIn("aborted (paint:7)", crash.getvalue())

    def test_tray_icon_ids(self):
        delete = Mock(side_effect=lambda hwnd, uid: uid in (0, 20))
        self.assertEqual(tray_ghost.remove_tray_icons(42, lambda pid: [pid], delete), 2)
        self.assertEqual(delete.call_args_list, [call(42, uid) for uid in range(21)])

    def test_isa_override_and_clone_admin(self):
        env = {}
        self.assertTrue(ocr_cpu_isa.install_no_amx_cap(env))
        self.assertEqual(env["ONEDNN_MAX_CPU_ISA"], "AVX512_CORE_FP16")
        env["ONEDNN_MAX_CPU_ISA"] = "AVX2"
        self.assertFalse(ocr_cpu_isa.install_no_amx_cap(env))
        controller = NS(is_admin=lambda: False)
        with patch.dict(elevate._warned, done=False):
            log = Mock()
            elevate.allow_game_start_in_clone(controller, Mock(side_effect=[False, True, True]), log)
            self.assertFalse(controller.is_admin())
            self.assertTrue(controller.is_admin())
            self.assertTrue(controller.is_admin())
            log.assert_called_once()

    def test_real_pc_guard_intercepts_input_registry_files_and_programs(self):
        for name in ("nikke.exe", "WeGame.exe", "YES-NK.exe", "CloneDesktop.exe"):
            self.assertTrue(real_pc_guard.dangerous_command([name]))
        self.assertIsNone(real_pc_guard.dangerous_command(["python", "-V"]))
        with patch.object(real_pc_guard, "_blocked", []):
            target = Mock()
            real_pc_guard._Guarded(target, "user32", "SendInput")(1)
            with self.assertRaises(PermissionError):
                real_pc_guard._Guarded(target, "winreg", "SetValueEx")(0, "Run")
            self.assertEqual(len(real_pc_guard.blocked_calls()), 2)
            target.assert_not_called()
        roots = real_pc_guard.protected_roots()
        with patch.object(real_pc_guard, "_protected_roots", roots):
            self.assertEqual(real_pc_guard.protected_path(clone.STATUS_FILE).name, "yes-nk")

    def test_qss_cache_theme_color_font_and_dark_mode(self):
        import qfluentwidgets.common.style_sheet as style
        read = Mock(return_value="template")
        render = Mock(side_effect=["light", "dark", "blue", "font"])
        dark = Mock(return_value=False)
        color = Mock()
        color.rgba.return_value = 1
        fonts = ["A"]
        config = NS(_cfg=NS(themeColor=1), fontFamilies=2, get={1: color, 2: fonts}.get)
        with patch.multiple(style, getStyleSheetFromFile=read, renderQss=render, qconfig=config,
                            isDarkTheme=dark, create=True, **{startup_speed.PATCH_MARKER: False}):
            startup_speed.install_qss_cache()
            startup_speed.install_qss_cache()
            for _ in range(2):
                self.assertEqual(style.renderQss(style.getStyleSheetFromFile("qss")), "light")
            dark.return_value = True
            self.assertEqual(style.renderQss("template"), "dark")
            color.rgba.return_value = 2
            self.assertEqual(style.renderQss("template"), "blue")
            fonts.append("B")
            self.assertEqual(style.renderQss("template"), "font")
            read.assert_called_once()

    def test_scheduled_open_is_lazy(self):
        with patch("yes_nk.utils.scheduled_start", NS(launched_by_schedule=True), create=True):
            self.assertTrue(quiet_scheduled_open.scheduled())
        with patch("yes_nk.utils.scheduled_start", None, create=True):
            self.assertFalse(quiet_scheduled_open.scheduled())


class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.ctrl = NS(start_timeout=120, exit_event=threading.Event(), starting=True)
        self.run = watchdog.StartRun(self.ctrl, None, False)
        self.ctrl._ok_nk_start_run = self.run
        self.enterContext(patch.dict(watchdog._runs, {self.run.thread_ident: self.run}))
        self.signals = self.enterContext(patch.object(watchdog, "_real_communicate")).return_value

    def test_nested_timeout_and_other_thread_stack(self):
        with patch.object(watchdog, "monotonic", return_value=10):
            self.run.enter(watchdog.STEP_READY)
            self.run.enter(watchdog.STEP_CAPTURE)
            self.assertIsNone(self.run.stuck_step(40))
            self.assertEqual(self.run.stuck_step(41), (watchdog.STEP_CAPTURE, 31))
            self.run.leave(watchdog.STEP_CAPTURE)
            self.assertIsNone(self.run.stuck_step(41))
        stacks = watchdog.other_threads_stacks(12, {12: sys._getframe(), 13: sys._getframe()})
        self.assertIn("[13]", stacks)
        self.assertNotIn("[12]", stacks)

    def test_cancel_interrupts_sleep_and_suppresses_late_signal(self):
        self.run.enter(watchdog.STEP_WINDOW)
        self.assertTrue(watchdog.cancel_start(self.ctrl))
        self.assertFalse(watchdog.start_in_progress(self.ctrl))
        clock = Mock()
        with self.assertRaises(watchdog.StartAbandoned):
            watchdog._CancellableTime(clock).sleep(120)
        clock.sleep.assert_not_called()
        signal = Mock()
        watchdog._StartingSignal(signal).emit(True, "late")
        signal.emit.assert_not_called()
        self.signals.starting_emulator.emit.assert_called_once_with(True, None, 0)

    def test_gone_only_after_twenty_seconds_without_game(self):
        self.run.enter(watchdog.STEP_READY)
        with patch.object(watchdog, "game_running", return_value=False), \
             patch.object(watchdog, "monotonic", side_effect=[0, 19, 20]):
            watchdog._note_game_gone(self.run, "missing")
            watchdog._note_game_gone(self.run, "missing")
            with self.assertRaises(watchdog.GameGone):
                watchdog._note_game_gone(self.run, "missing")

    def test_retries_hold_first_timeout(self):
        signal = Mock()
        self.run.enter(watchdog.STEP_WINDOW)
        def fail(controller, refresh):
            watchdog._StartingSignal(signal).emit(True, "timeout", 0)
            return False

        with patch("yes_nk.utils.wait_settings", NS(START_RETRIES=1, get=lambda key: key), create=True), \
             patch.object(watchdog, "_wait_again", return_value=True) as again:
            self.assertTrue(watchdog._wrap_start_device(fail)(self.ctrl))
            again.assert_called_once_with(self.ctrl, fail)
            signal.emit.assert_not_called()
        with patch("yes_nk.utils.wait_settings", None, create=True):
            self.assertEqual(watchdog._setting("START_TIMEOUT", 120), 120)

    def test_stale_dialog_and_cancel_button(self):
        dialog = NS(widget=Mock(), isVisible=lambda: True, close=Mock(), hide=Mock())
        dialog.widget.layout.return_value.count.return_value = 3
        with patch("PySide6.QtCore.QTimer") as timer, patch("qfluentwidgets.PushButton") as button, \
             patch.object(watchdog, "start_in_progress", return_value=False):
            for _ in range(2):
                watchdog._add_cancel_button(NS(emulator_starting_dialog=dialog))
            button.assert_called_once_with("取消", dialog.widget)
            timer.return_value.start.assert_called_once()
            for _ in range(4):
                watchdog._close_if_stale(dialog)
            dialog.close.assert_called_once()
            dialog.hide.assert_called_once()

    def test_wegame_install_order_and_wait_budget(self):
        def method(*args, **kwargs):
            return True

        ctrl = type("Controller", (), dict.fromkeys(
            ("start", "do_start", "start_device", "_wait_until_started_window_stable",
             "_wait_until_device_ready", "check_device_error", "check_resolution",
             "try_capture_a_frame", "check_gpu_driver_post_processing"), method))
        sc = NS(StartController=ctrl, time=time, communicate=Mock(), execute=method)
        modules = {"ok.core.start_controller": sc,
                   "ok.device.DeviceManager": NS(DeviceManager=NS(do_refresh=method)),
                   "ok.task.TaskExecutor": NS(TaskExecutor=NS(start=method)),
                   "ok.ui.qt.MainWindow": NS(MainWindow=NS(starting_emulator=method))}
        with patch.object(watchdog, "import_module", side_effect=modules.__getitem__), \
             patch.object(wegame_guard, "import_module", return_value=sc), \
             patch.object(wegame_guard, "get_wegame_wait_seconds", return_value=600), \
             patch.object(wegame_guard, "wait_for_started_window", return_value=True) as wait:
            watchdog.install_start_watchdog()
            wrapped = ctrl._wait_until_started_window_stable
            wegame_guard.enable_wegame_launch_guard()
            watchdog.install_start_watchdog()
            self.assertIs(ctrl._wait_until_started_window_stable, wrapped)
            instance = ctrl()
            instance.start_timeout = 120
            self.run.controller = instance
            self.run.enter(watchdog.STEP_WINDOW)
            self.assertEqual(self.run.steps[-1][2], 660)
            self.assertTrue(instance._wait_until_started_window_stable())
            self.assertEqual(wait.call_args.kwargs["sleep"], sc.time.sleep)
            self.assertEqual(wait.call_args.kwargs["emit_starting"], sc.communicate.starting_emulator.emit)


if __name__ == "__main__":
    unittest.main()
