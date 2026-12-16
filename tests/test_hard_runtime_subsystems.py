"""Comprehensive tests for Wave 3A hard Win32 / systems / concurrency subsystems."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QMainWindow

from yes_nk.gui import theme
from yes_nk.gui.shell import data as shell_data
from yes_nk.gui.shell import game_status, hotkeys, sound_watch, tray
from yes_nk.tasks import hang_watch, problem_report, run_alive, run_report, takeover
from yes_nk.utils import (
    game_no_picture,
    game_process,
    game_size,
    game_sound,
    game_status_bar,
    mouse_guard,
    scheduled_start,
    tray_mode,
)
from yes_nk.utils.game_day import DAILY_REFRESH_HOUR, GAME_TZ


def _reset_mouse_guard() -> None:
    with mouse_guard._lock:
        mouse_guard._hooked = False
        mouse_guard._depth = 0
        mouse_guard._since = 0.0
        mouse_guard._player_point = None
        mouse_guard._last_player_mouse = 0.0
        mouse_guard._tool_busy = 0
        mouse_guard._tool_until = 0.0
        mouse_guard._waited_total = 0.0
        mouse_guard._borrowing = 0


class MouseGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        _reset_mouse_guard()

    def tearDown(self) -> None:
        _reset_mouse_guard()

    def test_unhooked_degrades_safely(self) -> None:
        self.assertFalse(mouse_guard.hooked())
        self.assertFalse(mouse_guard.start((100, 200)))
        self.assertFalse(mouse_guard.active())
        self.assertTrue(mouse_guard.mouse_quiet(button_held=True))

    def test_nested_hold_and_expiration(self) -> None:
        mouse_guard.set_hooked(True)
        self.assertTrue(mouse_guard.start((320, 240)))
        self.assertTrue(mouse_guard.start((500, 600)))
        self.assertTrue(mouse_guard.active())
        self.assertEqual(mouse_guard.player_point(), (320, 240))

        mouse_guard.stop()
        self.assertTrue(mouse_guard.active())
        mouse_guard.stop()
        self.assertFalse(mouse_guard.active())
        self.assertIsNone(mouse_guard.player_point())

        # Expired guard auto-releases
        self.assertTrue(mouse_guard.start((10, 20)))
        mouse_guard._since = time.monotonic() - mouse_guard.MAX_SECONDS - 1.0
        self.assertFalse(mouse_guard.active())

    def test_tool_echo_suppression_and_wait_clock(self) -> None:
        mouse_guard.set_hooked(True)
        now = time.monotonic()
        mouse_guard.note_player_mouse(now - 2.0)
        self.assertTrue(mouse_guard.mouse_quiet(False, now))
        self.assertFalse(mouse_guard.mouse_quiet(True, now))
        self.assertAlmostEqual(mouse_guard.player_still_for(now), 2.0, delta=0.05)

        # Tool cursor move during press and echo window is ignored
        mouse_guard.tool_pressing(True)
        mouse_guard.note_player_mouse(now)
        mouse_guard.tool_pressing(False)
        mouse_guard.note_player_mouse(now + 0.05)
        self.assertTrue(mouse_guard.mouse_quiet(False, now + 0.05))

        # Real player move after echo window resets stillness
        after = now + mouse_guard.TOOL_ECHO_SECONDS + 0.1
        mouse_guard.note_player_mouse(after)
        self.assertFalse(mouse_guard.mouse_quiet(False, after + 0.2))
        self.assertTrue(mouse_guard.mouse_quiet(False, after + mouse_guard.QUIET_SECONDS + 0.05))

        # Clock subtracts waited time
        before_clock = mouse_guard.clock()
        mouse_guard.add_waited(3.5)
        self.assertAlmostEqual(mouse_guard.waited_total(), 3.5, delta=1e-6)
        self.assertLess(mouse_guard.clock(), before_clock - 3.0)

        # Borrowing refcount
        self.assertFalse(mouse_guard.borrowing())
        mouse_guard.borrow_start()
        mouse_guard.borrow_start()
        self.assertTrue(mouse_guard.borrowing())
        mouse_guard.borrow_stop()
        self.assertTrue(mouse_guard.borrowing())
        mouse_guard.borrow_stop()
        self.assertFalse(mouse_guard.borrowing())


class TakeoverTest(unittest.TestCase):
    def setUp(self) -> None:
        _reset_mouse_guard()
        game_status_bar._handles.clear()
        game_status_bar._live.clear()
        game_status_bar._buttons.clear()
        game_status_bar._actions.clear()
        game_status_bar.set_press_handler(None)

    def tearDown(self) -> None:
        _reset_mouse_guard()
        game_status_bar._handles.clear()
        game_status_bar._live.clear()
        game_status_bar._buttons.clear()
        game_status_bar._actions.clear()
        game_status_bar.set_press_handler(None)

    def test_mouse_and_key_filtering_rules(self) -> None:
        # Injected mouse ignored
        self.assertFalse(takeover.mouse_takeover(0x0201, takeover.LLMHF_INJECTED, True, True))
        # Real click on foreground game triggers takeover
        self.assertTrue(takeover.mouse_takeover(0x0201, 0, True, True))
        # Click on background game (just focusing) ignored
        self.assertFalse(takeover.mouse_takeover(0x0201, 0, True, False))
        # Move alone ignored
        self.assertFalse(takeover.mouse_takeover(0x0200, 0, True, True))

        # Keys: injected, F1-F24, state keys, PrintScreen, Alt+Tab, Win+D ignored
        self.assertFalse(takeover.key_takeover(takeover.WM_KEYDOWN, takeover.LLKHF_INJECTED, ord("A"), True))
        self.assertFalse(takeover.key_takeover(takeover.WM_KEYDOWN, 0, 0x77, True))  # F8
        self.assertFalse(takeover.key_takeover(takeover.WM_KEYDOWN, 0, 0x10, True))  # Shift
        self.assertFalse(takeover.key_takeover(takeover.WM_KEYDOWN, 0, 0x2C, True))  # PrintScreen
        self.assertFalse(takeover.key_takeover(takeover.WM_SYSKEYDOWN, takeover.LLKHF_ALTDOWN, 0x09, True))  # Alt+Tab
        self.assertFalse(takeover.key_takeover(takeover.WM_KEYDOWN, 0, ord("D"), True, win_down=True))  # Win+D
        # Normal key on game triggers
        self.assertTrue(takeover.key_takeover(takeover.WM_KEYDOWN, 0, ord("W"), True))
        # Alt+F4 explicitly counts as takeover (not crash-reopen)
        self.assertTrue(
            takeover.key_takeover(takeover.WM_SYSKEYDOWN, takeover.LLKHF_ALTDOWN, takeover.VK_F4, True)
        )

    def test_game_window_handles_and_interaction_guard(self) -> None:
        dm_win = types.SimpleNamespace(hwnd=101, top_hwnd=102, hwnds=[(103, 0, 10, 10, 0, 0)])
        inter_win = types.SimpleNamespace(hwnd=201, top_hwnd=0, hwnds=[202])
        executor = types.SimpleNamespace(
            device_manager=types.SimpleNamespace(hwnd_window=dm_win, interaction=None),
            interaction=types.SimpleNamespace(hwnd_window=inter_win),
        )
        self.assertEqual(takeover.game_window_handles(executor), {101, 102, 103, 201, 202})

        seen: list[tuple[str, bool, bool]] = []

        class _FakeInteraction:
            def click(self) -> str:
                seen.append(("click", mouse_guard._tool_busy > 0, mouse_guard.borrowing()))
                return "ok"

            def send_seize_key(self, vk: int) -> bool:
                seen.append(("seize", mouse_guard._tool_busy > 0, mouse_guard.borrowing()))
                return True

        inter = _FakeInteraction()
        takeover._guard_interaction(inter)
        takeover._guard_interaction(inter)  # idempotent
        self.assertEqual(inter.click(), "ok")
        self.assertTrue(inter.send_seize_key(0x1B))
        self.assertEqual(seen, [("click", True, False), ("seize", False, True)])
        self.assertFalse(mouse_guard.borrowing())
        self.assertEqual(mouse_guard._tool_busy, 0)

    def test_monitor_status_bar_paused_borrow_and_clone(self) -> None:
        task = types.SimpleNamespace(
            name="每日任务",
            paused=False,
            player_stepped_in=False,
            running=True,
            log_warning=mock.Mock(),
        )
        executor = types.SimpleNamespace(
            current_task=task,
            onetime_tasks=[task],
            device_manager=types.SimpleNamespace(hwnd_window=types.SimpleNamespace(hwnd=777, top_hwnd=777)),
            interaction=None,
            stop_current_task=mock.Mock(),
        )
        monitor = takeover.TakeoverMonitor(executor)
        monitor.in_clone = False

        # Clone mode ignores start() and events
        clone_mon = takeover.TakeoverMonitor(executor)
        clone_mon.in_clone = True
        self.assertFalse(clone_mon.start())

        # Status bar button click before waking up routes cleanly without stopping task
        pressed_actions: list[str] = []
        game_status_bar.set_buttons(999, [(10, 10, 50, 50)], ["pause"])
        game_status_bar.set_press_handler(pressed_actions.append)

        class _FakeMouseData:
            flags = 0
            pt = types.SimpleNamespace(x=20, y=20)

        suppress = mock.Mock()
        monitor._listeners = [
            types.SimpleNamespace(suppress_event=suppress),
            types.SimpleNamespace(suppress_event=suppress),
        ]
        monitor.on_mouse(0x0201, _FakeMouseData())
        self.assertEqual(pressed_actions, ["pause"])
        self.assertEqual(suppress.call_count, 1)
        executor.stop_current_task.assert_not_called()

        # Key while borrowing foreground is suppressed rather than stopping task
        class _FakeKeyData:
            flags = 0
            vkCode = ord("A")

        fake_win32gui = types.SimpleNamespace(
            GetForegroundWindow=lambda: 777,
            GetAncestor=lambda h, _f: h,
        )
        mouse_guard.borrow_start()
        with mock.patch.dict(sys.modules, {"win32gui": fake_win32gui}):
            with mock.patch.object(takeover, "_win_key_down", return_value=False):
                monitor.on_key(takeover.WM_KEYDOWN, _FakeKeyData())
        mouse_guard.borrow_stop()
        self.assertEqual(suppress.call_count, 2)
        executor.stop_current_task.assert_not_called()

        # Paused task marks player_stepped_in instead of stopping
        task.paused = True
        with mock.patch.dict(sys.modules, {"win32gui": fake_win32gui}):
            with mock.patch.object(takeover, "_win_key_down", return_value=False):
                monitor.on_key(takeover.WM_KEYDOWN, _FakeKeyData())
        self.assertTrue(task.player_stepped_in)
        executor.stop_current_task.assert_not_called()
        self.assertTrue(issubclass(takeover.PlayerSteppedIn, Exception))


class _FakeVolume:
    def __init__(self, muted: bool = False, fail: bool = False) -> None:
        self.muted = muted
        self.fail = fail
        self.calls: list[int] = []

    def GetMute(self) -> int:
        return 1 if self.muted else 0

    def SetMute(self, val: int, _ctx) -> None:
        if self.fail:
            raise RuntimeError("COM failure")
        self.muted = bool(val)
        self.calls.append(val)


class _FakeMixer:
    def __init__(self) -> None:
        self.by_pid: dict[int, list[_FakeVolume]] = {}

    def volumes(self, pid: int) -> list[_FakeVolume]:
        return list(self.by_pid.get(pid, []))


class GameSoundAndWatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_file = game_sound.SETTINGS_FILE
        self._orig_mixer = game_sound.mixer
        game_sound.SETTINGS_FILE = Path(self._tmp.name) / "game_sound.json"
        self.fake_mixer = _FakeMixer()
        game_sound.mixer = self.fake_mixer
        game_sound._held.update(pid=0, was_muted=False)
        game_sound._retry.update(pid=0, at=0.0)
        game_sound._closing.clear()
        game_sound._owed_check["at"] = 0.0

    def tearDown(self) -> None:
        game_sound.SETTINGS_FILE = self._orig_file
        game_sound.mixer = self._orig_mixer
        game_sound._held.update(pid=0, was_muted=False)
        game_sound._retry.update(pid=0, at=0.0)
        game_sound._closing.clear()
        game_sound._owed_check["at"] = 0.0
        self._tmp.cleanup()

    def test_mute_restore_owed_and_before_close(self) -> None:
        self.assertFalse(game_sound.mute_enabled())
        game_sound.set_mute_enabled(True)
        self.assertTrue(game_sound.mute_enabled())

        vol = _FakeVolume(muted=False)
        self.fake_mixer.by_pid[4242] = [vol]

        game_sound.follow(True, 4242, now=10.0)
        self.assertTrue(game_sound.holding())
        self.assertTrue(vol.muted)

        # Normal end restores sound
        game_sound.follow(False, 4242, now=11.0)
        self.assertFalse(game_sound.holding())
        self.assertFalse(vol.muted)

        # Game closes while muted -> records owed unmute, repays next game
        game_sound.follow(True, 4242, now=20.0)
        self.assertTrue(vol.muted)
        self.fake_mixer.by_pid.pop(4242)
        game_sound.restore()
        saved = json.loads(game_sound.SETTINGS_FILE.read_text(encoding="utf-8"))
        self.assertIn(game_sound.OWED_KEY, saved)

        vol2 = _FakeVolume(muted=True)
        self.fake_mixer.by_pid[5353] = [vol2]
        with mock.patch.object(game_sound, "_process_started", return_value=time.time() + 10.0):
            game_sound.follow(False, 5353, now=30.0)
        self.assertFalse(vol2.muted)
        saved2 = json.loads(game_sound.SETTINGS_FILE.read_text(encoding="utf-8"))
        self.assertNotIn(game_sound.OWED_KEY, saved2)

        # before_close unmutes and prevents re-muting while closing
        game_sound.follow(True, 5353, now=40.0)
        self.assertTrue(vol2.muted)
        game_sound.before_close([5353])
        self.assertFalse(vol2.muted)
        game_sound.follow(True, 5353, now=41.0)
        self.assertFalse(vol2.muted)

    def test_restore_left_over_and_sound_watch_tick(self) -> None:
        vol = _FakeVolume(muted=True)
        self.fake_mixer.by_pid[7777] = [vol]
        game_sound._write({game_sound.MUTED_KEY: {game_sound._session_key(): {"pid": 7777, "was_muted": False}}})
        game_sound.restore_left_over()
        self.assertFalse(vol.muted)

        # sound_watch.tick keeps window.to_handle_mute opposite of game_sound.holding()
        app = QApplication.instance() or QApplication([])
        _ = app
        win = QMainWindow()
        task = types.SimpleNamespace(_start_after_login=False)
        hwnd_win = types.SimpleNamespace(hwnd=888, to_handle_mute=True)
        fake_og = types.SimpleNamespace(
            executor=types.SimpleNamespace(current_task=task, onetime_tasks=[task], trigger_tasks=[]),
            device_manager=types.SimpleNamespace(hwnd_window=hwnd_win),
        )
        game_sound.set_mute_enabled(True)
        vol3 = _FakeVolume(muted=False)
        self.fake_mixer.by_pid[9001] = [vol3]
        shell_data.set_og_override(fake_og)
        try:
            with mock.patch.object(game_sound, "pid_of", return_value=9001):
                timer = sound_watch.start(win)
                sound_watch.tick()
                self.assertTrue(game_sound.holding())
                self.assertFalse(hwnd_win.to_handle_mute)
                timer.stop()
        finally:
            shell_data.set_og_override(None)
            win.close()


class RunAliveTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        run_alive.set_mark_file(str(self.tmp / "run_in_progress.json"))
        problem_report.set_root(self.tmp / "problem_report")
        run_report.set_storage_dir(self.tmp / "configs")

    def tearDown(self) -> None:
        run_alive.set_mark_file(None)
        problem_report.set_root(None)
        run_report.set_storage_dir(None)
        self._tmp.cleanup()

    def test_crash_cause_filters_harmless_com_dump(self) -> None:
        harmless = (
            "Windows fatal exception: code 0x8001010d\n\n"
            "Current thread 0x00001234 (most recent call first):\n"
            '  File "C:\\app\\gui.py", line 10 in loop\n'
        )
        self.assertIsNone(run_alive.crash_cause(harmless))

        real = (
            harmless
            + "\nWindows fatal exception: access violation\n\n"
            + "Current thread 0x00005678 (most recent call first):\n"
            + '  File "D:\\yes_nikke\\yes_nk\\tasks\\DailyTask.py", line 88 in step\n'
            + '  File "D:\\yes_nikke\\yes_nk\\tasks\\BaseNikkeTask.py", line 42 in ocr\n'
        )
        cause = run_alive.crash_cause(real)
        self.assertIsNotNone(cause)
        self.assertEqual(cause["kind"], "access violation")
        self.assertEqual(cause["frames"], ["DailyTask.py:88 step", "BaseNikkeTask.py:42 ocr"])

    def test_windows_event_1000_xml_parsing(self) -> None:
        xml = """
        <Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">
          <System>
            <EventID>1000</EventID>
            <TimeCreated SystemTime="2026-12-16T02:00:10.123456Z"/>
          </System>
          <EventData>
            <Data Name="AppName">python.exe</Data>
            <Data Name="AppVersion">3.12.0</Data>
            <Data Name="ModuleName">Qt6Gui.dll</Data>
            <Data Name="ModuleVersion">6.7.0</Data>
            <Data Name="ExceptionCode">c0000005</Data>
            <Data Name="FaultingOffset">00068af0</Data>
            <Data Name="ProcessId">0x1a2b</Data>
          </EventData>
        </Event>
        """
        events = run_alive.windows_crashes(xml)
        self.assertEqual(len(events), 1)
        ts = datetime(2026, 12, 16, 2, 0, 10, tzinfo=timezone.utc).timestamp()
        matched = run_alive.windows_crash(0x1A2B, ts - 30, ts + 30, xml_text=xml)
        self.assertIsNotNone(matched)
        self.assertEqual(matched["ModuleName"], "Qt6Gui.dll")
        words = run_alive._windows_words(matched)
        self.assertIn("Qt6Gui.dll", words)
        self.assertIn("0x68af0", words)
        self.assertIn("0xc0000005", words)

    def test_write_note_quit_and_recover(self) -> None:
        report = {
            "label": "全量日常一条龙",
            "mode": "all",
            "started": time.time() - 60,
            "finished": None,
            "ended": None,
            "current": "mail",
            "rows": [
                {"key": "mail", "name": "邮箱领取", "state": run_report.RUN, "started": time.time() - 10, "note": ""}
            ],
        }
        report_file = self.tmp / "configs" / "run_reports.json"
        run_alive.write(report, str(report_file))
        self.assertTrue(run_alive.mark_path().exists())

        # Own PID is not recovered
        self.assertIsNone(run_alive.recover())

        # note_quit removes own mark
        run_alive.note_quit()
        self.assertFalse(run_alive.mark_path().exists())

        # Simulate dead PID mark + crash log + yes-nk.log
        now = time.time()
        logs_dir = self.tmp / "logs"
        logs_dir.mkdir()
        log_stamp = datetime.fromtimestamp(now - 5).strftime("%Y-%m-%d %H:%M:%S,100")
        (logs_dir / "yes-nk.log").write_text(f"{log_stamp} INFO MailTask: checking mail\n", encoding="utf-8")
        crash_file = logs_dir / "crash-20261216.log"
        crash_file.write_text(
            "Windows fatal exception: access violation\n\n"
            "Current thread 0x00001111 (most recent call first):\n"
            '  File "MailTask.py", line 12 in run\n',
            encoding="utf-8",
        )
        dead_mark = {
            "pid": 999999,
            "pid_started": now - 100,
            "report_path": str(report_file),
            "seen": now - 2,
            "report": report,
        }
        run_alive.mark_path().write_text(json.dumps(dead_mark, ensure_ascii=False), encoding="utf-8")

        with mock.patch.object(run_alive, "windows_crash", return_value=None):
            recovered = run_alive.recover(now=now, logs=logs_dir, own_started=now, alive=lambda _p, _s: False)

        self.assertIsNotNone(recovered)
        self.assertTrue(recovered["crashed"])
        self.assertEqual(recovered["ended"], run_report.ENDED_ERROR)
        self.assertEqual(recovered["rows"][0]["state"], run_report.FAIL)
        self.assertIn(run_alive.CRASH_ROW_NOTE, recovered["rows"][0]["note"])
        self.assertTrue(report_file.exists())
        saved_reports = json.loads(report_file.read_text(encoding="utf-8"))
        self.assertIn("全量日常一条龙", saved_reports)
        self.assertGreaterEqual(len(problem_report.records()), 1)


class HangWatchTest(unittest.TestCase):
    def tearDown(self) -> None:
        with hang_watch._lock:
            hang_watch._entries.clear()

    def test_in_ocr_and_hang_detection(self) -> None:
        def _fake_frame(filename: str, lineno: int = 10, back=None):
            return types.SimpleNamespace(
                f_code=types.SimpleNamespace(co_filename=filename, co_name="predict"),
                f_lineno=lineno,
                f_back=back,
                f_globals={},
            )

        self.assertTrue(hang_watch.in_ocr(_fake_frame(r"C:\venv\Lib\site-packages\onnxocr\predict.py")))
        self.assertTrue(hang_watch.in_ocr(_fake_frame("/opt/openvino/runtime/ie.py")))
        self.assertTrue(hang_watch.in_ocr(_fake_frame("rapidocr_onnxruntime/main.py")))
        self.assertFalse(hang_watch.in_ocr(_fake_frame("yes_nk/tasks/DailyTask.py")))

        task = types.SimpleNamespace(name="模拟室", paused=False, executor=None, log_warning=mock.Mock())
        tid = 424242
        with hang_watch._lock:
            hang_watch._entries[tid] = hang_watch._Entry(task=task, thread_id=tid)

        ocr_frame = _fake_frame(r"C:\site-packages\onnxocr\det.py", 55)
        frames = {tid: ocr_frame}

        with mock.patch("yes_nk.tasks.problem_report.note_problem") as mock_note:
            self.assertEqual(hang_watch.look(now=100.0, frames=frames), [])
            # Making OCR progress resets timer even on same line
            hang_watch.note_ocr()
            self.assertEqual(hang_watch.look(now=200.0, frames=frames), [])
            # Stuck for >= HANG_SECONDS triggers exactly once
            self.assertEqual(hang_watch.look(now=319.0, frames=frames), [])
            reported = hang_watch.look(now=321.0, frames=frames)
            self.assertEqual(len(reported), 1)
            self.assertIn("模拟室", reported[0])
            mock_note.assert_called_once()
            task.log_warning.assert_called_once()
            # Already reported -> does not spam
            self.assertEqual(hang_watch.look(now=500.0, frames=frames), [])


class GameProcessTest(unittest.TestCase):
    def test_session_isolation_and_close_game(self) -> None:
        class _FakeProc:
            def __init__(self, pid: int, name: str, created: float = 1000.0) -> None:
                self.pid = pid
                self.info = {"pid": pid, "name": name}
                self._created = created

            def create_time(self) -> float:
                return self._created

        p_nikke = _FakeProc(1001, "nikke.exe", 500.0)
        p_wegame = _FakeProc(2002, "wegame.exe", 400.0)

        with mock.patch.object(game_process, "_game_processes", return_value=[p_nikke]):
            self.assertTrue(game_process.game_running())
            pids, earliest = game_process.game_opened()
            self.assertEqual(pids, frozenset({1001}))
            self.assertEqual(earliest, 500.0)

        with mock.patch.object(game_process, "_game_processes", side_effect=[[p_wegame]]):
            self.assertTrue(game_process.wegame_running())

        # close_game calls game_sound.before_close and _press_alt_f4 on nikke only by default
        with mock.patch.object(game_process, "_game_processes", return_value=[p_nikke]), \
             mock.patch.object(game_process, "_press_alt_f4", return_value=1) as mock_f4, \
             mock.patch("yes_nk.utils.game_sound.before_close") as mock_sound, \
             mock.patch("psutil.wait_procs", return_value=([p_nikke], [])):
            self.assertTrue(game_process.close_game(wait=1.0, close_launcher=False))
            mock_sound.assert_called_once_with({1001})
            mock_f4.assert_called_once_with({1001})

        # game_above_tool checks TOKEN_ELEVATION only when tool is not admin
        with mock.patch.object(game_process, "_tool_is_admin", return_value=False), \
             mock.patch("psutil.process_iter", return_value=[p_nikke]), \
             mock.patch.object(game_process, "_pids_with_windows", return_value={1001}), \
             mock.patch.object(game_process, "_process_elevated", return_value=True):
            self.assertTrue(game_process.game_above_tool())


class GameSizeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_file = game_size.SAVED_SIZE_FILE
        game_size.SAVED_SIZE_FILE = Path(self._tmp.name) / "game_window_size.json"
        game_size._to_restore.clear()
        game_size._last_notified["at"] = 0.0
        game_size._last_failed_fix.clear()
        game_size._last_failed_fix["at"] = 0.0
        game_size._in_run["depth"] = 0
        game_size._last_refix["at"] = float("-inf")

    def tearDown(self) -> None:
        game_size.SAVED_SIZE_FILE = self._orig_file
        game_size._to_restore.clear()
        game_size._in_run["depth"] = 0
        self._tmp.cleanup()

    def test_supported_saved_size_and_watch(self) -> None:
        for size in ((1920, 1080), (1600, 900), (1280, 720), (2560, 1440), (3840, 2160)):
            self.assertTrue(game_size.supported(*size))
        self.assertFalse(game_size.supported(1440, 900))

        game_size.remember_size((1600, 900))
        self.assertEqual(game_size.saved_size(), (1600, 900))

        watch = game_size.SavedSizeWatch()
        self.assertFalse(watch.due(10, (1280, 720), (1600, 900), idle=True, now=0.0))
        self.assertFalse(watch.due(10, (1280, 720), (1600, 900), idle=True, now=5.0))
        self.assertTrue(watch.due(10, (1280, 720), (1600, 900), idle=True, now=11.0))
        watch.done(10)
        self.assertFalse(watch.due(10, (1280, 720), (1600, 900), idle=True, now=20.0))

    def test_fixed_for_run_and_keep_fixed(self) -> None:
        cap = types.SimpleNamespace(width=1400, height=800, connected=lambda: True, get_frame=lambda: None)
        executor = types.SimpleNamespace(device_manager=types.SimpleNamespace(capture_method=cap, hwnd_window=None))
        task = types.SimpleNamespace(executor=executor, info_set=mock.Mock(), log_info=mock.Mock(), log_warning=mock.Mock())
        restored_entries: list[dict] = []

        def _fake_resize(_exec):
            cap.width, cap.height = 1920, 1080
            game_size._to_restore.update(id=next(game_size._restore_ids), hwnd=55, borderless=True)
            return ""

        def _fake_restore(entry: dict) -> str:
            restored_entries.append(entry)
            cap.width, cap.height = 1400, 800
            return ""

        with game_size.fixed_for_run(task, resize=_fake_resize, restore=_fake_restore, sleep=lambda _: None):
            self.assertEqual(game_size.current_size(executor), (1920, 1080))
            # Drift mid-run gets re-fixed
            cap.width, cap.height = 1500, 850
            self.assertTrue(
                game_size.keep_fixed(task, resize=_fake_resize, sleep=lambda _: None, monotonic=lambda: 100.0)
            )
            self.assertEqual(game_size.current_size(executor), (1920, 1080))

        self.assertEqual(len(restored_entries), 1)
        self.assertEqual(game_size.current_size(executor), (1400, 800))


class GameNoPictureTest(unittest.TestCase):
    def test_flat_picture_zero_size_log_and_watch(self) -> None:
        solid = np.zeros((360, 640, 3), dtype=np.uint8)
        self.assertTrue(game_no_picture.flat_picture(solid))

        rng = np.random.default_rng(7)
        textured = rng.integers(0, 256, size=(360, 640, 3), dtype=np.uint8)
        self.assertFalse(game_no_picture.flat_picture(textured))

        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "Player.log"
            with mock.patch.dict(os.environ, {"YES_NK_PLAYER_LOG": str(log_path)}):
                self.assertEqual(game_no_picture.player_log_path(), log_path)

            log_path.write_bytes(b"startup ok\n")
            zlog = game_no_picture.ZeroSizeLog(log_path)
            now = [0.0]
            watch = game_no_picture.NoPictureWatch(log=zlog, clock=lambda: now[0])

            # Readable log without size-0 lines (normal black loading) does not trigger
            self.assertFalse(watch.look(solid))

            # 3+ size-0 lines triggers after 15s
            with open(log_path, "ab") as fh:
                fh.write((game_no_picture.ZERO_SIZE_LINE + b"\n") * 4)
            now[0] = 10.0
            self.assertFalse(watch.look(solid))

            with open(log_path, "ab") as fh:
                fh.write((game_no_picture.ZERO_SIZE_LINE + b"\n") * 4)
            now[0] = 26.0
            self.assertTrue(watch.look(solid))
            self.assertGreaterEqual(watch.held_for(), game_no_picture.NO_PICTURE_SECONDS)

            # Unreadable log falls back to 60s
            missing_watch = game_no_picture.NoPictureWatch(
                log=game_no_picture.ZeroSizeLog(Path(tmp) / "missing.log"),
                clock=lambda: now[0],
            )
            now[0] = 100.0
            self.assertFalse(missing_watch.look(solid))
            now[0] = 159.0
            self.assertFalse(missing_watch.look(solid))
            now[0] = 161.0
            self.assertTrue(missing_watch.look(solid))


class ScheduledStartTest(unittest.TestCase):
    def test_nikke_0405_reset_xml_due_and_schtasks(self) -> None:
        self.assertEqual(DAILY_REFRESH_HOUR, 4)
        self.assertEqual(scheduled_start.TASK_FOLDER, "YES-NK")

        ref = datetime(2026, 12, 16, 12, 0, tzinfo=GAME_TZ)
        self.assertEqual(scheduled_start.reset_clock(ref), (4, 5))

        reset_slot = scheduled_start.Slot.from_json({"kind": scheduled_start.KIND_RESET, "on": True})
        self.assertIsNotNone(reset_slot)
        self.assertEqual((reset_slot.hour, reset_slot.minute), (4, 5))
        self.assertEqual(scheduled_start.slot_problems([reset_slot]), [""])

        time_slot = scheduled_start.Slot(scheduled_start.KIND_TIME, 21, 0, [0, 1, 2, 3, 4, 5, 6], True)
        settings = scheduled_start.Settings(enabled=True, wake=True, slots=[reset_slot, time_slot])

        xml = scheduled_start.task_xml(
            settings,
            ("pythonw.exe", "main.py --scheduled-start", r"D:\ANTIGRAVITY\yes_nikke"),
            r"PC\User",
            now=ref,
        )
        self.assertIn('encoding="UTF-16"', xml)
        self.assertIn("<Author>YES-NK</Author>", xml)
        self.assertIn("T04:05:00+08:00", xml)
        self.assertIn("<LogonType>InteractiveToken</LogonType>", xml)
        self.assertIn("<RunLevel>HighestAvailable</RunLevel>", xml)
        self.assertIn("<WakeToRun>true</WakeToRun>", xml)

        # due_between and slots_at at 04:05
        before = datetime(2026, 12, 16, 4, 4, tzinfo=GAME_TZ)
        after = datetime(2026, 12, 16, 4, 7, tzinfo=GAME_TZ)
        due = scheduled_start.due_between(settings, before, after)
        self.assertEqual(due, datetime(2026, 12, 16, 4, 5, tzinfo=GAME_TZ))
        self.assertEqual(scheduled_start.slots_at(settings, after), [reset_slot])
        self.assertEqual(
            scheduled_start.next_run(settings, before),
            datetime(2026, 12, 16, 4, 5, tzinfo=GAME_TZ),
        )

        # apply / remove invoke schtasks
        calls: list[list[str]] = []

        def _fake_run(cmd, **_kwargs):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        scheduled_start.apply(settings, run=_fake_run)
        self.assertEqual(calls[0][0], "schtasks")
        self.assertIn("/Create", calls[0])
        self.assertIn("/XML", calls[0])

        scheduled_start.apply(scheduled_start.Settings(enabled=False), run=_fake_run)
        self.assertIn("/Delete", calls[-1])

        # powercfg wake timer parsing
        sample_out = "Current AC Power Setting Index: 0x00000000\nCurrent DC Power Setting Index: 0x00000000\n"
        self.assertEqual(scheduled_start.wake_timer_index(sample_out), 0)
        self.assertTrue(
            scheduled_start.ensure_wake_timers(
                run=lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, stdout=sample_out, stderr="")
            )
        )

        # Pending run handoff & flag
        argv = ["main.py", scheduled_start.FLAG, "--debug"]
        self.assertTrue(scheduled_start.take_flag(argv))
        self.assertEqual(argv, ["main.py", "--debug"])

        scheduled_start.mark_run_pending(True, tasks=["mail"], settings={"shop": {"buy": True}})
        self.assertTrue(scheduled_start.take_run_pending())
        self.assertFalse(scheduled_start.take_run_pending())
        self.assertEqual(scheduled_start.take_run_tasks(), ["mail"])
        self.assertEqual(scheduled_start.take_run_settings(), {"shop": {"buy": True}})
        scheduled_start.mark_run_tasks(["arena"])
        self.assertEqual(scheduled_start.take_run_tasks(), ["arena"])


class TrayAndModeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_settings = tray_mode.SETTINGS_FILE
        tray_mode.SETTINGS_FILE = Path(self._tmp.name) / "tray_mode.json"
        tray._state["tray"] = None

    def tearDown(self) -> None:
        tray_mode.SETTINGS_FILE = self._orig_settings
        tray._state["tray"] = None
        self._tmp.cleanup()

    def test_tray_mode_persistence_and_viewer_flag(self) -> None:
        self.assertFalse(tray_mode.minimize_enabled())
        tray_mode.set_minimize_enabled(True)
        self.assertTrue(tray_mode.minimize_enabled())
        self.assertTrue(tray_mode.viewer_flag().is_file())

        tray_mode.set_minimize_enabled(False)
        self.assertFalse(tray_mode.viewer_flag().exists())

        self.assertFalse(tray_mode.tip_shown())
        tray_mode.mark_tip_shown()
        self.assertTrue(tray_mode.tip_shown())

        with mock.patch.object(tray_mode, "_taskbar_tab", return_value=True) as mock_tab:
            self.assertTrue(tray_mode.hide_taskbar_button(1234))
            self.assertTrue(tray_mode.show_taskbar_button(1234))
            self.assertEqual(
                mock_tab.call_args_list,
                [mock.call(1234, tray_mode._DELETE_TAB), mock.call(1234, tray_mode._ADD_TAB)],
            )

    def test_tray_controller_offscreen(self) -> None:
        win = QMainWindow()
        hidden_calls: list[int] = []
        shown_calls: list[int] = []
        controller = tray.TrayMinimize(
            win,
            hide_button=lambda h: hidden_calls.append(h) or True,
            show_button=lambda h: shown_calls.append(h) or True,
            enabled=lambda: True,
        )
        labels = [act.text() for act in controller.menu.actions()]
        self.assertEqual(labels, ["打开主窗口", "暂停/继续", "停止任务", "退出 YES-NK"])

        # Minimize hides button & shows one-time tip
        with mock.patch.object(win, "isMinimized", return_value=True), \
             mock.patch.object(win.tray, "isVisible", return_value=True), \
             mock.patch.object(win.tray, "showMessage") as mock_msg, \
             mock.patch.object(tray, "_in_clone", return_value=False):
            controller.follow()
            self.assertTrue(controller.button_hidden)
            self.assertEqual(len(hidden_calls), 1)
            mock_msg.assert_called_once()
            # Second follow does not repeat tip
            controller.follow()
            mock_msg.assert_called_once()

        # Restore shows button back
        with mock.patch.object(win, "isMinimized", return_value=False):
            controller.follow()
            self.assertFalse(controller.button_hidden)
            self.assertEqual(len(shown_calls), 1)

        controller.hide_icon()
        win.close()


class HotkeysTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_file = hotkeys.KEYS_FILE
        hotkeys.KEYS_FILE = Path(self._tmp.name) / "hotkeys.json"
        hotkeys._changed.clear()

    def tearDown(self) -> None:
        hotkeys.KEYS_FILE = self._orig_file
        hotkeys._changed.clear()
        self._tmp.cleanup()

    def test_bindings_validation_and_keywatch(self) -> None:
        self.assertEqual(hotkeys.get_bindings(), {hotkeys.PAUSE: "F8", hotkeys.STOP: "F9"})
        self.assertEqual(hotkeys.key_code("F8"), 0x77)
        self.assertEqual(hotkeys.key_code("F9"), 0x78)
        self.assertEqual(hotkeys.key_code(hotkeys.NONE), 0)

        updated = hotkeys.set_bindings("f6", None)
        self.assertEqual(updated, {hotkeys.PAUSE: "F6", hotkeys.STOP: hotkeys.NONE})
        self.assertIn("F6", hotkeys.hint(updated))

        with self.assertRaises(ValueError):
            hotkeys.set_bindings("F7", "F7")
        with self.assertRaises(ValueError):
            hotkeys.set_bindings("F1", "F9")

        # KeyWatch edge trigger + retry interval
        watch = hotkeys.KeyWatch()
        watch.watch(hotkeys.PAUSE, 0x77, is_down=False)
        pressed, retry = watch.tick(lambda _c: (True, True), 100.0)
        self.assertEqual(pressed, [hotkeys.PAUSE])
        self.assertFalse(retry)
        # Holding does not repeat
        pressed2, _ = watch.tick(lambda _c: (True, True), 125.0)
        self.assertEqual(pressed2, [])
        # Release then fast tap triggers again, and retry fires at >= RETRY_MS
        watch.tick(lambda _c: (False, False), 200.0)
        pressed3, retry3 = watch.tick(lambda _c: (False, True), 5200.0)
        self.assertEqual(pressed3, [hotkeys.PAUSE])
        self.assertTrue(retry3)

        # In clone mode, start() does not spawn listener
        with mock.patch("yes_nk.utils.desktop_clone.in_clone", return_value=True):
            self.assertIsNone(hotkeys.start(lambda _a: None))


class GameStatusBarAndHudTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_file = game_status_bar.SETTINGS_FILE
        game_status_bar.SETTINGS_FILE = Path(self._tmp.name) / "game_status_bar.json"
        game_status_bar._handles.clear()
        game_status_bar._live.clear()
        game_status_bar._buttons.clear()
        game_status_bar._actions.clear()
        game_status_bar._held = 0
        game_status_bar.set_press_handler(None)

    def tearDown(self) -> None:
        game_status_bar.SETTINGS_FILE = self._orig_file
        game_status_bar._handles.clear()
        game_status_bar._live.clear()
        game_status_bar._buttons.clear()
        game_status_bar._actions.clear()
        game_status_bar._held = 0
        game_status_bar.set_press_handler(None)
        theme.set_theme("light")
        self._tmp.cleanup()

    def test_status_bar_state_and_hold_clicks(self) -> None:
        self.assertFalse(game_status_bar.show_enabled())
        game_status_bar.set_show_enabled(True)
        self.assertTrue(game_status_bar.show_enabled())
        game_status_bar.set_pinned(False)
        self.assertFalse(game_status_bar.pinned())
        game_status_bar.set_offset(12, -8)
        self.assertEqual(game_status_bar.offset(), (12, -8))

        game_status_bar.register(500)
        self.assertTrue(game_status_bar.is_bar(500))
        game_status_bar.set_buttons(500, [(10, 10, 40, 40)], ["pause"])
        self.assertEqual(game_status_bar.button_at((20, 20)), "pause")
        self.assertTrue(game_status_bar.on_button((20, 20)))

        with mock.patch.object(game_status_bar, "_set_click_through") as mock_ct:
            self.assertTrue(game_status_bar.set_live(500, [(10, 10, 40, 40)]))
            self.assertTrue(game_status_bar.live_at((20, 20)))
            mock_ct.assert_called_with(500, False)

            with game_status_bar.hold_clicks():
                self.assertFalse(game_status_bar.live_at((20, 20)))
                self.assertFalse(game_status_bar.set_live(500, [(10, 10, 40, 40)]))

        game_status_bar.unregister(500)
        self.assertFalse(game_status_bar.is_bar(500))

    def test_make_invisible_to_run_sets_wda_excludefromcapture(self) -> None:
        fake_user32 = mock.Mock()
        fake_user32.GetWindowLongW.return_value = 0x80000  # WS_EX_LAYERED
        fake_user32.SetWindowDisplayAffinity.return_value = 1

        with mock.patch.object(ctypes, "windll", types.SimpleNamespace(user32=fake_user32), create=True):
            self.assertTrue(game_status.make_invisible_to_run(999))
            fake_user32.SetWindowDisplayAffinity.assert_called_once_with(999, 0x11)
            new_style = fake_user32.SetWindowLongW.call_args[0][2]
            self.assertTrue(new_style & 0x20)        # WS_EX_TRANSPARENT
            self.assertTrue(new_style & 0x80)        # WS_EX_TOOLWINDOW
            self.assertTrue(new_style & 0x08000000)  # WS_EX_NOACTIVATE

        # Refuses if Windows rejects SetWindowDisplayAffinity
        fake_user32.SetWindowDisplayAffinity.return_value = 0
        with mock.patch.object(ctypes, "windll", types.SimpleNamespace(user32=fake_user32), create=True):
            self.assertFalse(game_status.make_invisible_to_run(999))

    def test_hud_offscreen_render_light_dark_and_actions(self) -> None:
        actions_seen: list[str] = []
        bar = game_status.StatusBar(on_action=actions_seen.append)
        bar.title = "全量日常一条龙"
        bar.step = "竞技场挑战中"
        bar.elapsed = "01:23"
        bar.place(QRect(0, 0, 1920, 1080))

        for mode in ("light", "dark"):
            theme.set_theme(mode)
            pm = bar.grab()
            self.assertFalse(pm.isNull())
            self.assertEqual(pm.height(), 54)

        # Clicking Pause and Pin buttons routes actions properly
        btns = bar._buttons()
        pause_center = QPointF(btns[hotkeys.PAUSE].center())
        evt = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            pause_center,
            pause_center,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        bar.mousePressEvent(evt)
        self.app.processEvents()
        self.assertEqual(actions_seen, [hotkeys.PAUSE])

        before_pin = bar.pinned
        pin_center = QPointF(btns[game_status.PIN].center())
        evt_pin = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            pin_center,
            pin_center,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        bar.mousePressEvent(evt_pin)
        self.app.processEvents()
        self.assertEqual(bar.pinned, not before_pin)
        bar.close()

        # Watch lifecycle teardown is safe even if called twice
        shell = QMainWindow()
        watch = game_status.start(shell, on_action=actions_seen.append)
        watch.tick()
        watch.stop()
        watch.stop()
        shell.close()


if __name__ == "__main__":
    unittest.main()
