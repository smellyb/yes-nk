"""Tests for Fix-R2-4: COM apartment safety, config mtime caches, EcoQoS opt-out,
and the WeGame auto-click capture / retry guards."""

from __future__ import annotations

import ctypes
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from yes_nk.compat import wegame_guard
from yes_nk.gui.shell import data as shell_data
from yes_nk.gui.shell import sound_watch
from yes_nk.utils import eco_qos, game_sound, game_status_bar, scheduled_start

WIN32 = sys.platform == "win32"
RPC_E_CHANGED_MODE = -2147417850  # 0x80010106


class _FakeVolume:
    def __init__(self, muted: bool = False) -> None:
        self.muted = muted
        self.calls: list[int] = []

    def GetMute(self) -> int:
        return 1 if self.muted else 0

    def SetMute(self, val: int, _ctx) -> None:
        self.muted = bool(val)
        self.calls.append(val)


class _FakeMixer:
    def __init__(self) -> None:
        self.by_pid: dict[int, list[_FakeVolume]] = {}
        self.calls = 0

    def volumes(self, pid: int) -> list[_FakeVolume]:
        self.calls += 1
        return list(self.by_pid.get(pid, []))


class _FakeOle32:
    def __init__(self, hr: int) -> None:
        self.hr = hr
        self.init_calls: list[tuple] = []
        self.uninit_calls = 0

    def CoInitializeEx(self, reserved, coinit):
        self.init_calls.append((reserved, coinit))
        return self.hr

    def CoUninitialize(self):
        self.uninit_calls += 1


class _FakeSys:
    """Only what game_sound reads from ``sys`` (platform)."""

    def __init__(self, platform: str = "win32") -> None:
        self.platform = platform


class _FakeTime:
    def __init__(self, now: float) -> None:
        self.now = now

    def monotonic(self) -> float:
        return self.now


# --------------------------------------------------------------------------- EcoQoS


class EcoQosTest(unittest.TestCase):
    def test_power_throttling_constants_and_struct_layout(self) -> None:
        state = eco_qos._PROCESS_POWER_THROTTLING_STATE()
        self.assertEqual(ctypes.sizeof(state), 12)
        self.assertEqual(eco_qos._POWER_THROTTLING_STATE_SIZE, 12)
        self.assertEqual(eco_qos.PROCESS_POWER_THROTTLING, 4)
        self.assertEqual(eco_qos.PROCESS_POWER_THROTTLING_EXECUTION_SPEED, 0x1)
        self.assertEqual(eco_qos.PROCESS_SET_INFORMATION, 0x0200)

    def test_disable_eco_qos_sends_version_1_control_execution_speed_state_0(self) -> None:
        seen: dict[str, object] = {}

        class _FakeK32:
            def GetCurrentProcess(self):
                return 0x1234

            def SetProcessInformation(self, handle, info_class, info_ptr, size):
                state = info_ptr._obj
                seen.update(
                    handle=handle,
                    info_class=info_class,
                    size=size,
                    version=state.Version,
                    control=state.ControlMask,
                    state_mask=state.StateMask,
                )
                return 1

        with (
            mock.patch.object(eco_qos.sys, "platform", "win32"),
            mock.patch.object(eco_qos, "_get_kernel32", return_value=_FakeK32()),
        ):
            self.assertTrue(eco_qos.disable_eco_qos())
        self.assertEqual(
            seen,
            {
                "handle": 0x1234,
                "info_class": 4,
                "size": 12,
                "version": 1,
                "control": 1,
                "state_mask": 0,
            },
        )

    @unittest.skipUnless(WIN32, "SetProcessInformation exists on Windows only")
    def test_disable_eco_qos_returns_true_on_this_machine(self) -> None:
        self.assertTrue(eco_qos.disable_eco_qos())
        self.assertTrue(eco_qos.disable_eco_qos(None))
        self.assertTrue(eco_qos.disable_eco_qos(os.getpid()))

    @unittest.skipUnless(WIN32, "OpenProcess on a bogus pid is Windows only")
    def test_disable_eco_qos_bad_pid_returns_false_without_raising(self) -> None:
        self.assertFalse(eco_qos.disable_eco_qos(0x7FFFFFF0))

    def test_disable_eco_qos_never_raises_from_broken_api(self) -> None:
        with (
            mock.patch.object(eco_qos.sys, "platform", "win32"),
            mock.patch.object(eco_qos, "_get_kernel32", side_effect=OSError("no kernel32")),
        ):
            self.assertFalse(eco_qos.disable_eco_qos())

    def test_disable_eco_qos_non_windows_returns_false(self) -> None:
        with mock.patch.object(eco_qos.sys, "platform", "linux"):
            self.assertFalse(eco_qos.disable_eco_qos())
            self.assertFalse(eco_qos.disable_eco_qos(1234))


# --------------------------------------------------------------------------- game_sound COM


class GameSoundComTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_file = game_sound.SETTINGS_FILE
        self._orig_mixer = game_sound.mixer
        game_sound.SETTINGS_FILE = Path(self._tmp.name) / "game_sound.json"
        self.fake_mixer = _FakeMixer()
        game_sound.mixer = self.fake_mixer
        game_sound._reset_caches()
        game_sound._held.update(pid=0, was_muted=False)
        game_sound._retry.update(pid=0, at=0.0)
        game_sound._closing.clear()
        game_sound._owed_check["at"] = 0.0

    def tearDown(self) -> None:
        game_sound.SETTINGS_FILE = self._orig_file
        game_sound.mixer = self._orig_mixer
        game_sound._reset_caches()
        game_sound._held.update(pid=0, was_muted=False)
        game_sound._retry.update(pid=0, at=0.0)
        game_sound._closing.clear()
        game_sound._owed_check["at"] = 0.0
        self._tmp.cleanup()

    def test_com_success_initializes_and_uninitializes_once(self) -> None:
        for hr in (game_sound.S_OK, game_sound.S_FALSE):
            with self.subTest(hr=hr):
                fake_ole = _FakeOle32(hr)

                @game_sound._with_com
                def work(value):
                    return value * 2

                with (
                    mock.patch.object(game_sound, "sys", _FakeSys()),
                    mock.patch.object(
                        ctypes, "windll", types.SimpleNamespace(ole32=fake_ole), create=True
                    ),
                ):
                    self.assertEqual(work(21), 42)
                self.assertEqual(fake_ole.init_calls, [(None, game_sound.COINIT_MULTITHREADED)])
                self.assertEqual(fake_ole.uninit_calls, 1)

    def test_com_rpc_e_changed_mode_runs_method_and_never_uninitializes(self) -> None:
        self.assertEqual(RPC_E_CHANGED_MODE, game_sound.RPC_E_CHANGED_MODE)
        self.assertEqual(RPC_E_CHANGED_MODE, int(ctypes.c_int(0x80010106).value))
        fake_ole = _FakeOle32(RPC_E_CHANGED_MODE)
        ran: list[int] = []

        @game_sound._with_com
        def work():
            ran.append(1)
            return "ok"

        with (
            mock.patch.object(game_sound, "sys", _FakeSys()),
            mock.patch.object(
                ctypes, "windll", types.SimpleNamespace(ole32=fake_ole), create=True
            ),
        ):
            self.assertEqual(work(), "ok")
            # Raising through the wrapper must not uninitialize the caller's STA either.
            with self.assertRaises(RuntimeError):

                @game_sound._with_com
                def boom():
                    raise RuntimeError("boom")

                boom()
        self.assertEqual(ran, [1])
        self.assertEqual(len(fake_ole.init_calls), 2)
        self.assertEqual(fake_ole.init_calls[0], (None, game_sound.COINIT_MULTITHREADED))
        self.assertEqual(fake_ole.uninit_calls, 0)

    def test_com_other_error_skips_method_without_uninitializing(self) -> None:
        fake_ole = _FakeOle32(-2147467259)  # E_FAIL 0x80004005
        ran: list[int] = []

        @game_sound._with_com
        def work():
            ran.append(1)

        with (
            mock.patch.object(game_sound, "sys", _FakeSys()),
            mock.patch.object(
                ctypes, "windll", types.SimpleNamespace(ole32=fake_ole), create=True
            ),
        ):
            work()
        self.assertEqual(ran, [1])
        self.assertEqual(fake_ole.uninit_calls, 0)

    def test_com_is_skipped_off_windows(self) -> None:
        def _no_windll(*_args):
            raise AssertionError("ctypes.windll must not be touched off Windows")

        @game_sound._with_com
        def work():
            return 7

        with mock.patch.object(game_sound, "sys", _FakeSys("linux")):
            self.assertEqual(work(), 7)


# --------------------------------------------------------------------------- game_sound config cache / steady state


class GameSoundCacheAndSteadyStateTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_file = game_sound.SETTINGS_FILE
        self._orig_mixer = game_sound.mixer
        game_sound.SETTINGS_FILE = Path(self._tmp.name) / "game_sound.json"
        self.fake_mixer = _FakeMixer()
        game_sound.mixer = self.fake_mixer
        game_sound._reset_caches()
        game_sound._held.update(pid=0, was_muted=False)
        game_sound._retry.update(pid=0, at=0.0)
        game_sound._closing.clear()
        game_sound._owed_check["at"] = 0.0

    def tearDown(self) -> None:
        game_sound.SETTINGS_FILE = self._orig_file
        game_sound.mixer = self._orig_mixer
        game_sound._reset_caches()
        game_sound._held.update(pid=0, was_muted=False)
        game_sound._retry.update(pid=0, at=0.0)
        game_sound._closing.clear()
        game_sound._owed_check["at"] = 0.0
        self._tmp.cleanup()

    def test_config_read_is_cached_by_path_mtime_and_size(self) -> None:
        game_sound.set_enabled(False)  # creates the file through the module
        with mock.patch.object(
            game_sound, "read_json_file", wraps=game_sound.read_json_file
        ) as m_read:
            self.assertFalse(game_sound.enabled())
            self.assertFalse(game_sound.enabled())
            self.assertFalse(game_sound.mute_enabled())
            self.assertEqual(m_read.call_count, 1)

            # A write through the module drops the cache: visible immediately.
            game_sound.set_mute_enabled(True)
            self.assertTrue(game_sound.enabled())
            self.assertTrue(game_sound.enabled())
            self.assertEqual(m_read.call_count, 2)

            # Mutating what _read() returned must not leak into the cache.
            snapshot = game_sound._read()
            snapshot[game_sound.MUTE_KEY] = False
            self.assertTrue(game_sound.enabled())
            self.assertEqual(m_read.call_count, 2)

            # Another process edits the file: (path, mtime_ns, size) changes.
            path = Path(game_sound.SETTINGS_FILE)
            old = path.stat()
            path.write_text(
                json.dumps({game_sound.MUTE_KEY: False, "pad": "x" * 16}), encoding="utf-8"
            )
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + 5_000_000))
            self.assertFalse(game_sound.enabled())
            self.assertEqual(m_read.call_count, 3)

    def _com_env(self, fake_ole: _FakeOle32):
        fake_windll = types.SimpleNamespace(
            ole32=fake_ole,
            kernel32=types.SimpleNamespace(ProcessIdToSessionId=lambda *_args: 0),
        )
        return (
            mock.patch.object(game_sound, "sys", _FakeSys()),
            mock.patch.object(ctypes, "windll", fake_windll, create=True),
        )

    def test_steady_state_holding_does_not_enter_com_or_rescan_mixer(self) -> None:
        vol = _FakeVolume(muted=False)
        self.fake_mixer.by_pid[4242] = [vol]
        game_sound.set_mute_enabled(True)
        fake_ole = _FakeOle32(game_sound.S_OK)
        com_sys, com_windll = self._com_env(fake_ole)
        with com_sys, com_windll:
            game_sound.follow(True, 4242, now=10.0)
            self.assertTrue(game_sound.holding())
            self.assertTrue(vol.muted)
            self.assertEqual(fake_ole.init_calls, [(None, 0)])
            self.assertEqual(fake_ole.uninit_calls, 1)
            self.assertEqual(self.fake_mixer.calls, 1)

            # Steady state: same game still running, already muted -> no COM,
            # no mixer scan, no SetMute.
            fake_ole.init_calls.clear()
            fake_ole.uninit_calls = 0
            vol.calls.clear()
            for now in (11.0, 12.0, 13.0, 14.0, 15.0):
                game_sound.follow(True, 4242, now=now)
            self.assertEqual(fake_ole.init_calls, [])
            self.assertEqual(fake_ole.uninit_calls, 0)
            self.assertEqual(vol.calls, [])
            self.assertEqual(self.fake_mixer.calls, 1)

            # The run ended: restoring is a real state change -> one COM trip.
            game_sound.follow(False, 4242, now=16.0)
            self.assertFalse(game_sound.holding())
            self.assertFalse(vol.muted)
            self.assertEqual(fake_ole.init_calls, [(None, 0)])
            self.assertEqual(fake_ole.uninit_calls, 1)
            self.assertEqual(self.fake_mixer.calls, 2)

            # Not running, nothing owed -> owed check is gated and never enters COM.
            fake_ole.init_calls.clear()
            fake_ole.uninit_calls = 0
            game_sound.follow(False, 4242, now=17.0)
            self.assertEqual(fake_ole.init_calls, [])
            self.assertEqual(fake_ole.uninit_calls, 0)

    def test_follow_short_circuits_without_window_or_held_mute(self) -> None:
        fake_ole = _FakeOle32(game_sound.S_OK)
        com_sys, com_windll = self._com_env(fake_ole)
        with com_sys, com_windll:
            game_sound.follow(False, 0)
            game_sound.follow(True, 0)
            game_sound.follow(False, 0, now=5.0)
        self.assertEqual(fake_ole.init_calls, [])
        self.assertEqual(self.fake_mixer.calls, 0)
        self.assertEqual(game_sound.pid_of(0), 0)

    def test_retry_gate_stays_out_of_com_between_retries(self) -> None:
        # The game window exists (pid known) but has no audio session yet.
        self.fake_mixer.by_pid.pop(4242, None)
        game_sound.set_mute_enabled(True)
        fake_ole = _FakeOle32(game_sound.S_OK)
        com_sys, com_windll = self._com_env(fake_ole)
        with com_sys, com_windll:
            game_sound.follow(True, 4242, now=10.0)
            self.assertEqual(fake_ole.init_calls, [(None, 0)])
            self.assertEqual(fake_ole.uninit_calls, 1)

            fake_ole.init_calls.clear()
            fake_ole.uninit_calls = 0
            for now in (10.5, 11.0, 12.0):
                game_sound.follow(True, 4242, now=now)
            self.assertEqual(fake_ole.init_calls, [])
            self.assertEqual(fake_ole.uninit_calls, 0)

            game_sound.follow(True, 4242, now=13.0)  # retry due
            self.assertEqual(fake_ole.init_calls, [(None, 0)])
            self.assertEqual(fake_ole.uninit_calls, 1)

    def test_is_game_name_lookup_is_cached_for_process_cache_seconds(self) -> None:
        fake_time = _FakeTime(100.0)
        fake_proc = mock.Mock()
        fake_proc.name.return_value = "nikke.exe"
        with (
            mock.patch.object(game_sound, "time", fake_time),
            mock.patch("psutil.Process", return_value=fake_proc) as m_proc,
        ):
            self.assertTrue(game_sound._is_game(4242))
            self.assertTrue(game_sound._is_game(4242))
            self.assertTrue(game_sound._is_game(4242))
            self.assertEqual(m_proc.call_count, 1)

            fake_time.now += game_sound.PROCESS_CACHE_SECONDS + 0.5
            self.assertTrue(game_sound._is_game(4242))
            self.assertEqual(m_proc.call_count, 2)
            self.assertGreaterEqual(game_sound.PROCESS_CACHE_SECONDS, 10.0)

    def test_pid_of_caches_window_process_within_ttl(self) -> None:
        fake_time = _FakeTime(100.0)
        fake_proc = mock.Mock()
        fake_proc.name.return_value = "NIKKE.exe"

        def _fill_pid(out_ptr):
            def _call(_hwnd, ref):
                ref._obj.value = 4242
                return 1

            return _call

        user32 = types.SimpleNamespace(GetWindowThreadProcessId=mock.Mock(side_effect=_fill_pid(None)))
        with (
            mock.patch.object(game_sound, "sys", _FakeSys()),
            mock.patch.object(
                ctypes, "windll", types.SimpleNamespace(user32=user32), create=True
            ),
            mock.patch.object(game_sound, "time", fake_time),
            mock.patch("psutil.Process", return_value=fake_proc) as m_proc,
        ):
            self.assertEqual(game_sound.pid_of(777), 4242)
            self.assertEqual(game_sound.pid_of(777), 4242)
            self.assertEqual(user32.GetWindowThreadProcessId.call_count, 1)
            self.assertEqual(m_proc.call_count, 1)

            fake_time.now += 0.5
            self.assertEqual(game_sound.pid_of(777), 4242)
            self.assertEqual(user32.GetWindowThreadProcessId.call_count, 1)

            fake_time.now += game_sound.PROCESS_CACHE_SECONDS + 0.1
            self.assertEqual(game_sound.pid_of(777), 4242)
            self.assertEqual(user32.GetWindowThreadProcessId.call_count, 2)
            self.assertEqual(m_proc.call_count, 2)

    def test_sound_watch_tick_without_window_skips_pid_lookup_and_follow(self) -> None:
        hwnd_win = types.SimpleNamespace(hwnd=0, to_handle_mute=True)
        fake_og = types.SimpleNamespace(
            executor=types.SimpleNamespace(current_task=None, onetime_tasks=[], trigger_tasks=[]),
            device_manager=types.SimpleNamespace(hwnd_window=hwnd_win),
        )
        shell_data.set_og_override(fake_og)
        try:
            with (
                mock.patch.object(game_sound, "pid_of") as m_pid,
                mock.patch.object(game_sound, "follow") as m_follow,
            ):
                sound_watch.tick()
        finally:
            shell_data.set_og_override(None)
        m_pid.assert_not_called()
        m_follow.assert_not_called()
        self.assertTrue(hwnd_win.to_handle_mute)

    def test_sound_watch_tick_steady_state_does_not_enter_com_again(self) -> None:
        task = types.SimpleNamespace(_start_after_login=False)
        hwnd_win = types.SimpleNamespace(hwnd=888, to_handle_mute=True)
        fake_og = types.SimpleNamespace(
            executor=types.SimpleNamespace(
                current_task=task, onetime_tasks=[task], trigger_tasks=[]
            ),
            device_manager=types.SimpleNamespace(hwnd_window=hwnd_win),
        )
        vol = _FakeVolume(muted=False)
        self.fake_mixer.by_pid[9001] = [vol]
        game_sound.set_mute_enabled(True)
        fake_ole = _FakeOle32(game_sound.S_OK)
        com_sys, com_windll = self._com_env(fake_ole)
        shell_data.set_og_override(fake_og)
        try:
            with (
                com_sys,
                com_windll,
                mock.patch.object(game_sound, "pid_of", return_value=9001),
            ):
                sound_watch.tick()
                self.assertTrue(game_sound.holding())
                self.assertFalse(hwnd_win.to_handle_mute)
                self.assertEqual(fake_ole.init_calls, [(None, 0)])
                self.assertEqual(fake_ole.uninit_calls, 1)
                self.assertEqual(self.fake_mixer.calls, 1)

                fake_ole.init_calls.clear()
                fake_ole.uninit_calls = 0
                for _ in range(5):
                    sound_watch.tick()
                self.assertEqual(fake_ole.init_calls, [])
                self.assertEqual(fake_ole.uninit_calls, 0)
                self.assertEqual(self.fake_mixer.calls, 1)
                self.assertFalse(hwnd_win.to_handle_mute)
        finally:
            shell_data.set_og_override(None)


# --------------------------------------------------------------------------- game_status_bar cache


class GameStatusBarCacheTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_file = game_status_bar.SETTINGS_FILE
        game_status_bar.SETTINGS_FILE = Path(self._tmp.name) / "game_status_bar.json"
        game_status_bar._invalidate_read_cache()

    def tearDown(self) -> None:
        game_status_bar.SETTINGS_FILE = self._orig_file
        game_status_bar._invalidate_read_cache()
        self._tmp.cleanup()

    def test_missing_file_defaults(self) -> None:
        self.assertFalse(game_status_bar.enabled())
        self.assertFalse(game_status_bar.show_enabled())
        self.assertTrue(game_status_bar.pinned())
        self.assertEqual(game_status_bar.offset(), (0, 0))

    def test_read_cache_is_keyed_by_path_mtime_and_size_and_writes_refresh(self) -> None:
        game_status_bar.set_enabled(False)  # creates the file
        with mock.patch.object(
            game_status_bar, "read_json_file", wraps=game_status_bar.read_json_file
        ) as m_read:
            # Several callers a second (enabled + pinned + offset) parse once.
            self.assertFalse(game_status_bar.enabled())
            self.assertFalse(game_status_bar.show_enabled())
            self.assertTrue(game_status_bar.pinned())
            self.assertEqual(game_status_bar.offset(), (0, 0))
            self.assertEqual(m_read.call_count, 1)

            # Writes are visible at once even if size/mtime stayed in the same grain.
            game_status_bar.set_enabled(True)
            self.assertTrue(game_status_bar.enabled())
            self.assertTrue(game_status_bar.enabled())
            self.assertEqual(m_read.call_count, 2)

            game_status_bar.set_pinned(False)
            self.assertFalse(game_status_bar.pinned())
            game_status_bar.set_offset(12, -8)
            self.assertEqual(game_status_bar.offset(), (12, -8))
            self.assertEqual(m_read.call_count, 4)

            # Editing the returned dict must not poison the cache.
            snapshot = game_status_bar._read()
            snapshot[game_status_bar.PIN_KEY] = True
            self.assertFalse(game_status_bar.pinned())
            self.assertEqual(m_read.call_count, 4)

            # The tool in 桌面分身 edits the file: path/mtime_ns/size changes.
            path = Path(game_status_bar.SETTINGS_FILE)
            old = path.stat()
            payload = {"show_on_game": False, "pinned": True, "offset": [3, 4], "from": "clone"}
            path.write_text(json.dumps(payload), encoding="utf-8")
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns + 5_000_000))
            self.assertFalse(game_status_bar.enabled())
            self.assertTrue(game_status_bar.pinned())
            self.assertEqual(game_status_bar.offset(), (3, 4))
            self.assertEqual(m_read.call_count, 5)


# --------------------------------------------------------------------------- wegame_guard


class WeGameGuardHungCaptureTest(unittest.TestCase):
    def setUp(self) -> None:
        wegame_guard.reset_wegame_guard_state()

    def tearDown(self) -> None:
        wegame_guard.reset_wegame_guard_state()

    @unittest.skipUnless(os.name == "nt", "capture_window_bgr is Windows only")
    def test_hung_window_skips_printwindow(self) -> None:
        win = wegame_guard.WeGameWindow(
            1234, "wegame.exe", "WeGame", 800, 600, hwnd=4321, left=10, top=20
        )
        user32 = types.SimpleNamespace(
            IsHungAppWindow=mock.Mock(return_value=True),
            GetWindowDC=mock.Mock(return_value=33),
            PrintWindow=mock.Mock(return_value=1),
            GetDC=mock.Mock(return_value=0),
            ReleaseDC=mock.Mock(),
        )
        gdi32 = mock.MagicMock()
        windll = types.SimpleNamespace(user32=user32, gdi32=gdi32)
        with mock.patch.object(ctypes, "windll", windll, create=True):
            self.assertIsNone(wegame_guard.capture_window_bgr(win))
        user32.IsHungAppWindow.assert_called_once_with(4321)
        user32.GetWindowDC.assert_not_called()
        user32.PrintWindow.assert_not_called()
        gdi32.CreateCompatibleDC.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "capture_window_bgr is Windows only")
    def test_responding_window_checks_hung_then_calls_printwindow(self) -> None:
        w, h = 800, 600
        bits = (ctypes.c_uint8 * (w * h * 4))()

        def _create_dib(_mem_dc, _bmi, _usage, bits_ref, _section, _offset):
            bits_ref._obj.value = ctypes.addressof(bits)
            return 22

        user32 = types.SimpleNamespace(
            IsHungAppWindow=mock.Mock(return_value=False),
            GetWindowDC=mock.Mock(return_value=33),
            PrintWindow=mock.Mock(return_value=0),
            GetDC=mock.Mock(return_value=0),
            ReleaseDC=mock.Mock(),
        )
        gdi32 = mock.MagicMock()
        gdi32.CreateCompatibleDC.return_value = 11
        gdi32.CreateDIBSection.side_effect = _create_dib
        gdi32.SelectObject.return_value = 44
        windll = types.SimpleNamespace(user32=user32, gdi32=gdi32)
        win = wegame_guard.WeGameWindow(1234, "wegame.exe", "WeGame", w, h, hwnd=4321)
        with mock.patch.object(ctypes, "windll", windll, create=True):
            # All-black frame -> below the brightness floor; None either way.
            self.assertIsNone(wegame_guard.capture_window_bgr(win))
        user32.IsHungAppWindow.assert_called_once_with(4321)
        user32.GetWindowDC.assert_called_once_with(4321)
        user32.PrintWindow.assert_called_once_with(4321, 11, 2)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += float(seconds)


class _HwndWindow:
    def __init__(self, appear_at: float, clock: _Clock) -> None:
        self.hwnd = 0
        self.width = 0
        self.height = 0
        self._appear_at = appear_at
        self._clock = clock

    def do_update_window_size(self) -> None:
        if self._clock() >= self._appear_at:
            self.hwnd = 123456
            self.width = 1600
            self.height = 900
        else:
            self.hwnd = 0
            self.width = 0
            self.height = 0


class _Controller:
    STARTED_WINDOW_MIN_SIZE = (100, 100)
    STARTED_WINDOW_STABLE_SECONDS = 2.0
    STARTED_WINDOW_POLL_INTERVAL = 1.0

    def __init__(self, start_timeout: float = 30.0) -> None:
        self.start_timeout = start_timeout
        self.exit_event = None

    @staticmethod
    def tr(text: str) -> str:
        return text


class WeGameAutoClickProbeIntervalTest(unittest.TestCase):
    def setUp(self) -> None:
        wegame_guard.reset_wegame_guard_state()

    def tearDown(self) -> None:
        wegame_guard.reset_wegame_guard_state()

    def test_failed_auto_click_is_probed_every_probe_interval_not_every_second(self) -> None:
        self.assertGreaterEqual(wegame_guard.AUTO_CLICK_PROBE_INTERVAL_SECONDS, 2.5)
        self.assertLessEqual(wegame_guard.AUTO_CLICK_PROBE_INTERVAL_SECONDS, 3.0)

        clock = _Clock()
        ctrl = _Controller(start_timeout=30.0)
        hwnd = _HwndWindow(appear_at=16.0, clock=clock)
        probes: list[float] = []

        def fake_auto_click(_wins) -> bool:
            probes.append(clock())
            return False  # launch button not seen yet: retry slowly

        ok = wegame_guard.wait_for_started_window(
            ctrl,
            get_hwnd_window=lambda: hwnd,
            find_windows=lambda: (
                [wegame_guard.WeGameWindow(101, "wegame.exe", "WeGame", 1080, 608, hwnd=12345)]
                if clock() < 15.0
                else []
            ),
            find_processes=lambda: ["wegame.exe"],
            emit_starting=lambda *_args: None,
            notify=lambda *_args: None,
            try_auto_click=fake_auto_click,
            clock=clock,
            sleep=clock.sleep,
            grace_seconds=30.0,
            max_wait_seconds=60.0,
            post_login_grace_seconds=20.0,
        )

        self.assertTrue(ok)
        self.assertGreaterEqual(len(probes), 2)
        self.assertGreaterEqual(probes[0], wegame_guard.AUTO_CLICK_SETTLE_SECONDS)
        gaps = [later - earlier for earlier, later in zip(probes, probes[1:])]
        for gap in gaps:
            self.assertGreaterEqual(gap, wegame_guard.AUTO_CLICK_PROBE_INTERVAL_SECONDS - 1e-9)
        # The window is visible for 15 s; the old every-1s polling probed 13
        # times from t=2 s on, the spaced probing only a handful of times.
        self.assertLessEqual(len(probes), 6)
        self.assertEqual(wegame_guard.current_wait_stage(), "")


# --------------------------------------------------------------------------- scheduled_start


class ScheduledStartPriorityTest(unittest.TestCase):
    def test_task_xml_priority_is_normal_4(self) -> None:
        xml = scheduled_start.task_xml(
            types.SimpleNamespace(wake=False, active_slots=lambda: []),
            ("python.exe", "main.py", r"D:\ANTIGRAVITY\yes_nikke"),
            user="tester",
            now=None,
            triggers="<TimeTrigger/>",
        )
        self.assertIn("<Priority>4</Priority>", xml)
        self.assertNotIn("<Priority>5</Priority>", xml)


if __name__ == "__main__":
    unittest.main()