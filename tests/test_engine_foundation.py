"""Wave 2 核心引擎与工具模块综合单元测试。

覆盖：game_day 时间基准、accounts 多账号隔离、day_record、wait_settings、
wait_tally、settle、stop_exc、click_jitter、disk_cleanup、fps_tools、letterbox、
maintenance_notice、player_call、run_notify（Server酱 + Webhook）、
report_upload、report_github、OCR 工具链、colour_rules/colour_check、
failure_reason、scheduler、weekly_ticks、task_notifications、run_log。
"""

from __future__ import annotations

import array
from datetime import datetime
import io
import json
import logging
import os
from pathlib import Path
import random
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import wave
import zipfile

import numpy as np

from yes_nk.utils import (
    accounts,
    click_jitter,
    colour_check,
    colour_rules,
    day_record,
    disk_cleanup,
    fps_tools,
    game_day,
    letterbox,
    maintenance_notice,
    ocr_count,
    ocr_numbers,
    ocr_reread,
    ocr_size,
    ocr_utils,
    player_call,
    report_github,
    report_upload,
    run_notify,
    settle,
    stop_exc,
    wait_settings,
    wait_tally,
)
from yes_nk.tasks import (
    failure_reason,
    run_log,
    scheduler,
    task_notifications,
    weekly_ticks,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _ts(*args) -> float:
    return datetime(*args, tzinfo=game_day.GAME_TZ).timestamp()


def _compiled(filename: str, source: str, name: str):
    namespace: dict = {}
    exec(compile(source, filename, "exec"), namespace)
    return namespace[name]


class _TempCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp_dir = tempfile.TemporaryDirectory(prefix="yes-nk-engine-")
        self.tmp = Path(self._tmp_dir.name)
        self.addCleanup(self._tmp_dir.cleanup)

    def patch_attr(self, target, name: str, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def accounts_in_tmp(self) -> None:
        accounts.set_root(self.tmp)
        accounts.reset_cache()

        def _restore() -> None:
            accounts.set_root(None)
            accounts.reset_cache()

        self.addCleanup(_restore)


# ---------------------------------------------------------------------------
# game_day
# ---------------------------------------------------------------------------


class GameDayTests(unittest.TestCase):
    def test_constants_and_daily_boundary(self) -> None:
        self.assertEqual(game_day.GAME_TZ.utcoffset(None).total_seconds(), 8 * 3600)
        self.assertEqual(game_day.DAILY_REFRESH_HOUR, 4)
        self.assertIs(game_day.BEIJING_TZ, game_day.GAME_TZ)

        before = _ts(2026, 11, 23, 3, 59, 0)
        at = _ts(2026, 11, 23, 4, 0, 0)
        self.assertEqual(game_day.game_day_key(before), "2026-11-22")
        self.assertEqual(game_day.game_day_key(at), "2026-11-23")
        self.assertEqual(game_day.game_day_key(at + 86399), "2026-11-23")
        self.assertEqual(game_day.game_day_key(at + 86400), "2026-11-24")
        self.assertAlmostEqual(game_day.day_start_ts(at), at)
        self.assertAlmostEqual(game_day.day_start_ts(before), _ts(2026, 11, 22, 4, 0, 0))

    def test_week_and_month_boundaries(self) -> None:
        # 2026-12-14 is a Monday.
        self.assertEqual(datetime(2026, 12, 14).weekday(), 0)
        monday_before = _ts(2026, 12, 14, 3, 59, 0)
        monday_at = _ts(2026, 12, 14, 4, 0, 0)
        self.assertAlmostEqual(game_day.week_start_ts(monday_at), monday_at)
        self.assertAlmostEqual(game_day.week_start_ts(monday_before), _ts(2026, 12, 7, 4, 0, 0))
        wednesday = _ts(2026, 12, 16, 10, 0, 0)
        self.assertAlmostEqual(game_day.week_start_ts(wednesday), monday_at)
        self.assertAlmostEqual(game_day.week_start_ts(monday_at + 7 * 86400), monday_at + 7 * 86400)

        month_before = _ts(2026, 12, 1, 3, 59, 0)
        month_at = _ts(2026, 12, 1, 4, 0, 0)
        self.assertAlmostEqual(game_day.month_start_ts(month_at), month_at)
        self.assertAlmostEqual(game_day.month_start_ts(month_before), _ts(2026, 11, 1, 4, 0, 0))
        # Jan 1 03:59 belongs to December of last year.
        self.assertAlmostEqual(
            game_day.month_start_ts(_ts(2027, 1, 1, 3, 59, 0)),
            _ts(2026, 12, 1, 4, 0, 0),
        )

    def test_next_reset_anchors(self) -> None:
        before = _ts(2026, 12, 14, 3, 59, 0)
        at = _ts(2026, 12, 14, 4, 0, 0)
        self.assertAlmostEqual(game_day.next_daily_reset_ts(before), at)
        self.assertAlmostEqual(
            game_day.next_daily_reset_ts(at), _ts(2026, 12, 15, 4, 0, 0)
        )
        self.assertAlmostEqual(game_day.next_weekly_reset_ts(before), at)
        self.assertAlmostEqual(
            game_day.next_weekly_reset_ts(at), _ts(2026, 12, 21, 4, 0, 0)
        )
        self.assertAlmostEqual(
            game_day.next_weekly_reset_ts(_ts(2026, 12, 16, 10, 0, 0)),
            _ts(2026, 12, 21, 4, 0, 0),
        )


# ---------------------------------------------------------------------------
# accounts & day_record
# ---------------------------------------------------------------------------


class AccountsTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.accounts_in_tmp()

    def test_fresh_install_is_account_one(self) -> None:
        self.assertEqual(accounts.unreadable(), "")
        self.assertEqual([a.id for a in accounts.accounts()], ["1"])
        self.assertEqual(accounts.current_id(), "1")
        self.assertEqual(accounts.current().id, "1")
        self.assertFalse(accounts.has_several())
        self.assertIsNone(accounts.avatar_path(accounts.current()))

    def test_add_rename_avatar_delete_and_limits(self) -> None:
        second = accounts.add("小号", ticks={"邮箱一键领取": True, "好友友情点互赠": False})
        self.assertEqual(second.id, "2")
        self.assertEqual(second.name, "小号")
        self.assertTrue(accounts.has_several())
        self.assertEqual(
            accounts.saved_ticks("2"),
            {"邮箱一键领取": True, "好友友情点互赠": False},
        )

        accounts.rename("2", "  第二个号  ")
        self.assertEqual(accounts.current().id, "1")
        named = {a.id: a for a in accounts.accounts()}
        self.assertEqual(named["2"].name, "第二个号")

        source = self.tmp / "avatar.png"
        source.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        accounts.set_avatar("2", source)
        named = {a.id: a for a in accounts.accounts()}
        self.assertTrue(named["2"].avatar.endswith(".png"))
        avatar_file = accounts.avatar_path(named["2"])
        self.assertIsNotNone(avatar_file)
        assert avatar_file is not None
        self.assertEqual(avatar_file.read_bytes(), source.read_bytes())

        bad = self.tmp / "avatar.txt"
        bad.write_text("x", encoding="utf-8")
        with self.assertRaises(accounts.AccountError):
            accounts.set_avatar("2", bad)

        accounts.set_avatar("2", None)
        named = {a.id: a for a in accounts.accounts()}
        self.assertEqual(named["2"].avatar, "")
        self.assertIsNone(accounts.avatar_path(named["2"]))

        with self.assertRaises(accounts.AccountError):
            accounts.delete("1")
        self.assertTrue(accounts.switch("2"))
        with self.assertRaises(accounts.AccountError):
            accounts.delete("2")
        accounts.switch("1")
        accounts.delete("2")
        self.assertFalse(accounts.has_several())

        for number in range(2, accounts.MAX_ACCOUNTS + 1):
            accounts.add(f"号{number}")
        self.assertEqual(len(accounts.accounts()), accounts.MAX_ACCOUNTS)
        with self.assertRaises(accounts.AccountError) as ctx:
            accounts.add("超限")
        self.assertEqual(str(ctx.exception), "full")

    def test_delete_removes_account_folder(self) -> None:
        accounts.add("B")
        folder = self.tmp / "configs" / "accounts" / "2"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "x.json").write_text("{}", encoding="utf-8")
        accounts.delete("2")
        self.assertFalse(folder.exists())

    def test_scoped_and_switch_ticks(self) -> None:
        base = self.tmp / "configs" / "task_run_history.json"
        self.assertIs(accounts.scoped(base), base)
        self.assertEqual(accounts.scoped(str(base)), str(base))

        accounts.add("B", ticks={"邮箱一键领取": False, "好友友情点互赠": True})
        accounts.add("C")
        scoped = accounts.scoped(base, account_id="2")
        self.assertEqual(scoped, self.tmp / "configs" / "accounts" / "2" / "task_run_history.json")
        scoped_str = accounts.scoped(str(base), account_id="3")
        self.assertIsInstance(scoped_str, str)
        self.assertTrue(scoped_str.endswith(os.path.join("accounts", "3", "task_run_history.json")))

        config = {"邮箱一键领取": True, "好友友情点互赠": True, "其他": True}
        keys = ("邮箱一键领取", "好友友情点互赠")
        self.assertTrue(accounts.switch("2", config=config, tick_keys=keys))
        self.assertEqual(accounts.current_id(), "2")
        self.assertFalse(config["邮箱一键领取"])
        self.assertTrue(config["好友友情点互赠"])
        self.assertEqual(config["其他"], True)
        self.assertEqual(
            accounts.saved_ticks("1"),
            {"邮箱一键领取": True, "好友友情点互赠": True},
        )
        self.assertEqual(accounts.scoped(base), base.parent / "accounts" / "2" / base.name)
        self.assertFalse(accounts.switch("2", config=config, tick_keys=keys))
        with self.assertRaises(accounts.AccountError):
            accounts.switch("99")
        # Switching to a fresh account without saved ticks leaves config alone.
        config["其他"] = False
        self.assertTrue(accounts.switch("3", config=config, tick_keys=keys))
        self.assertEqual(accounts.current_id(), "3")
        self.assertEqual(accounts.saved_ticks("3"), {})
        self.assertFalse(config["其他"])

    def test_corruption_and_busy_recovery(self) -> None:
        configs = self.tmp / "configs"
        configs.mkdir(parents=True, exist_ok=True)
        path = configs / "accounts.json"
        path.write_text("{not json", encoding="utf-8")
        accounts.reset_cache()
        self.assertEqual(accounts.unreadable(), accounts.BROKEN)
        self.assertTrue(Path(f"{path}.corrupt").is_file())
        self.assertEqual([a.id for a in accounts.accounts()], ["1"])
        self.assertEqual(accounts.current_id(), "1")

        path.write_text("[]", encoding="utf-8")
        accounts.reset_cache()
        self.assertEqual(accounts.unreadable(), accounts.BROKEN)

        path.write_text(
            json.dumps({"current": "2", "accounts": [{"id": "1"}, {"id": "2", "name": "二"}]}),
            encoding="utf-8",
        )
        accounts.reset_cache()
        self.assertEqual(accounts.unreadable(), "")
        self.assertEqual(accounts.current_id(), "2")
        self.assertEqual(accounts.current().name, "二")

        # BUSY: held open elsewhere; last good list is used.
        accounts._last_good = {"accounts": [{"id": "1"}, {"id": "2", "name": "旧"}]}
        accounts._cache = None
        with mock.patch.object(
            accounts, "read_text_retrying", side_effect=OSError("held open")
        ):
            self.assertEqual(accounts.unreadable(), accounts.BUSY)
            self.assertEqual([a.id for a in accounts.accounts()], ["1", "2"])
        accounts._last_good = None

    def test_atomic_write_leaves_no_temp_files(self) -> None:
        accounts.add("B")
        leftovers = list((self.tmp / "configs").glob("*.tmp"))
        self.assertEqual(leftovers, [])
        saved = json.loads((self.tmp / "configs" / "accounts.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["accounts"][1]["name"], "B")


class DayRecordTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.accounts_in_tmp()
        self._active_patch = mock.patch.object(
            sys.modules["yes_nk.utils.test_run"], "active", return_value=False
        )
        self._active_patch.start()
        self.addCleanup(self._active_patch.stop)

    def test_record_and_day_boundary(self) -> None:
        relative = self.tmp / "configs" / "day_mail.json"
        before_reset = _ts(2026, 12, 16, 3, 59, 0)
        at_reset = _ts(2026, 12, 16, 4, 0, 0)
        self.assertFalse(day_record.done_today(relative, now=before_reset))
        day_record.record_today(relative, now=before_reset)
        self.assertTrue(day_record.done_today(relative, now=before_reset + 30))
        self.assertFalse(day_record.done_today(relative, now=at_reset))
        self.assertEqual(json.loads(relative.read_text(encoding="utf-8")), {"day": "2026-12-15"})
        day_record.record_today(relative, now=at_reset)
        self.assertTrue(day_record.done_today(relative, now=at_reset + 3600))
        self.assertEqual(day_record.game_day(at_reset), "2026-12-16")

    def test_corrupt_file_is_not_done(self) -> None:
        relative = self.tmp / "configs" / "day_broken.json"
        relative.parent.mkdir(parents=True, exist_ok=True)
        relative.write_text("bad-json", encoding="utf-8")
        self.assertFalse(day_record.done_today(relative))
        relative.write_text(json.dumps({"day": 123}), encoding="utf-8")
        self.assertFalse(day_record.done_today(relative))

    def test_account_scoping(self) -> None:
        accounts.add("B")
        relative = self.tmp / "configs" / "day_shop.json"
        now = _ts(2026, 12, 16, 10, 0, 0)
        day_record.record_today(relative, now=now)
        self.assertTrue(day_record.done_today(relative, now=now))
        accounts.switch("2")
        self.assertFalse(day_record.done_today(relative, now=now))
        second = self.tmp / "configs" / "accounts" / "2" / "day_shop.json"
        day_record.record_today(relative, now=now)
        self.assertTrue(second.is_file())
        self.assertTrue(day_record.done_today(relative, now=now))


# ---------------------------------------------------------------------------
# wait_settings / wait_tally / settle / stop_exc / click_jitter
# ---------------------------------------------------------------------------


class WaitSettingsTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.settings_file = self.tmp / "configs" / "wait_settings.json"
        self.patch_attr(wait_settings, "SETTINGS_FILE", self.settings_file)

    def test_defaults_clamp_and_persist(self) -> None:
        self.assertEqual(wait_settings.get(wait_settings.START_TIMEOUT), 180)
        self.assertEqual(wait_settings.get(wait_settings.START_RETRIES), 1)
        self.assertEqual(wait_settings.get(wait_settings.LOGIN_HOME_WAIT), 300)
        self.assertEqual(wait_settings.get(wait_settings.LOGIN_GIVE_UP), 3)
        self.assertIsNone(wait_settings.saved(wait_settings.START_TIMEOUT))

        self.assertEqual(wait_settings.clamp(wait_settings.START_TIMEOUT, 1), 60)
        self.assertEqual(wait_settings.clamp(wait_settings.START_TIMEOUT, 9999), 600)
        self.assertEqual(wait_settings.clamp(wait_settings.START_RETRIES, -2), 0)
        self.assertEqual(wait_settings.clamp(wait_settings.START_TIMEOUT, "bad"), 180)

        wait_settings.set_values(
            {
                wait_settings.START_TIMEOUT: 5,
                wait_settings.LOGIN_HOME_WAIT: 600,
                wait_settings.LOGIN_GIVE_UP: 99,
            }
        )
        self.assertEqual(wait_settings.get(wait_settings.START_TIMEOUT), 60)
        self.assertEqual(wait_settings.get(wait_settings.LOGIN_HOME_WAIT), 600)
        self.assertEqual(wait_settings.get(wait_settings.LOGIN_GIVE_UP), 10)
        self.assertEqual(wait_settings.get(wait_settings.START_RETRIES), 1)
        saved = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["start_timeout"], 60)

        # A saved out-of-range value is clamped on read.
        self.settings_file.write_text(json.dumps({"login_home_wait": 99999}), encoding="utf-8")
        self.assertEqual(wait_settings.get(wait_settings.LOGIN_HOME_WAIT), 900)

    def test_speed_mode_and_scaled(self) -> None:
        self.assertEqual(wait_settings.speed_mode(), "normal")
        self.assertEqual(wait_settings.wait_scale(), 1.0)
        self.assertEqual(wait_settings.wait_scale("fast"), 0.75)
        self.assertAlmostEqual(wait_settings.wait_scale("safe"), 1.35)
        self.assertEqual(wait_settings.wait_scale("bogus"), 1.0)
        self.assertEqual(wait_settings.scaled(wait_settings.START_TIMEOUT), 180)
        self.assertEqual(wait_settings.set_speed_mode("fast"), "fast")
        self.assertEqual(wait_settings.speed_mode(), "fast")
        self.assertEqual(wait_settings.scaled(wait_settings.START_TIMEOUT), 135)
        self.assertEqual(wait_settings.scaled(wait_settings.LOGIN_HOME_WAIT, "safe"), 405)
        self.assertEqual(wait_settings.set_speed_mode("weird"), "normal")
        self.assertEqual(wait_settings.speed_mode(), "normal")
        self.settings_file.write_text(json.dumps({"speed_mode": "weird"}), encoding="utf-8")
        self.assertEqual(wait_settings.speed_mode(), "normal")


class WaitTallyTests(unittest.TestCase):
    def tearDown(self) -> None:
        wait_tally._tallies.clear()

    def test_pass_on_files_and_summary(self) -> None:
        self.assertEqual(
            wait_tally.PASS_ON_FILES,
            ("BaseNikkeTask.py", "press_confirm.py", "press_next.py", "real_pc_guard.py"),
        )
        self.assertEqual(wait_tally.summary(None), "固定等待共 0 秒。")
        self.assertIsNone(wait_tally.end())
        self.assertIsNone(wait_tally.place(None))

    def test_note_place_and_default_frame(self) -> None:
        ns_name = "C:/work/yes_nk/tasks/SampleTask.py"
        source = (
            "import sys\n"
            "import yes_nk.utils.wait_tally as wt\n"
            "def sleep(seconds):\n"
            "    wt.note(seconds)\n"
            "def run_task():\n"
            "    sleep(0.4)\n"
            "def place_here():\n"
            "    return wt.place(sys._getframe(0))\n"
            "def note_here(seconds):\n"
            "    wt.note(seconds, sys._getframe(0))\n"
        )
        namespace: dict = {}
        exec(compile(source, ns_name, "exec"), namespace)
        self.assertEqual(wait_tally.place(namespace["place_here"].__code__ and sys._getframe(0)), None)
        placed = namespace["place_here"]()
        assert placed is not None
        self.assertTrue(placed.startswith("SampleTask.py:"))

        wait_tally.begin()
        namespace["run_task"]()
        namespace["note_here"](1.25)
        namespace["note_here"](1.25)
        namespace["note_here"](0.5)
        namespace["note_here"](0)
        tally = wait_tally.end()
        assert tally is not None
        self.assertEqual(len(tally), 2)
        self.assertAlmostEqual(sum(v[1] for v in tally.values()), 3.4)
        self.assertEqual(sum(v[0] for v in tally.values()), 4)
        line = wait_tally.summary(tally)
        self.assertIn("固定等待共 3.4 秒（4 次）", line)
        self.assertIn("×3 共 3.0 秒", line)
        self.assertIn("SampleTask.py:", line)

    def test_pass_on_file_skips_helper_frame_and_wait_mouse_excluded(self) -> None:
        base_name = "C:/work/yes_nk/tasks/BaseNikkeTask.py"
        base_source = (
            "import sys\n"
            "import yes_nk.utils.wait_tally as wt\n"
            "def sleep(seconds):\n"
            "    wt.note(seconds, sys._getframe(0))\n"
            "def _wait_player_mouse(seconds):\n"
            "    wt.note(seconds, sys._getframe(0))\n"
        )
        base: dict = {}
        exec(compile(base_source, base_name, "exec"), base)
        caller_name = "C:/work/yes_nk/tasks/TaskA.py"
        caller_source = (
            "def task_sleeps(base_sleep):\n"
            "    base_sleep(0.3)\n"
            "def task_waits_mouse(base_wait):\n"
            "    base_wait(0.3)\n"
        )
        caller: dict = {}
        exec(compile(caller_source, caller_name, "exec"), caller)

        wait_tally.begin()
        caller["task_sleeps"](base["sleep"])
        tally = wait_tally.end()
        assert tally is not None
        self.assertEqual(len(tally), 1)
        where = next(iter(tally))
        self.assertEqual(where, "TaskA.py:2")
        self.assertNotIn("BaseNikkeTask.py", where)
        self.assertAlmostEqual(tally[where][1], 0.3)

        wait_tally.begin()
        caller["task_waits_mouse"](base["_wait_player_mouse"])
        tally = wait_tally.end()
        assert tally is not None
        self.assertEqual(len(tally), 0)

    def test_thread_isolation_and_invalid_input(self) -> None:
        wait_tally.begin()
        wait_tally.note("bad", sys._getframe(0))
        wait_tally.note(-1, sys._getframe(0))
        errors: list[Exception] = []

        def worker() -> None:
            try:
                ns = _compiled(
                    "C:/work/yes_nk/tasks/T.py",
                    "import sys\nimport yes_nk.utils.wait_tally as wt\n"
                    "def note():\n    wt.note(0.9, sys._getframe(0))\n",
                    "note",
                )
                ns()
            except Exception as exc:  # pragma: no cover - defensive
                errors.append(exc)

        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()
        self.assertEqual(errors, [])
        tally = wait_tally.end()
        assert tally is not None
        self.assertEqual(len(tally), 0)


class SettleTests(unittest.TestCase):
    def test_clock_fallback_and_mouse_guard(self) -> None:
        value = settle._clock()
        self.assertIsInstance(value, float)
        fake = types.SimpleNamespace(clock=lambda: 42.5)
        with mock.patch.dict(sys.modules, {"yes_nk.utils.mouse_guard": fake}):
            self.assertEqual(settle._clock(), 42.5)

    def test_settle_pause_bounds(self) -> None:
        slept: list[float] = []
        self.assertEqual(
            settle.settle_pause(slept.append, rand=lambda low, high: low), 0.1
        )
        self.assertEqual(
            settle.settle_pause(slept.append, rand=lambda low, high: high), 0.3
        )
        self.assertEqual(
            settle.settle_pause(slept.append, rand=lambda low, high: 0.99), 0.3
        )
        self.assertEqual(slept, [0.1, 0.3, 0.3])

    def test_wait_settled_success_adds_pause(self) -> None:
        frame = np.zeros((16, 16, 3), dtype=np.uint8)
        sleeps: list[float] = []
        checks: list[object] = []

        def check(f):
            checks.append(f)
            return "next"

        result = settle.wait_settled(
            lambda: frame,
            check,
            1.0,
            sleep=sleeps.append,
            poll=0.05,
            clock=lambda: 0.0,
        )
        self.assertEqual(result, "next")
        self.assertEqual(len(checks), 1)
        self.assertEqual(sleeps[0], 0.05)
        self.assertTrue(0.1 <= sleeps[1] <= 0.3)

    def test_wait_settled_timeout_and_last_look(self) -> None:
        frame = np.zeros((16, 16, 3), dtype=np.uint8)
        now = {"t": 0.0}
        sleeps: list[float] = []
        checks = {"n": 0}

        def clock() -> float:
            return now["t"]

        def sleep(seconds: float) -> None:
            sleeps.append(seconds)
            now["t"] += seconds

        def check(_frame):
            checks["n"] += 1
            return None

        result = settle.wait_settled(
            lambda: frame,
            check,
            0.15,
            sleep=sleep,
            poll=0.1,
            clock=clock,
        )
        self.assertIsNone(result)
        # look2 checked, look3 skipped (same still picture), timeout last_look checked again.
        self.assertEqual(checks["n"], 2)
        self.assertEqual(sleeps, [0.1, 0.1])

    def test_settled_moving_and_still_recheck(self) -> None:
        value = {"v": 0}

        def capture():
            value["v"] += 1
            return np.full((16, 16, 3), value["v"] * 40, dtype=np.uint8)

        checks = {"n": 0}

        def check(_frame):
            checks["n"] += 1
            return "ok"

        look = settle.Settled(capture, check, moving_hits=4)
        self.assertIsNone(look())
        self.assertIsNone(look())
        self.assertIsNone(look())
        self.assertEqual(look(), "ok")
        self.assertEqual(checks["n"], 2)
        self.assertEqual(look.checks, 2)

        still_frame = np.zeros((16, 16, 3), dtype=np.uint8)
        still_checks = {"n": 0}
        still = settle.Settled(
            lambda: still_frame,
            lambda _f: still_checks.__setitem__("n", still_checks["n"] + 1) or None,
        )
        for _ in range(4):
            self.assertIsNone(still())
        self.assertEqual(still_checks["n"], 2)

    def test_read_when_moved(self) -> None:
        dark = np.zeros((16, 16, 3), dtype=np.uint8)
        bright = np.full((16, 16, 3), 120, dtype=np.uint8)
        frames = [dark, dark, dark, bright]
        index = {"i": 0}
        reads = {"n": 0}

        def read(_frame):
            reads["n"] += 1
            return reads["n"]

        reader = settle.ReadWhenMoved(read)
        values = []
        for frame in frames:
            values.append(reader(frame))
        self.assertEqual(values, [1, 1, 2, 3])
        self.assertEqual(reader.reads, 3)
        self.assertEqual(reader.skipped, 0)

        reused = settle.ReadWhenMoved(lambda frame: "v", reuse=5)
        self.assertEqual(reused(dark), "v")
        self.assertEqual(reused(dark), "v")
        self.assertEqual(reused.reads, 1)
        self.assertEqual(reused.skipped, 1)
        never = settle.ReadWhenMoved(read, reuse_if=lambda _v: False)
        never(dark)
        never(dark)
        self.assertEqual(never.reads, 2)


class StopExcTests(unittest.TestCase):
    def test_normal_exception_is_not_stop(self) -> None:
        self.assertFalse(stop_exc.stopping())
        stop_exc.reraise_if_stopping()
        try:
            raise ValueError("boom")
        except ValueError:
            self.assertFalse(stop_exc.stopping())
            stop_exc.reraise_if_stopping()

    def test_fake_and_real_stop_exceptions(self) -> None:
        class FinishedException(Exception):
            pass

        class TaskDisabledException(Exception):
            pass

        for cls in (FinishedException, TaskDisabledException):
            try:
                raise cls("stop")
            except Exception:
                self.assertTrue(stop_exc.stopping())
                with self.assertRaises(cls):
                    stop_exc.reraise_if_stopping()

        try:
            from ok.task.exceptions import FinishedException as RealFinished
            from ok.task.exceptions import TaskDisabledException as RealDisabled
        except Exception:
            return
        for cls in (RealFinished, RealDisabled):
            try:
                raise cls("stop")
            except Exception:
                self.assertTrue(stop_exc.stopping())
                with self.assertRaises(cls):
                    stop_exc.reraise_if_stopping()


class ClickJitterTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.settings = self.tmp / "click_jitter.json"
        self.patch_attr(click_jitter, "SETTINGS_FILE", self.settings)
        self.patch_attr(click_jitter, "_cache", {"at": -1e9, "on": False})

    def test_enabled_toggle_and_persistence(self) -> None:
        self.assertFalse(click_jitter.enabled())
        click_jitter.set_enabled(True)
        self.assertTrue(click_jitter.enabled())
        self.assertEqual(json.loads(self.settings.read_text(encoding="utf-8")), {"enabled": True})
        click_jitter.set_enabled(False)
        self.assertFalse(click_jitter.enabled())

    def test_offset_point_distance_and_bounds(self) -> None:
        rng = random.Random(1234)
        found = 0
        for _ in range(50):
            point = click_jitter.offset_point(500, 400, 1920, 1080, rng=rng)
            if point is None:
                continue
            found += 1
            nx, ny = point
            dx, dy = nx - 500, ny - 400
            distance = (dx * dx + dy * dy) ** 0.5
            self.assertGreaterEqual(distance, click_jitter.OFFSET_MIN_PIXELS)
            self.assertLessEqual(distance, click_jitter.OFFSET_MAX_PIXELS)
            self.assertEqual((dx, dy), (round(dx), round(dy)))
            self.assertTrue(1 <= nx <= 1920 - 2)
            self.assertTrue(1 <= ny <= 1080 - 2)
        self.assertGreater(found, 0)

        self.assertIsNone(click_jitter.offset_point(50, 50, 0, 1080))
        # Near the corner offsets still stay inside the screen.
        corner = click_jitter.offset_point(2, 2, 1920, 1080, rng=random.Random(7))
        if corner is not None:
            self.assertGreaterEqual(corner[0], 1)
            self.assertGreaterEqual(corner[1], 1)

    def test_offset_point_area_clamping(self) -> None:
        area = (100, 100, 30, 24)
        center = (115, 112)
        rng = random.Random(99)
        seen = 0
        for _ in range(40):
            point = click_jitter.offset_point(*center, 1920, 1080, area=area, rng=rng)
            if point is None:
                continue
            seen += 1
            nx, ny = point
            self.assertTrue(100 + 1 <= nx <= 100 + 30 - 1)
            self.assertTrue(100 + 1 <= ny <= 100 + 24 - 1)
            distance = ((nx - center[0]) ** 2 + (ny - center[1]) ** 2) ** 0.5
            self.assertTrue(3.0 <= distance <= 5.0)
        self.assertGreater(seen, 0)
        # A 4x4 button cannot hold a 3~5 px offset at 1 px margin.
        self.assertIsNone(
            click_jitter.offset_point(102, 102, 1920, 1080, area=(100, 100, 4, 4), rng=rng)
        )

    def test_press_memory(self) -> None:
        now = {"t": 100.0}
        memory = click_jitter.PressMemory(clock=lambda: now["t"])
        self.assertTrue(memory.offset_allowed(50, 50))
        memory.remember(50, 50, True)
        self.assertFalse(memory.offset_allowed(50, 50))
        self.assertFalse(memory.offset_allowed(51.5, 50))
        self.assertTrue(memory.offset_allowed(60, 50))
        now["t"] += click_jitter.REPEAT_EXACT_SECONDS + 0.1
        self.assertTrue(memory.offset_allowed(50, 50))
        memory.remember(50, 50, False)
        self.assertTrue(memory.offset_allowed(50, 50))

    def test_delays_and_vary_after(self) -> None:
        rng = random.Random(5)
        for _ in range(20):
            delay = click_jitter.delay_before(rng)
            self.assertTrue(click_jitter.DELAY_MIN_SECONDS <= delay <= click_jitter.DELAY_MAX_SECONDS)
            varied = click_jitter.vary_after(0.5, rng)
            self.assertTrue(0.5 - click_jitter.DELAY_MAX_SECONDS <= varied <= 0.5 + click_jitter.DELAY_MAX_SECONDS)
        self.assertEqual(click_jitter.vary_after(0.05), 0.05)
        self.assertEqual(click_jitter.vary_after("bad"), "bad")

    def test_exact_area_mark_and_relative_box(self) -> None:
        task = types.SimpleNamespace()
        with click_jitter.exact(task):
            self.assertTrue(getattr(task, click_jitter.EXACT_ATTR))
            with click_jitter.area(task, (0.1, 0.2, 0.3, 0.4)):
                self.assertEqual(
                    getattr(task, click_jitter.AREA_ATTR), (0.1, 0.2, 0.3, 0.4)
                )
            self.assertIsNone(getattr(task, click_jitter.AREA_ATTR))
        self.assertIsNone(getattr(task, click_jitter.EXACT_ATTR))

        task2 = types.SimpleNamespace(**{click_jitter.EXACT_ATTR: False})
        with click_jitter.exact(task2):
            self.assertTrue(getattr(task2, click_jitter.EXACT_ATTR))
        self.assertIs(getattr(task2, click_jitter.EXACT_ATTR), False)

        box = types.SimpleNamespace(x=960, y=540, width=192, height=108)
        self.assertEqual(
            click_jitter.relative_box(box, 1920, 1080), (0.5, 0.5, 0.1, 0.1)
        )
        self.assertIsNone(click_jitter.relative_box(types.SimpleNamespace(x=1), 1920, 1080))
        self.assertIsNone(
            click_jitter.relative_box(
                types.SimpleNamespace(x=0, y=0, width=0, height=10), 1920, 1080
            )
        )
        self.assertIsNone(click_jitter.relative_box(box, 0, 0))


# ---------------------------------------------------------------------------
# disk_cleanup / fps_tools / letterbox / maintenance_notice
# ---------------------------------------------------------------------------


class DiskCleanupTests(_TempCase):
    def _file(self, relative: str, size: int, age_days: float = 0.0) -> Path:
        path = self.tmp / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        if age_days:
            stamp = time.time() - age_days * 86400
            os.utime(path, (stamp, stamp))
        return path

    def test_crash_log_trimming(self) -> None:
        logs = self.tmp / "logs"
        logs.mkdir(parents=True)
        empty = [logs / f"crash-empty-{i}.log" for i in range(3)]
        for path in empty:
            path.write_bytes(b"")
        filled = []
        base = time.time() - 1000
        for index in range(12):
            path = logs / f"crash-{index:02d}.log"
            path.write_bytes(b"content")
            stamp = base + index
            os.utime(path, (stamp, stamp))
            filled.append(path)
        current = filled[-1]
        freed = disk_cleanup.trim_crash_logs(logs, current)
        self.assertGreater(freed, 0)
        for path in empty:
            self.assertFalse(path.exists())
        remaining = sorted(logs.glob("crash-*.log"))
        self.assertLessEqual(len(remaining), disk_cleanup.CRASH_KEEP + 1)
        self.assertTrue(current.exists())
        self.assertFalse(filled[0].exists())

    def test_error_log_trim_keeps_tail(self) -> None:
        logs = self.tmp / "logs"
        logs.mkdir(parents=True)
        path = logs / "yes-nk_error.log"
        path.write_bytes(b"A" * 150 + b"B" * 100)
        freed = disk_cleanup.trim_log(path, max_bytes=100)
        self.assertGreater(freed, 0)
        data = path.read_bytes()
        self.assertEqual(data, b"B" * 50)
        self.assertEqual(disk_cleanup.trim_log(path, max_bytes=100), 0)

    def test_probe_outputs_age_and_size_cap(self) -> None:
        probes = self.tmp / "screenshots" / "probes"
        probes.mkdir(parents=True)
        old = probes / "old.png"
        old.write_bytes(b"1" * 10)
        stale = time.time() - 8 * 86400
        os.utime(old, (stale, stale))
        now = time.time()
        new_paths = []
        for index in range(4):
            path = probes / f"new-{index}.png"
            path.write_bytes(b"2" * 50)
            stamp = now - (10 - index)
            os.utime(path, (stamp, stamp))
            new_paths.append(path)
        freed = disk_cleanup.trim_probe_outputs(probes, now=now)
        self.assertGreater(freed, 0)
        self.assertFalse(old.exists())

        with mock.patch.object(disk_cleanup, "PROBE_MAX_BYTES", 120):
            freed += disk_cleanup.trim_probe_outputs(probes, now=now)
        remaining = list(probes.iterdir())
        self.assertLessEqual(sum(p.stat().st_size for p in remaining), 120)
        self.assertEqual(len(remaining), 2)
        self.assertTrue(new_paths[-1].exists())

    def test_old_run_logs_and_recorded_frames(self) -> None:
        configs = self.tmp / "configs"
        configs.mkdir(parents=True)
        old = configs / "run_log_2020-01-01.json"
        old.write_text("[]", encoding="utf-8")
        old_mtime = time.time() - 9 * 86400
        os.utime(old, (old_mtime, old_mtime))
        recent = configs / "run_log_2099-01-01.json"
        recent.write_text("[]", encoding="utf-8")
        keep = configs / "run_log.json"
        keep.write_text("{}", encoding="utf-8")
        os.utime(keep, (old_mtime, old_mtime))
        freed = disk_cleanup.trim_old_run_logs(configs)
        self.assertGreater(freed, 0)
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(keep.exists())

        recorded = self.tmp / "screenshots" / "recorded_frames"
        sessions = []
        for index in range(7):
            session = recorded / f"session-{index}"
            session.mkdir(parents=True)
            (session / "f.jpg").write_bytes(b"z" * 50)
            stamp = time.time() - (100 - index)
            os.utime(session, (stamp, stamp))
            sessions.append(session)
        freed = disk_cleanup.trim_recorded_frames(recorded)
        self.assertGreater(freed, 0)
        remaining = sorted(p.name for p in recorded.iterdir())
        self.assertEqual(remaining, [f"session-{i}" for i in range(2, 7)])

        small = self.tmp / "screenshots" / "small_frames"
        for index in range(4):
            session = small / f"s{index}"
            session.mkdir(parents=True)
            (session / "f.jpg").write_bytes(b"y" * 50)
            stamp = time.time() - (100 - index)
            os.utime(session, (stamp, stamp))
        disk_cleanup.trim_recorded_frames(small, keep_sessions=5, max_bytes=120)
        self.assertEqual(sorted(p.name for p in small.iterdir()), ["s2", "s3"])

    def test_clean_up_end_to_end_and_never_raises(self) -> None:
        logs = self.tmp / "logs"
        logs.mkdir(parents=True)
        (logs / "crash-empty.log").write_bytes(b"")
        (logs / "yes-nk_error.log").write_bytes(b"E" * (disk_cleanup.ERROR_LOG_MAX_BYTES + 100))
        probes = self.tmp / "screenshots" / "probes"
        probes.mkdir(parents=True)
        (probes / "p.png").write_bytes(b"p" * 100)
        freed = disk_cleanup.clean_up(root=self.tmp)
        self.assertGreater(freed, 0)
        self.assertFalse((logs / "crash-empty.log").exists())
        self.assertLess(
            (logs / "yes-nk_error.log").stat().st_size,
            disk_cleanup.ERROR_LOG_MAX_BYTES,
        )
        self.assertEqual(disk_cleanup.clean_up(root=self.tmp / "missing"), 0)


class FpsToolsTests(_TempCase):
    def test_known_names_and_joined(self) -> None:
        for name in (
            "rtss.exe",
            "fpsmonitor.exe",
            "fraps.exe",
            "losslessscaling.exe",
            "bdcam.exe",
            "dxtory.exe",
            "msiafterburner.exe",
        ):
            self.assertIn(name, fps_tools.KNOWN)
        self.assertEqual(
            fps_tools.names_of(["RTSS.exe", "rtss.exe", "unknown.exe", "bdcam.exe", "MSIAfterburner.exe"]),
            ["RivaTuner (RTSS)", "Bandicam", "MSI Afterburner"],
        )
        self.assertEqual(fps_tools.names_of([]), [])
        self.assertEqual(fps_tools.joined(["A", "B"]), "A, B")
        self.assertIn("{names}", fps_tools.FAILED_WITH)
        self.assertIsInstance(fps_tools.running(), list)


class LetterboxTests(unittest.TestCase):
    def test_fit_16x9(self) -> None:
        self.assertEqual(letterbox.fit_16x9(1920, 1080), (0, 0, 1920, 1080))
        self.assertEqual(letterbox.fit_16x9(1920, 1200), (0, 60, 1920, 1080))
        self.assertEqual(letterbox.fit_16x9(2560, 1080), (320, 0, 1920, 1080))

    def test_content_rect_crop_and_to_frame(self) -> None:
        tall = np.full((1200, 1920, 3), 128, dtype=np.uint8)
        tall[:60] = 0
        tall[1140:] = 0
        rect = letterbox.content_rect(tall)
        self.assertEqual(rect, (0, 60, 1920, 1080))
        cropped = letterbox.crop(tall, rect)
        self.assertEqual(cropped.shape, (1080, 1920, 3))
        self.assertTrue(np.all(cropped == 128))
        self.assertIs(letterbox.crop(tall, None), tall)

        wide = np.full((1080, 2560, 3), 128, dtype=np.uint8)
        wide[:, :320] = 0
        wide[:, 2240:] = 0
        self.assertEqual(letterbox.content_rect(wide), (320, 0, 1920, 1080))

        exact = np.full((1080, 1920, 3), 0, dtype=np.uint8)
        self.assertIsNone(letterbox.content_rect(exact))
        white_bars = tall.copy()
        white_bars[:60] = 255
        self.assertIsNone(letterbox.content_rect(white_bars))
        self.assertIsNone(letterbox.content_rect(None))
        self.assertIsNone(letterbox.content_rect(np.zeros((1082, 1920, 3), dtype=np.uint8)))

        gray_tall = tall[:, :, 0].copy()
        self.assertEqual(letterbox.content_rect(gray_tall), (0, 60, 1920, 1080))

        self.assertEqual(letterbox.to_frame(100, 200, None, (1920, 1200)), (100, 200))
        self.assertEqual(
            letterbox.to_frame(960, 540, rect, (1920, 1200)), (960.0, 540.0)
        )
        self.assertEqual(
            letterbox.to_frame(960, 540, (320, 0, 1920, 1080), (2560, 1080)),
            (960.0, 540.0),
        )


class MaintenanceNoticeTests(unittest.TestCase):
    def test_parse_window_formats(self) -> None:
        now = datetime(2026, 10, 22, 9, 0, tzinfo=game_day.GAME_TZ)
        window = maintenance_notice.parse_window(
            "更新时间：2026年10月22日(四) 上午7:50 ~11:00", now
        )
        assert window is not None
        start, end = window
        self.assertEqual((start.hour, start.minute), (7, 50))
        self.assertEqual((end.hour, end.minute), (11, 0))
        self.assertEqual(start.tzinfo, game_day.GAME_TZ)
        self.assertEqual(start.date().isoformat(), "2026-10-22")

        window = maintenance_notice.parse_window(
            "2026年10月22日 下午2:00 ~ 5:00", now
        )
        assert window is not None
        self.assertEqual(window[0].hour, 14)
        self.assertEqual(window[1].hour, 17)

        window = maintenance_notice.parse_window("10月22日 23:00 ~ 01:00", now)
        assert window is not None
        self.assertEqual(window[0].hour, 23)
        self.assertEqual(window[1].hour, 1)
        self.assertEqual((window[1] - window[0]).total_seconds(), 2 * 3600)

        window = maintenance_notice.parse_window("10月22日 上午 10:00 ~ 1:00", now)
        assert window is not None
        self.assertEqual(window[1].hour, 13)

        bad = maintenance_notice.parse_window("13月40日 25:00 ~ 26:00", now)
        self.assertIsNone(bad)

        year_now = datetime(2026, 12, 20, 9, 0, tzinfo=game_day.GAME_TZ)
        window = maintenance_notice.parse_window("1月5日 上午7:00 ~ 9:00", year_now)
        assert window is not None
        self.assertEqual(window[0].year, 2027)

    def test_read_notice_and_messages(self) -> None:
        now = datetime(2026, 10, 22, 9, 0, tzinfo=game_day.GAME_TZ)
        text = "点击屏幕开始 系统维护 更新时间：2026年10月22日(四) 上午7:50 ~11:00"
        notice = maintenance_notice.read(text, now)
        assert notice is not None
        self.assertTrue(notice.now_in(now))
        self.assertFalse(notice.now_in(now.replace(hour=12)))
        self.assertEqual(notice.until_text(), "10/22 11:00")
        self.assertIn("游戏正在维护", maintenance_notice.message(notice, closed=True))
        self.assertIn("已关闭游戏", maintenance_notice.message(notice, closed=True))
        self.assertIn("游戏没能自动关掉", maintenance_notice.message(notice, closed=False))
        self.assertIn("维护完再登录", maintenance_notice.waiting_message(notice))

        no_time = maintenance_notice.read("游戏启动中 系统维护中 请稍后", now)
        assert no_time is not None
        self.assertIsNone(no_time.start)
        self.assertTrue(no_time.now_in(now))
        self.assertEqual(no_time.until_text(), "")
        self.assertEqual(maintenance_notice.message(no_time), "游戏正在维护，已关闭游戏，这次没有跑。")

        version_only = maintenance_notice.read(
            "v1.2.3 系统维护 10月22日 上午7:00~9:00", now
        )
        self.assertIsNotNone(version_only)

        self.assertIsNone(
            maintenance_notice.read("公告 维护 10月22日 上午7:00~9:00", now)
        )
        self.assertIsNone(maintenance_notice.read("点击屏幕开始 登录", now))
        self.assertIsNone(maintenance_notice.read("", now))

    def test_version_pattern(self) -> None:
        self.assertIsNotNone(maintenance_notice.VERSION_PATTERN.search("v1.2.3"))
        self.assertIsNotNone(maintenance_notice.VERSION_PATTERN.search("1.2.3"))
        self.assertIsNone(maintenance_notice.VERSION_PATTERN.search("2026.10.22"))


# ---------------------------------------------------------------------------
# player_call / run_notify / report_upload / report_github
# ---------------------------------------------------------------------------


class PlayerCallTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.settings = self.tmp / "player_call.json"
        self.patch_attr(player_call, "SETTINGS_FILE", self.settings)
        self.patch_attr(player_call, "SOUND", self.tmp / "missing.wav")

    def test_settings_defaults_and_clamps(self) -> None:
        self.assertEqual(player_call.volume(), 80)
        self.assertEqual(player_call.stall_seconds(), 60)
        self.assertTrue(player_call.sound_on())
        self.assertTrue(player_call.card_on())
        self.assertTrue(player_call.is_call(player_call.CALL_TITLE))
        self.assertFalse(player_call.is_call("其他"))
        player_call.set_volume(150)
        self.assertEqual(player_call.volume(), 100)
        player_call.set_volume(-5)
        self.assertEqual(player_call.volume(), 0)
        player_call.set_stall_seconds(5)
        self.assertEqual(player_call.stall_seconds(), 30)
        player_call.set_stall_seconds(999)
        self.assertEqual(player_call.stall_seconds(), 120)
        player_call.set_card_on(False)
        player_call.set_sound_on(False)
        self.assertFalse(player_call.card_on())
        self.assertFalse(player_call.sound_on())

    def test_call_notifies_and_falls_back(self) -> None:
        class _Task:
            def __init__(self) -> None:
                self.warnings: list[tuple[str, dict]] = []
                self.notifications: list[tuple[str, dict]] = []

            def log_warning(self, message: str, **kwargs) -> None:
                self.warnings.append((message, kwargs))

            def notification(self, message: str, **kwargs) -> None:
                self.notifications.append((message, kwargs))

        task = _Task()
        player_call.call(task, "请手动登录")
        self.assertEqual(task.warnings[0], ("请手动登录", {}))
        self.assertEqual(
            task.notifications, [("请手动登录", {"title": player_call.CALL_TITLE, "tray": True})]
        )

        class _NoNotify(_Task):
            def notification(self, message: str, **kwargs) -> None:
                raise RuntimeError("no tray")

        fallback = _NoNotify()
        player_call.call(fallback, "需要验证码")
        self.assertIn(("需要验证码", {"notify": True}), fallback.warnings)

        class _Missing(_Task):
            notification = None  # type: ignore[assignment]

        missing = _Missing()
        player_call.call(missing, "等待维护结束")
        self.assertIn(("等待维护结束", {"notify": True}), missing.warnings)

    def test_chime_synthesis_and_sound_at(self) -> None:
        raw = player_call.chime_wav(100)
        self.assertTrue(raw.startswith(b"RIFF"))
        self.assertIn(b"WAVE", raw[:16])
        with wave.open(io.BytesIO(raw), "rb") as reader:
            self.assertEqual(reader.getnchannels(), 1)
            self.assertEqual(reader.getsampwidth(), 2)
            self.assertEqual(reader.getframerate(), player_call.SAMPLE_RATE)
            frames = reader.getnframes()
            self.assertEqual(frames, int(player_call.CHIME_DURATION_SECONDS * player_call.SAMPLE_RATE))
            samples = array.array("h")
            samples.frombytes(reader.readframes(frames))
        self.assertGreater(max(abs(s) for s in samples), 1000)
        self.assertLess(abs(samples[0]), 500)

        half = player_call.chime_wav(50)
        with wave.open(io.BytesIO(half), "rb") as reader:
            samples_half = array.array("h")
            samples_half.frombytes(reader.readframes(reader.getnframes()))
        self.assertLess(max(abs(s) for s in samples_half), max(abs(s) for s in samples))
        zeros = player_call.chime_wav(0)
        with wave.open(io.BytesIO(zeros), "rb") as reader:
            samples_zero = array.array("h")
            samples_zero.frombytes(reader.readframes(reader.getnframes()))
        self.assertEqual(max(abs(s) for s in samples_zero), 0)

        folder = self.tmp / "sound_cache"
        path = player_call.sound_at(75, folder=folder)
        assert path is not None
        self.assertTrue(path.is_file())
        self.assertEqual(path, player_call.sound_at(75, folder=folder))
        self.assertTrue(path.name.endswith(".wav"))

        # Existing bundled wav: scaled copy per volume, full volume uses the source.
        source = self.tmp / "player_call.wav"
        source.write_bytes(raw)
        self.patch_attr(player_call, "SOUND", source)
        self.assertEqual(player_call.sound_at(100, folder=folder), source)
        scaled = player_call.sound_at(50, folder=folder)
        assert scaled is not None
        self.assertEqual(scaled.name, "yes-nk-player-call-50.wav")
        with wave.open(str(scaled), "rb") as reader:
            scaled_samples = array.array("h")
            scaled_samples.frombytes(reader.readframes(reader.getnframes()))
        self.assertLess(max(abs(s) for s in scaled_samples), max(abs(s) for s in samples))
        self.assertGreater(max(abs(s) for s in scaled_samples), 0)

    def test_play_sound_paths(self) -> None:
        sound_file = self.tmp / "chime.wav"
        sound_file.write_bytes(player_call.chime_wav(80))
        winsound = types.SimpleNamespace(
            SND_FILENAME=1,
            SND_ASYNC=2,
            SND_NODEFAULT=4,
            MB_ICONEXCLAMATION=48,
            PlaySound=mock.Mock(),
            MessageBeep=mock.Mock(),
        )
        with mock.patch.dict(sys.modules, {"winsound": winsound}):
            with mock.patch.object(player_call, "sound_at", return_value=sound_file):
                with mock.patch.object(sys, "platform", "win32"):
                    self.assertTrue(player_call.play_sound(level=60))
                winsound.PlaySound.assert_called_once()
            winsound.PlaySound.reset_mock()
            with mock.patch.object(player_call, "sound_on", return_value=False):
                self.assertFalse(player_call.play_sound())
            self.assertFalse(winsound.PlaySound.called)
            with mock.patch.object(player_call, "volume", return_value=0):
                self.assertFalse(player_call.play_sound())
            winsound.PlaySound.side_effect = RuntimeError("no device")
            with mock.patch.object(player_call, "sound_at", return_value=sound_file):
                with mock.patch.object(sys, "platform", "win32"):
                    self.assertTrue(player_call.play_sound(level=50))
            winsound.MessageBeep.assert_called_once()
            winsound.MessageBeep.side_effect = RuntimeError("no beep")
            with mock.patch.object(player_call, "sound_at", return_value=sound_file):
                with mock.patch.object(sys, "platform", "win32"):
                    self.assertFalse(player_call.play_sound(level=50))
            with mock.patch.object(sys, "platform", "linux"):
                self.assertFalse(player_call.play_sound(level=50))


class _FakeResponse:
    def __init__(self, body: bytes = b"{}", status: int = 200):
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class _FakeOpener:
    def __init__(self, response=None) -> None:
        self.requests: list[tuple[object, float | None]] = []
        self.response = response if response is not None else _FakeResponse(b'{"code":0}')

    def __call__(self, request, timeout=None):
        self.requests.append((request, timeout))
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class RunNotifyTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.settings = self.tmp / "run_notify.json"
        self.patch_attr(run_notify, "SETTINGS_FILE", self.settings)
        self._reset_problem()

    def _reset_problem(self) -> None:
        run_notify._problem_day = None

    def tearDown(self) -> None:
        run_notify._problem_day = None

    def test_settings_key_endpoints_and_webhook(self) -> None:
        self.assertFalse(run_notify.enabled())
        self.assertEqual(run_notify.sendkey(), "")
        self.assertEqual(run_notify.last_result(), (None, ""))
        self.assertFalse(run_notify.webhook_on())
        self.assertEqual(run_notify.webhook_url(), "")
        self.assertFalse(run_notify.webhook_enabled())

        run_notify.set_enabled(True)
        self.assertTrue(run_notify.enabled())
        run_notify.set_sendkey("  'SCT1234567890'  ")
        self.assertEqual(run_notify.sendkey(), "SCT1234567890")
        self.assertEqual(
            run_notify.endpoint("SCT1234567890"),
            "https://sctapi.ftqq.com/SCT1234567890.send",
        )
        self.assertEqual(
            run_notify.endpoint("sctp12345tabcdef"),
            "https://12345.push.ft07.com/send/sctp12345tabcdef.send",
        )
        self.assertIsNone(run_notify.endpoint("bad-key"))
        self.assertFalse(run_notify.valid("bad-key"))
        self.assertEqual(run_notify.clean("https://sctapi.ftqq.com/SCT99999999.send"), "SCT99999999")
        self.assertEqual(run_notify.clean("sctp42tabcdefgh"), "sctp42tabcdefgh")
        self.assertEqual(run_notify.masked("SCT1234567890"), "SCT12…890")
        self.assertEqual(run_notify.masked("abc"), "abc")

        run_notify.set_webhook_url(" https://example.com/hook ")
        run_notify.set_webhook_on(True)
        self.assertEqual(run_notify.webhook_url(), "https://example.com/hook")
        self.assertTrue(run_notify.webhook_enabled())
        run_notify.set_webhook_url("ftp://bad")
        self.assertFalse(run_notify.webhook_enabled())
        run_notify.set_webhook_url("")
        self.assertFalse(run_notify.webhook_on() and run_notify.webhook_enabled())

    def test_send_success_errors_and_truncated_title(self) -> None:
        opener = _FakeOpener()
        long_title = "YES-NK " + "长" * 60
        self.assertEqual(run_notify.send("SCT1234567890", long_title, "正文", opener), "")
        request, timeout = opener.requests[0]
        self.assertEqual(timeout, run_notify.TIMEOUT)
        self.assertEqual(request.full_url, "https://sctapi.ftqq.com/SCT1234567890.send")
        self.assertEqual(request.get_header("User-agent"), "YES-NK")
        form = urllib.parse.parse_qs(request.data.decode("utf-8"))
        self.assertEqual(form["title"][0], long_title[: run_notify.TITLE_MAX])
        self.assertEqual(form["desp"][0], "正文")
        self.assertEqual(form["noip"][0], "1")

        opener = _FakeOpener()
        self.assertEqual(run_notify.send("bad", "t", "b", opener), run_notify.BAD_SHAPE)
        self.assertEqual(opener.requests, [])

        cases = [
            (b'{"code":0}', ""),
            (b'{"errno":0}', ""),
            (b'{"code":1,"message":"\xe8\xb6\x85\xe8\xbf\x87\xe9\xa2\x9d\xe5\xba\xa6"}', run_notify.OUT_OF_QUOTA),
            (b'{"code":1,"message":"invalid key"}', run_notify.BAD_KEY),
            (b'{"code":1,"message":"busy"}', "Server酱 回复：busy"),
            (b"not-json", run_notify.NO_NETWORK),
            (b"[]", run_notify.NO_NETWORK),
        ]
        for body, expected in cases:
            self.assertEqual(
                run_notify.send("SCT1234567890", "t", "b", _FakeOpener(_FakeResponse(body))),
                expected,
            )

        http_error = urllib.error.HTTPError(
            "https://sctapi.ftqq.com/x.send", 401, "Unauthorized", {}, io.BytesIO(b"")
        )
        self.assertEqual(
            run_notify.send("SCT1234567890", "t", "b", _FakeOpener(http_error)),
            run_notify.BAD_KEY,
        )
        url_error = urllib.error.URLError("offline")
        self.assertEqual(
            run_notify.send("SCT1234567890", "t", "b", _FakeOpener(url_error)),
            run_notify.NO_NETWORK,
        )

        test_opener = _FakeOpener()
        self.assertEqual(run_notify.send_test("SCT1234567890", test_opener), "")
        self.assertEqual(test_opener.requests[0][0].full_url, "https://sctapi.ftqq.com/SCT1234567890.send")
        last_at, last_error = run_notify.last_result()
        self.assertIsNotNone(last_at)
        self.assertEqual(last_error, "")
        self.assertEqual(run_notify.send_test("bad", _FakeOpener()), run_notify.BAD_SHAPE)
        self.assertEqual(run_notify.last_result()[1], run_notify.BAD_SHAPE)

    def test_send_webhook(self) -> None:
        payload = {"title": "t", "content": "c", "source": "YES-NK"}
        self.assertEqual(run_notify.send_webhook("ftp://x", payload), run_notify.BAD_WEBHOOK_URL)
        opener = _FakeOpener(_FakeResponse(b"ok"))
        self.assertEqual(
            run_notify.send_webhook("https://example.com/hook", payload, opener), ""
        )
        request, timeout = opener.requests[0]
        self.assertEqual(timeout, run_notify.TIMEOUT)
        self.assertEqual(request.full_url, "https://example.com/hook")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(
            request.get_header("Content-type"), "application/json; charset=utf-8"
        )
        self.assertTrue(request.get_header("User-agent").startswith("YES-NK/"))
        self.assertEqual(json.loads(request.data.decode("utf-8")), payload)

        bad_status = _FakeOpener(_FakeResponse(b"server down", status=500))
        error = run_notify.send_webhook("https://example.com/hook", payload, bad_status)
        self.assertIn("server", error)
        http_error = urllib.error.HTTPError(
            "https://example.com/hook", 400, "Bad", {}, io.BytesIO(b"nope")
        )
        error = run_notify.send_webhook(
            "https://example.com/hook", payload, _FakeOpener(http_error)
        )
        self.assertIn("nope", error)
        offline = urllib.error.URLError("offline")
        self.assertEqual(
            run_notify.send_webhook("https://example.com/hook", payload, _FakeOpener(offline)),
            run_notify.NO_WEBHOOK_NETWORK,
        )

    def test_summary_and_payload(self) -> None:
        started = _ts(2026, 12, 16, 10, 0, 0)
        report = {
            "label": "全量日常一条龙",
            "started": started,
            "finished": started + 120,
            "ended": "done",
            "rows": [
                {"key": "邮箱一键领取", "name": "邮箱一键领取", "state": "done"},
                {
                    "key": "好友友情点互赠",
                    "name": "好友友情点互赠",
                    "state": "fail",
                    "note": "未找到入口 C:\\Users\\Alice\\x",
                },
                {"key": "前哨基地收菜与一举歼灭", "name": "前哨基地收菜与一举歼灭", "state": "skip"},
            ],
            "notice": "C:\\Users\\Alice\\notice",
        }
        title, body = run_notify.summary(report)
        self.assertTrue(title.startswith("YES-NK "))
        self.assertLessEqual(len(title), run_notify.TITLE_MAX)
        self.assertIn("1 项失败", title)
        self.assertIn("12/16", title)
        self.assertIn("完成 1 项 · 失败 1 项 · 跳过 1 项", body)
        self.assertIn("✗ **好友友情点互赠**", body)
        self.assertIn("未找到入口", body)
        self.assertIn("用时 2 分钟", body)
        self.assertIn("YES-NK 0.1.0", body)
        self.assertNotIn("Alice", body)

        payload = run_notify.report_payload(report, title, body)
        self.assertEqual(
            set(payload),
            {
                "title",
                "content",
                "source",
                "version",
                "day",
                "ended",
                "done",
                "failed",
                "skipped",
                "failed_items",
                "duration_minutes",
            },
        )
        self.assertEqual(payload["source"], "YES-NK")
        self.assertEqual(payload["day"], "2026-12-16")
        self.assertEqual(payload["ended"], "done")
        self.assertEqual(payload["done"], 1)
        self.assertEqual(payload["failed"], 1)
        self.assertEqual(payload["skipped"], 1)
        self.assertEqual(payload["duration_minutes"], 2)
        self.assertEqual(payload["failed_items"][0]["name"], "好友友情点互赠")
        self.assertNotIn("Alice", payload["failed_items"][0]["note"])

        self.assertIn(
            "全部完成",
            run_notify.summary(
                {"started": started, "finished": started + 10, "ended": "done",
                 "rows": [{"name": "x", "state": "done"}]}
            )[0],
        )
        self.assertIn(
            "中途停了",
            run_notify.summary(
                {"started": started, "finished": started + 10, "ended": "aborted",
                 "rows": [{"name": "x", "state": "done"}]}
            )[0],
        )
        self.assertIn(
            "没有开始跑",
            run_notify.summary({"started": started, "ended": "setup", "rows": []})[0],
        )

        fake_account = accounts.Account(id="2", name="秘密账号", avatar="")
        with mock.patch.object(accounts, "has_several", return_value=True), mock.patch.object(
            accounts, "current", return_value=fake_account
        ):
            _, account_body = run_notify.summary(report)
        self.assertIn("账号 2", account_body)
        self.assertNotIn("秘密账号", account_body)

    def test_after_run_server_webhook_and_guards(self) -> None:
        started = _ts(2026, 12, 16, 10, 0, 0)
        report = {
            "started": started,
            "finished": started + 60,
            "ended": "done",
            "rows": [{"name": "邮箱一键领取", "state": "done"}],
        }
        self.assertFalse(run_notify.after_run(report, start=lambda go: go()))
        with mock.patch.object(run_notify, "send") as send_mock:
            self.assertFalse(run_notify.after_run({"ended": "stopped"}, start=lambda go: go()))
            self.assertFalse(send_mock.called)

        run_notify.set_enabled(True)
        run_notify.set_sendkey("SCT1234567890")
        sent: dict = {}

        def fake_send(key, title, body):
            sent.update(key=key, title=title, body=body)
            return ""

        with mock.patch.object(run_notify, "send", side_effect=fake_send):
            self.assertTrue(run_notify.after_run(report, start=lambda go: go()))
        self.assertEqual(sent["key"], "SCT1234567890")
        self.assertTrue(sent["title"].startswith("YES-NK "))
        self.assertEqual(run_notify.last_result()[1], "")

        # Webhook-only delivery.
        run_notify.set_enabled(False)
        run_notify.set_webhook_on(True)
        run_notify.set_webhook_url("https://example.com/hook")
        hook_payloads: list[dict] = []

        def fake_hook(url, payload):
            hook_payloads.append({"url": url, "payload": payload})
            return ""

        with mock.patch.object(run_notify, "send") as send_mock, mock.patch.object(
            run_notify, "send_webhook", side_effect=fake_hook
        ):
            self.assertTrue(run_notify.after_run(report, start=lambda go: go()))
            self.assertFalse(send_mock.called)
        self.assertEqual(hook_payloads[0]["url"], "https://example.com/hook")
        self.assertEqual(hook_payloads[0]["payload"]["done"], 1)

        # Both channels failing joins the errors.
        run_notify.set_enabled(True)
        with mock.patch.object(run_notify, "send", return_value="err1"), mock.patch.object(
            run_notify, "send_webhook", return_value="err2"
        ):
            self.assertTrue(run_notify.after_run(report, start=lambda go: go()))
        self.assertEqual(run_notify.last_result()[1], "err1；err2")

    def test_after_problem_once_per_day_and_maintenance(self) -> None:
        day1 = "2026-12-16"
        next_day = "2026-12-17"
        run_notify.set_enabled(True)
        run_notify.set_sendkey("SCT1234567890")
        calls: list[tuple] = []
        with mock.patch.object(run_notify, "game_day_key", return_value=day1), mock.patch.object(
            run_notify, "send", side_effect=lambda k, t, b: calls.append((k, t, b)) or ""
        ):
            self.assertTrue(run_notify.after_problem("登录卡住了", start=lambda go: go()))
            self.assertFalse(run_notify.after_problem("登录卡住了", start=lambda go: go()))
        self.assertEqual(len(calls), 1)
        self.assertIn("没有开始跑", calls[0][1])
        self.assertEqual(run_notify.last_result()[1], "")

        # Persisted problem_day blocks even after process-level state reset.
        self._reset_problem()
        with mock.patch.object(run_notify, "game_day_key", return_value=day1), mock.patch.object(
            run_notify, "send", return_value=""
        ) as send_mock:
            self.assertFalse(run_notify.after_problem("又一次", start=lambda go: go()))
            self.assertFalse(send_mock.called)

        # Next game day sends again.
        with mock.patch.object(run_notify, "game_day_key", return_value=next_day), mock.patch.object(
            run_notify, "send", return_value=""
        ) as send_mock:
            self._reset_problem()
            self.assertTrue(run_notify.after_problem("新的一天", start=lambda go: go()))
            self.assertTrue(send_mock.called)

        # An unstarted report does not repeat the problem message today.
        self._reset_problem()
        with mock.patch.object(run_notify, "game_day_key", return_value=next_day):
            self.assertFalse(
                run_notify.after_run(
                    {"rows": [], "ended": "setup", "started": time.time(), "finished": time.time() + 1},
                    start=lambda go: go(),
                )
            )

        # Maintenance flag travels through the webhook payload.
        self.settings.unlink()
        run_notify._problem_day = None
        run_notify.set_enabled(False)
        run_notify.set_webhook_on(True)
        run_notify.set_webhook_url("https://example.com/hook")
        captured: list[dict] = []
        with mock.patch.object(
            run_notify, "game_day_key", return_value=next_day
        ), mock.patch.object(
            run_notify,
            "send_webhook",
            side_effect=lambda url, payload: captured.append(payload) or "",
        ):
            self.assertTrue(
                run_notify.after_problem(
                    "游戏正在维护", start=lambda go: go(), maintenance=True
                )
            )
        self.assertEqual(captured[0]["ended"], "maintenance")


class ReportUploadTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.accounts_in_tmp()

    def _record(self, folder: Path | None = None) -> tuple[dict, Path]:
        folder = folder or (self.tmp / "record")
        folder.mkdir(parents=True, exist_ok=True)
        json_path = folder / "rec.json"
        json_path.write_text(json.dumps({"a": 1}), encoding="utf-8")
        (folder / "frame.jpg").write_bytes(b"FRAME-BYTES")
        (folder / "b1.jpg").write_bytes(b"BEFORE-1")
        (folder / "rec-log.txt").write_text(
            "日志内容 C:\\Users\\Bob\\secret.txt\n", encoding="utf-8"
        )
        record = {
            "label": "全量日常一条龙",
            "note": "隐秘账号 出错了 C:\\Users\\Bob\\x",
            "path": str(json_path),
            "frame_path": str(folder / "frame.jpg"),
            "log_path": str(folder / "rec-log.txt"),
            "before_paths": [{"path": str(folder / "b1.jpg")}],
            "finished": _ts(2026, 12, 16, 10, 0, 0),
        }
        return record, folder

    def test_anonymize_and_bundle(self) -> None:
        accounts.add("隐秘账号")
        record, _folder = self._record()
        text = "C:\\Users\\Bob\\x 隐秘账号 错误"
        cleaned = report_upload.anonymize(text)
        self.assertNotIn("Bob", cleaned)
        self.assertNotIn("隐秘账号", cleaned)
        self.assertIn("<用户>", cleaned)
        self.assertIn("账号 2", cleaned)

        packed = report_upload.bundle(record, picture=lambda _record: b"SUMMARYJPG")
        assert packed is not None
        with zipfile.ZipFile(io.BytesIO(packed)) as archive:
            names = archive.namelist()
            self.assertEqual(names[0], "report.json")
            self.assertIn("log.txt", names)
            self.assertIn("frame.jpg", names)
            self.assertIn("before-1.jpg", names)
            self.assertIn("summary.jpg", names)
            report = json.loads(archive.read("report.json").decode("utf-8"))
            self.assertNotIn("path", report)
            self.assertNotIn("frame_path", report)
            self.assertNotIn("log_path", report)
            self.assertNotIn("before_paths", report)
            self.assertNotIn("隐秘账号", archive.read("report.json").decode("utf-8"))
            self.assertNotIn("Bob", archive.read("report.json").decode("utf-8"))
            log_text = archive.read("log.txt").decode("utf-8")
            self.assertIn("日志内容", log_text)
            self.assertNotIn("Bob", log_text)
            self.assertEqual(archive.read("frame.jpg"), b"FRAME-BYTES")
            self.assertEqual(archive.read("before-1.jpg"), b"BEFORE-1")
            self.assertEqual(archive.read("summary.jpg"), b"SUMMARYJPG")

    def test_bundle_drop_optional_and_too_big(self) -> None:
        record, _folder = self._record()
        record.pop("before_paths", None)
        base = report_upload.bundle(record, picture=lambda _record: None)
        assert base is not None
        with zipfile.ZipFile(io.BytesIO(base)) as archive:
            self.assertNotIn("summary.jpg", archive.namelist())
        big = report_upload.bundle(
            record,
            picture=lambda _record: os.urandom(6000),
            max_bytes=len(base) + 100,
        )
        assert big is not None
        with zipfile.ZipFile(io.BytesIO(big)) as archive:
            self.assertNotIn("summary.jpg", archive.namelist())
            self.assertIn("frame.jpg", archive.namelist())
        self.assertIsNone(
            report_upload.bundle(record, picture=lambda _record: None, max_bytes=10)
        )

        with_before, _folder2 = self._record(self.tmp / "record2")
        base_small = report_upload.bundle(with_before, picture=lambda _record: None)
        assert base_small is not None
        middle = report_upload.bundle(
            with_before,
            picture=lambda _record: os.urandom(6000),
            max_bytes=len(base_small) + 100,
        )
        assert middle is not None
        with zipfile.ZipFile(io.BytesIO(middle)) as archive:
            self.assertIn("before-1.jpg", archive.namelist())
            self.assertNotIn("summary.jpg", archive.namelist())

    def test_upload_and_remember(self) -> None:
        record, _folder = self._record()
        self.assertFalse(report_upload.enabled())
        self.assertEqual(report_upload.upload(record), ("", report_upload.NOTHING))

        self.patch_attr(report_upload, "URL", "https://upload.test/upload")
        self.assertTrue(report_upload.enabled())
        opener = _FakeOpener(_FakeResponse(json.dumps({"code": "ABC234"}).encode()))
        code, error = report_upload.upload(record, opener=opener, version="0.1.0")
        self.assertEqual((code, error), ("ABC234", ""))
        self.assertEqual(record["upload_code"], "ABC234")
        saved = json.loads(Path(record["path"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["upload_code"], "ABC234")
        self.assertEqual(saved["a"], 1)

        request, timeout = opener.requests[0]
        self.assertEqual(timeout, report_upload.TIMEOUT)
        self.assertEqual(request.full_url, "https://upload.test/upload")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Content-type"), "text/plain; charset=ascii")
        self.assertEqual(request.get_header("User-agent"), "YES-NK/0.1.0")
        import base64

        packed = base64.b64decode(request.data)
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(packed)))

        bad_opener = _FakeOpener(_FakeResponse(json.dumps({"error": "bad zip"}).encode()))
        code, error = report_upload.upload(record, opener=bad_opener)
        self.assertEqual(code, "")
        self.assertIn("bad zip", error)

        with mock.patch.object(report_upload, "bundle", return_value=None):
            self.assertEqual(
                report_upload.upload(record, opener=opener),
                ("", report_upload.TOO_BIG),
            )

        record2 = {"path": None}
        report_upload.remember(record2, "XYZ789")
        self.assertEqual(record2["upload_code"], "XYZ789")

    def test_jpeg_invalid_returns_none(self) -> None:
        self.assertIsNone(report_upload.jpeg(object()))


class ReportGithubTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.logs = self.tmp / "logs"
        self.logs.mkdir(parents=True)
        self.now = time.time()

    def _write_log(self, name: str, content: str, age: float) -> Path:
        path = self.logs / name
        path.write_text(content, encoding="utf-8")
        stamp = self.now - age
        os.utime(path, (stamp, stamp))
        return path

    def test_zip_name_and_title(self) -> None:
        ts = _ts(2026, 12, 15, 15, 30, 0)
        expected_moment = datetime.fromtimestamp(ts).astimezone()
        self.assertEqual(
            report_github.zip_name({"finished": ts}),
            f"YES-NK-回报-{expected_moment:%m%d-%H%M}.zip",
        )
        self.assertRegex(report_github.zip_name({}), r"^YES-NK-回报-\d{4}-\d{4}\.zip$")

        self.assertEqual(report_github.title(None), "问题回报（只附日志）")
        record = {
            "label": "全量日常一条龙",
            "finished": ts,
            "ended": "failed",
            "problem": {
                "task": "邮箱一键领取",
                "stage": "打开邮箱",
                "note": "未找到入口 C:\\Users\\Bob\\x",
            },
        }
        title = report_github.title(record)
        self.assertIn("停在：邮箱一键领取 · 打开邮箱", title)
        self.assertIn("未找到入口", title)
        self.assertNotIn("Bob", title)
        self.assertLessEqual(len(title), report_github.TITLE_CHARS)

        long_record = {"problem": {"task": "长" * 200}}
        self.assertLessEqual(len(report_github.title(long_record)), report_github.TITLE_CHARS)
        self.assertTrue(report_github.title(long_record).endswith("…"))

        no_problem = {"label": "全量日常一条龙", "finished": ts, "ended": "done"}
        self.assertEqual(report_github.title(no_problem), "全量日常一条龙 · 已完成")

    def test_crash_file_and_recent_logs(self) -> None:
        crash = self._write_log(
            "crash-20261216-100000.log", "Fatal crash C:\\Users\\Bob\\x", 10
        )
        record = {"started": self.now - 100, "finished": self.now - 5}
        name, text = report_github.crash_file(record, self.logs)
        self.assertEqual(name, crash.name)
        self.assertIn("Fatal crash", text)

        explicit = {"problem": {"crash_log": crash.name}, "finished": self.now}
        name, text = report_github.crash_file(explicit, self.logs)
        self.assertEqual(name, crash.name)
        self.assertIn("Fatal crash", text)

        empty_crash = self._write_log("crash-empty.log", "", 1)
        self.assertEqual(report_github.crash_file({}, self.logs), ("", ""))
        self.assertTrue(empty_crash.exists())

        self._write_log("yes-nk.log", "line C:\\Users\\Bob\\a\n", 10)
        self._write_log("ok-script.log", "script line", 20)
        self._write_log("ok-nk.log", "nk line", 30)
        self._write_log("yes-nk-old.log", "too old", 5 * 86400)
        self._write_log("yes-nk-empty.log", "", 1)
        found = report_github.recent_logs(self.logs, now=self.now)
        names = [name for name, _ in found]
        self.assertIn("logs/yes-nk.log", names)
        self.assertIn("logs/ok-script.log", names)
        self.assertIn("logs/ok-nk.log", names)
        self.assertIn(f"logs/{crash.name}", names)
        self.assertNotIn("logs/yes-nk-old.log", names)
        self.assertNotIn("logs/yes-nk-empty.log", names)
        tool_entries = [item for item in found if "crash" not in item[0]]
        self.assertEqual(len(tool_entries), 3)
        for _, text in found:
            self.assertNotIn("Bob", text)

    def test_pack_save_and_issue_url(self) -> None:
        crash = self._write_log(
            "crash-20261216-100000.log", "Crash at C:\\Users\\Bob\\x", 10
        )
        self._write_log("yes-nk.log", "normal line", 5)
        records_dir = self.tmp / "records"
        records_dir.mkdir()
        (records_dir / "frame.jpg").write_bytes(b"FRAME")
        record = {
            "label": "全量日常一条龙",
            "started": self.now - 100,
            "finished": self.now - 5,
            "ended": "failed",
            "path": str(records_dir / "rec.json"),
            "problem": {
                "task": "邮箱一键领取",
                "stage": "打开邮箱",
                "note": "C:\\Users\\Bob\\x 未找到入口",
                "frame": "frame.jpg",
                "crash_log": crash.name,
            },
        }
        packed = report_github.pack(record, logs=self.logs, now=self.now)
        assert packed is not None
        with zipfile.ZipFile(io.BytesIO(packed)) as archive:
            names = archive.namelist()
            self.assertIn("report.json", names)
            self.assertIn("log.txt", names)
            self.assertIn("frame.jpg", names)
            self.assertIn("问题摘要.txt", names)
            self.assertIn(f"logs/{crash.name}", names)
            self.assertNotIn("问题摘要.png", names)
            for name in names:
                if name.endswith(".json") or name.endswith(".txt"):
                    self.assertNotIn("Bob", archive.read(name).decode("utf-8", "replace"))
            summary = archive.read("问题摘要.txt").decode("utf-8")
            self.assertIn("停在：邮箱一键领取", summary)

        pictured = report_github.pack(
            record, picture=lambda _record: b"PNGDATA", logs=self.logs, now=self.now
        )
        assert pictured is not None
        with zipfile.ZipFile(io.BytesIO(pictured)) as archive:
            self.assertIn("问题摘要.png", archive.namelist())
            self.assertEqual(archive.read("问题摘要.png"), b"PNGDATA")
            self.assertNotIn("问题摘要.txt", archive.namelist())

        logs_only = report_github.pack(None, logs=self.logs, now=self.now)
        assert logs_only is not None
        with zipfile.ZipFile(io.BytesIO(logs_only)) as archive:
            self.assertIn("说明.txt", archive.namelist())
            self.assertIn("没有选运行记录", archive.read("说明.txt").decode("utf-8"))

        out = self.tmp / "out.zip"
        self.assertTrue(report_github.save(record, out, logs=self.logs))
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(out.read_bytes())))
        self.assertFalse(report_github.save(record, self.tmp, logs=self.logs))

    def test_issue_url_trimming_and_open(self) -> None:
        record = {
            "label": "全量日常一条龙",
            "finished": self.now,
            "ended": "failed",
            "problem": {"task": "邮箱一键领取", "stage": "打开邮箱", "note": "未找到入口"},
        }
        name = "YES-NK-回报-1216-1000.zip"
        url = report_github.issue_url(record, name)
        self.assertTrue(url.startswith(report_github.ISSUE_URL + "?"))
        parsed = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parsed.query)
        self.assertEqual(query["title"][0], report_github.title(record))
        self.assertIn(name, query["body"][0])
        self.assertIn("请把刚保存的", query["body"][0])
        self.assertIn("补充说明", query["body"][0])
        self.assertLessEqual(len(url), report_github.MAX_URL)

        huge = {
            "label": "全量日常一条龙",
            "finished": self.now,
            "ended": "failed",
            "problem": {"task": "邮箱一键领取", "stage": "打开邮箱", "note": "长" * 5000},
        }
        long_url = report_github.issue_url(huge, name)
        self.assertLessEqual(len(long_url), report_github.MAX_URL)

        no_record_url = report_github.issue_url(None, name)
        self.assertLessEqual(len(no_record_url), report_github.MAX_URL)
        body = urllib.parse.parse_qs(urllib.parse.urlsplit(no_record_url).query)["body"][0]
        self.assertIn("没有选运行记录", body)

        popen = mock.Mock()
        self.assertTrue(report_github.show_in_folder(self.tmp / "a b" / "x.zip", popen=popen))
        called = popen.call_args[0][0]
        self.assertTrue(called.startswith('explorer /select,"'))
        self.assertIn("x.zip", called)

        failing = mock.Mock(side_effect=OSError("no explorer"))
        opened: list[str] = []
        self.assertTrue(
            report_github.show_in_folder(
                self.tmp / "x.zip",
                popen=failing,
                open_url=lambda target: opened.append(target) or True,
            )
        )
        self.assertTrue(opened[0].startswith("file:"))

        seen: list[str] = []
        self.assertTrue(
            report_github.open_issue_page(
                report_github.ISSUE_URL, open_url=lambda target: seen.append(target) or True
            )
        )
        self.assertEqual(seen, [report_github.ISSUE_URL])
        self.assertFalse(report_github.open_issue_page("x", open_url=lambda target: False))


# ---------------------------------------------------------------------------
# OCR & colour
# ---------------------------------------------------------------------------


class OcrUtilsTests(unittest.TestCase):
    def test_ocr_utils(self) -> None:
        self.assertEqual(ocr_size.READ_HEIGHT, 0)
        self.assertEqual(ocr_utils.normalize_ocr_text("  点击 屏幕\t开始 "), "点击屏幕开始")
        self.assertEqual(ocr_utils.normalize_ocr_text("A-B_1 !", alnum_only=True), "ab1")
        self.assertTrue(ocr_utils.keyword_read("活动游戏卡", "活动游戏卡"))
        self.assertTrue(ocr_utils.keyword_read("活动游戏卡", "活动游戏"))
        self.assertFalse(ocr_utils.keyword_read("abc", "ab"))
        self.assertTrue(ocr_utils.fuzzy_substring_match("每日任务界面", "每日任务", 0.8))
        self.assertTrue(ocr_utils.fuzzy_substring_match("每日仼务界面", "每日任务", 0.7))
        self.assertFalse(ocr_utils.fuzzy_substring_match("完全无关", "每日任务", 0.9))
        self.assertFalse(ocr_utils.fuzzy_substring_match("", "x", 0.8))
        self.assertEqual(
            ocr_utils.keyword_match_count("点击屏幕开始 游戏启动中", ("点击屏幕", "游戏", "不存在")),
            2,
        )
        self.assertEqual(
            ocr_utils.keyword_match_count("每日仼务", ("每日任务",), fuzzy_ratio=0.7), 1
        )
        self.assertEqual(ocr_utils.keyword_match_count("", ("a",)), 0)

    def test_ocr_numbers(self) -> None:
        self.assertEqual(ocr_numbers.pool_amount(5, 10), 5)
        self.assertEqual(ocr_numbers.pool_amount(0, 10), 0)
        self.assertEqual(ocr_numbers.pool_amount(11, 10), None)
        self.assertEqual(ocr_numbers.pool_amount(5, 0), None)
        self.assertEqual(ocr_numbers.pool_amount(5, 1000), None)
        self.assertEqual(ocr_numbers.pool_amount(50, 40), None)
        self.assertEqual(ocr_numbers.pool_amount(50, 40, amount_max=60), 50)
        self.assertEqual(ocr_numbers.pool_amount(61, 40, amount_max=60), None)
        self.assertEqual(ocr_numbers.within(5, 1, 10), 5)
        self.assertEqual(ocr_numbers.within(1, 1, 10), 1)
        self.assertEqual(ocr_numbers.within(10, 1, 10), 10)
        self.assertEqual(ocr_numbers.within(0, 1, 10), None)
        self.assertIsNone(ocr_numbers.within(None, 1, 10))

    def test_ocr_count_rules(self) -> None:
        self.assertEqual(ocr_count.parse_count("7/70"), (7, 70))
        self.assertEqual(ocr_count.parse_count("7／70"), (7, 70))
        self.assertEqual(ocr_count.parse_count("7 / 70"), (7, 70))
        self.assertEqual(ocr_count.parse_count("7170", limit=70, seen_limit=70), (7, 70))
        self.assertEqual(ocr_count.parse_count("7175", limit=75, seen_limit=75), (7, 75))
        self.assertEqual(ocr_count.parse_count("11775", limit=75, seen_limit=75), (11, 75))
        self.assertEqual(ocr_count.parse_count("0775", limit=75, seen_limit=75), (0, 75))
        self.assertEqual(ocr_count.parse_count("次数 10/10"), (10, 10))
        self.assertIsNone(ocr_count.parse_count("2/2", seen_limit=21))
        self.assertEqual(ocr_count.parse_count("2/2"), (2, 2))
        self.assertIsNone(ocr_count.parse_count("121", limit=21, seen_limit=21))
        self.assertIsNone(ocr_count.parse_count("V21", limit=21, seen_limit=21))
        self.assertIsNone(ocr_count.parse_count("L0/75", limit=75, seen_limit=75))
        self.assertIsNone(ocr_count.parse_count("8/7"))
        self.assertIsNone(ocr_count.parse_count("2/3 4/5"))
        self.assertEqual(ocr_count.parse_count("7170", limit=70), (7, 70))
        self.assertEqual(ocr_count.count_values("7/70"), {(7, 70)})

        read = ocr_count.read_count(
            [lambda: "", lambda: "bad", lambda: "7/70"], limit=70, seen_limit=70
        )
        self.assertTrue(read)
        self.assertEqual(read.value, (7, 70))
        self.assertEqual(read.texts, ("", "bad", "7/70"))
        failed = ocr_count.read_count([lambda: "", lambda: "oops"])
        self.assertFalse(failed)
        self.assertIsNone(failed.value)
        self.assertEqual(failed.why(), "读到「oops」，看不出是多少")
        self.assertEqual(ocr_count.read_count([lambda: ""]).why(), "没读到数字")

        image = np.full((10, 20, 3), 128, dtype=np.uint8)
        framed, border = ocr_count.bordered(image)
        self.assertEqual(border, 12)
        self.assertEqual(framed.shape, (34, 44, 3))
        self.assertTrue(np.all(framed[0, 0] == 128))
        gray = np.full((10, 20), 64, dtype=np.uint8)
        framed_gray, border_gray = ocr_count.bordered(gray)
        self.assertEqual(border_gray, 12)
        self.assertEqual(framed_gray.shape, (34, 44))

    def test_ocr_reread(self) -> None:
        self.assertTrue(ocr_reread.qualifies(np.zeros((100, 200, 3), dtype=np.uint8)))
        self.assertFalse(ocr_reread.qualifies(np.zeros((400, 200, 3), dtype=np.uint8)))
        self.assertFalse(ocr_reread.qualifies(np.zeros((10, 1500, 3), dtype=np.uint8)))
        self.assertFalse(ocr_reread.qualifies(None))

        image = np.full((40, 80, 3), 120, dtype=np.uint8)
        versions = list(ocr_reread.reread_images(image))
        self.assertEqual([v.scale for v in versions], [1.0, 2.0, 3.0])
        self.assertEqual([v.border for v in versions], [20, 40, 60])
        self.assertEqual(versions[0].image.shape, (80, 120, 3))
        self.assertEqual(versions[1].image.shape, (160, 240, 3))
        self.assertEqual(versions[2].image.shape, (240, 360, 3))
        self.assertEqual(len(list(ocr_reread.reread_images(image, scales=(2.0,)))), 1)

        huge = np.zeros((1000, 1000, 3), dtype=np.uint8)
        scales = [v.scale for v in ocr_reread.reread_images(huge)]
        self.assertEqual(scales, [1.0, 2.0])

        def box(name, confidence=None, score=None):
            obj = types.SimpleNamespace(name=name)
            if confidence is not None:
                obj.confidence = confidence
            if score is not None:
                obj.score = score
            return obj

        kept = ocr_reread.trusted(
            [
                box("12", confidence=0.85),
                box("5", confidence=0.85),
                box("5", confidence=0.95),
                box("abc", confidence=0.79),
                box("战斗", score=95),
                box(" 1 2 ", confidence=0.8),
                box("-", confidence=0.99),
                box("", confidence=0.99),
            ]
        )
        self.assertEqual([b.name for b in kept], ["12", "5", "战斗", " 1 2 "])
        self.assertTrue(ocr_reread.keeps_first_read([box("战斗。5")], [box("战斗。")]) is False)
        self.assertTrue(ocr_reread.keeps_first_read([box("战斗。5")], [box("战斗。56")]))
        self.assertTrue(ocr_reread.keeps_first_read([box("4")], [box("4")]))

        reread = ocr_reread.RereadImage(image=image, scale=2.0, border=10)
        target = types.SimpleNamespace(x=30, y=30, width=40, height=20)
        mapped = ocr_reread.map_back([target], reread, 80, 40)
        self.assertEqual((mapped[0].x, mapped[0].y, mapped[0].width, mapped[0].height), (10, 10, 20, 10))
        edge = types.SimpleNamespace(x=0, y=-10, width=300, height=200)
        ocr_reread.map_back([edge], reread, 80, 40)
        self.assertEqual((edge.x, edge.y), (0, 0))
        self.assertEqual((edge.width, edge.height), (80, 40))


class ColourTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        colour_check._anchors.cache_clear()
        colour_check.forget_capture()
        colour_check._last = None

    def tearDown(self) -> None:
        colour_check._anchors.cache_clear()
        colour_check.forget_capture()
        colour_check._last = None

    def test_colour_rules_yellow_and_knob(self) -> None:
        yellow = np.zeros((10, 10, 3), dtype=np.uint8)
        yellow[:] = (23, 128, 169)  # BGR
        self.assertAlmostEqual(colour_rules.switch_yellow_ratio(yellow), 1.0)
        grey = np.full((10, 10, 3), 80, dtype=np.uint8)
        self.assertAlmostEqual(colour_rules.switch_yellow_ratio(grey), 0.0)
        mixed = yellow.copy()
        mixed[:5] = 80
        self.assertAlmostEqual(colour_rules.switch_yellow_ratio(mixed), 0.5)
        self.assertEqual(colour_rules.switch_yellow_ratio(None), 0.0)
        self.assertEqual(colour_rules.switch_yellow_ratio(np.zeros((10,), dtype=np.uint8)), 0.0)

        def switch_crop(knob_x: int) -> np.ndarray:
            crop = np.full((20, 60, 3), 40, dtype=np.uint8)
            crop[4:16, knob_x : knob_x + 12] = 255
            return crop

        self.assertEqual(colour_rules.switch_knob_side(switch_crop(4), 30), "off")
        self.assertEqual(colour_rules.switch_knob_side(switch_crop(44), 30), "on")
        self.assertIsNone(colour_rules.switch_knob_side(switch_crop(24), 30))
        self.assertIsNone(colour_rules.switch_knob_side(np.full((20, 60, 3), 10, dtype=np.uint8), 30))
        self.assertIsNone(colour_rules.switch_knob_side(None, 30))

    def test_fallback_picture_health(self) -> None:
        gradient = np.tile(
            np.linspace(0, 255, 1920, dtype=np.uint8), (1080, 1)
        )[..., None]
        gradient = np.repeat(gradient, 3, axis=2)
        healthy = colour_check.check_capture_colours(gradient)
        self.assertIsNone(healthy.distance)
        self.assertFalse(healthy.distorted)
        self.assertFalse(healthy.degraded)
        self.assertEqual(healthy.issue, "")
        self.assertEqual(colour_check.picture_health(gradient), "")

        flat = np.full((1080, 1920, 3), 128, dtype=np.uint8)
        flat_check = colour_check.check_capture_colours(flat)
        self.assertEqual(flat_check.issue, "flat")
        self.assertTrue(flat_check.degraded)
        self.assertIn("纯色", flat_check.detail)
        self.assertIn("纯色", colour_check.distorted_colour_warning(flat_check))

        dark = np.zeros((1080, 1920, 3), dtype=np.uint8)
        dark_check = colour_check.check_capture_colours(dark)
        self.assertEqual(dark_check.issue, "dark")
        self.assertIn("过暗", dark_check.detail)

        bright = np.full((1080, 1920, 3), 255, dtype=np.uint8)
        bright_check = colour_check.check_capture_colours(bright)
        self.assertEqual(bright_check.issue, "overexposed")
        self.assertIn("过亮", bright_check.detail)

        self.assertEqual(colour_check.picture_health(None), "flat")
        self.assertEqual(colour_check.check_capture_colours(None).detail, "无画面")

    def test_check_settled_distortion_needs_two_reads(self) -> None:
        frame = np.zeros((10, 10, 3), dtype=np.uint8)
        distorted = colour_check.ColourCheck(30.0, "偏色")
        with mock.patch.object(
            colour_check, "check_capture_colours", side_effect=[distorted, distorted, distorted]
        ) as check_mock:
            sleeps: list[float] = []
            result = colour_check.check_settled(
                frame, capture=lambda: frame + 1, sleep=sleeps.append, wait=0.5
            )
        self.assertEqual(result.distance, 30.0)
        self.assertEqual(check_mock.call_count, 3)
        self.assertEqual(sleeps, [0.5, 0.5])

        colour_check.forget_capture()
        normal = colour_check.ColourCheck(1.0, "正常")
        with mock.patch.object(
            colour_check, "check_capture_colours", return_value=normal
        ) as check_mock:
            sleeps = []
            result = colour_check.check_settled(
                frame, capture=lambda: frame, sleep=sleeps.append
            )
        self.assertEqual(result.distance, 1.0)
        self.assertEqual(check_mock.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_remember_and_anchor_match(self) -> None:
        check = colour_check.ColourCheck(2.0, "ok")
        self.assertIsNone(colour_check.last_check())
        colour_check.remember(check)
        self.assertIs(colour_check.last_check(), check)
        self.assertIn("颜色", colour_check.distorted_colour_warning(check))
        self.assertIn("偏差 2", colour_check.distorted_colour_warning(check))

        anchor_dir = self.tmp / "anchors"
        anchor_dir.mkdir()
        patch = np.full((20, 20, 3), (100, 150, 200), dtype=np.uint8)
        mask = np.full((20, 20), 255, dtype=np.uint8)
        from yes_nk.utils import image_io

        self.assertTrue(image_io.write(anchor_dir / "gem.png", patch))
        self.assertTrue(image_io.write(anchor_dir / "gem_mask.png", mask))
        frame = np.full((1080, 1920, 3), 40, dtype=np.uint8)
        frame[100:120, 100:120] = patch
        with mock.patch.object(colour_check, "ANCHOR_DIR", anchor_dir), mock.patch.object(
            colour_check, "ANCHORS", (("gem", "珠宝", (100, 100, 20, 20)),)
        ):
            colour_check._anchors.cache_clear()
            self.assertEqual(len(colour_check._anchors()), 1)
            found = colour_check.check_capture_colours(frame)
        self.assertIsNotNone(found.distance)
        assert found.distance is not None
        self.assertLess(found.distance, 5.0)
        self.assertIn("珠宝", found.detail)
        self.assertFalse(found.distorted)

        empty_dir = self.tmp / "empty_anchors"
        gradient = np.tile(
            np.linspace(0, 255, 1920, dtype=np.uint8), (1080, 1)
        )[..., None]
        gradient = np.repeat(gradient, 3, axis=2)
        with mock.patch.object(colour_check, "ANCHOR_DIR", empty_dir):
            colour_check._anchors.cache_clear()
            fallback = colour_check.check_capture_colours(gradient)
        self.assertIsNone(fallback.distance)
        self.assertIn("未放置", fallback.detail)


# ---------------------------------------------------------------------------
# failure_reason / scheduler / weekly_ticks / task_notifications / run_log
# ---------------------------------------------------------------------------


class _FakeTask:
    def __init__(self, name: str = "邮箱一键领取", info: dict | None = None, why: str = "") -> None:
        self.name = name
        self.info = dict(info or {})
        self._why = why
        self.warnings: list[str] = []
        self.info_sets: list[tuple[str, object]] = []

    def info_set(self, key, value) -> None:
        self.info[str(key)] = value
        self.info_sets.append((str(key), value))

    def log_warning(self, message: str) -> None:
        self.warnings.append(message)


class FailureReasonTests(unittest.TestCase):
    def test_started_only_and_has_reason(self) -> None:
        self.assertTrue(failure_reason.started_only("", ""))
        self.assertTrue(failure_reason.started_only("启动", ""))
        self.assertTrue(failure_reason.started_only("-", ""))
        self.assertTrue(failure_reason.started_only("启动邮箱一键领取", "邮箱一键领取"))
        self.assertTrue(failure_reason.started_only("邮箱一键领取", "邮箱一键领取"))
        self.assertFalse(
            failure_reason.started_only("启动邮箱一键领取，已回主页", "邮箱一键领取")
        )
        self.assertFalse(failure_reason.started_only("打开邮箱失败：等了15秒", "邮箱一键领取"))

        self.assertTrue(
            failure_reason.has_reason("打开邮箱失败：等了15秒", "邮箱一键领取")
        )
        self.assertFalse(failure_reason.has_reason("打开邮箱失败。", "邮箱一键领取"))
        self.assertFalse(failure_reason.has_reason("打开邮箱失败：", ""))
        self.assertTrue(
            failure_reason.has_reason("邮箱一键领取：部分流程未完成：疑似未开齐地图", "邮箱一键领取")
        )

    def test_reason_for_from_why_or_logs(self) -> None:
        task = _FakeTask(why="  未找到入口 。 ")
        self.assertEqual(failure_reason.reason_for(task, 0.0, ""), "未找到入口")

        task = _FakeTask()
        lines = [
            (1.0, logging.INFO, "步骤 1 开始"),
            (2.0, logging.INFO, "恢复大厅中"),
            (2.5, logging.INFO, "OCR 测试第一次没读到"),
            (3.0, logging.INFO, "固定等待共 2.0 秒。"),
            (4.0, logging.WARNING, "未找到邮箱入口，请检查当前页面 " + "长" * 100),
        ]
        with mock.patch.object(failure_reason.problem_report, "recent_lines", return_value=lines):
            reason = failure_reason.reason_for(task, 0.0, "")
        self.assertTrue(reason.startswith("未找到邮箱入口"))
        self.assertLessEqual(len(reason), failure_reason.REASON_LIMIT)

        with mock.patch.object(failure_reason.problem_report, "recent_lines", return_value=[]):
            self.assertEqual(
                failure_reason.reason_for(task, 0.0, ""), failure_reason.NO_REASON
            )

    def test_ensure_variants_and_never_raises(self) -> None:
        task = _FakeTask(info={"状态": "打开邮箱失败"}, why="未找到入口")
        text = failure_reason.ensure(task, time.time(), None)
        self.assertEqual(text, "打开邮箱失败：未找到入口")
        self.assertEqual(task.info["当前阶段"], text)
        self.assertIn("邮箱一键领取：打开邮箱失败：未找到入口。", task.info["状态"])
        self.assertEqual(len(task.warnings), 1)

        already = _FakeTask(info={"状态": "打开邮箱失败：等了15秒"}, why="其他")
        text = failure_reason.ensure(already, time.time(), None)
        self.assertEqual(text, "打开邮箱失败：等了15秒")
        self.assertEqual(already.info["当前阶段"], text)
        self.assertEqual(already.info["状态"], "打开邮箱失败：等了15秒")

        started = _FakeTask(info={"状态": "启动"}, why="未找到入口")
        self.assertEqual(failure_reason.ensure(started, time.time(), None), "失败：未找到入口")
        self.assertEqual(started.info["当前阶段"], "失败：未找到入口")
        self.assertEqual(started.info["状态"], "启动")

        same_before = _FakeTask(info={"状态": "启动"}, why="未找到入口")
        self.assertEqual(
            failure_reason.ensure(same_before, time.time(), "启动"), "失败：未找到入口"
        )

        other = _FakeTask(info={"状态": "普通流程"}, why="未找到入口")
        self.assertEqual(
            failure_reason.ensure(other, time.time(), None), "普通流程，失败：未找到入口"
        )

        broken = types.SimpleNamespace(name="x")
        self.assertEqual(failure_reason.ensure(broken, 0.0, None), "失败：原因没有记录到，请看摘要里的游戏画面")

        class _Exploding(_FakeTask):
            def info_set(self, key, value):
                raise RuntimeError("boom")

        with self.assertLogs("yes_nk.tasks.failure_reason", level="ERROR"):
            self.assertEqual(failure_reason.ensure(_Exploding(name="x"), 0.0, None), "")

    def test_classify_failure(self) -> None:
        cases = {
            "点击死循环：同一位置点了 12 次": "点击死循环",
            "ClickLoopError": "点击死循环",
            "游戏正在维护中": "维护",
            "游戏闪退": "游戏闪退",
            "WeGame 未登录": "账号/WeGame",
            "未能返回游戏大厅": "回大厅失败",
            "未确认完成": "识别失败",
            "没看到目标画面": "识别失败",
            "未找到入口": "识别失败",
            "等待战斗结算超时": "识别失败",
            "网络重新连接失败": "网络/重连",
            "画面长时间无响应": "卡死/无响应",
            "卡在打开邮箱，点了 5 次": "卡死/无响应",
            "读取超时": "网络/重连",
            "未知问题": "其他",
            "": "其他",
        }
        for text, expected in cases.items():
            self.assertEqual(failure_reason.classify_failure(text), expected, text)


class SchedulerTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.accounts_in_tmp()
        scheduler.set_default_store(None)

    def tearDown(self) -> None:
        scheduler.set_default_store(None)

    def test_policies_cover_all_nikke_pipeline_tasks(self) -> None:
        from yes_nk.tasks.DailyTask import ALL_PIPELINE_SPECS

        expected = {key for key, _cat, _default, _cls in ALL_PIPELINE_SPECS}
        self.assertEqual(set(scheduler.TASK_POLICIES), expected)
        self.assertEqual(len(scheduler.TASK_POLICIES), 22)
        for key in (
            "无限之塔（企业塔每日推进）",
            "协同作战自动匹配",
            "单人突击每日快速战斗",
            "联盟突袭 (Beta)",
            "大型活动刷取与签到",
        ):
            self.assertEqual(scheduler.TASK_POLICIES[key].anchor, "weekly")
        self.assertEqual(scheduler.TASK_POLICIES["邮箱一键领取"].anchor, "daily")
        self.assertIsNone(scheduler.policy_for("不存在"))

    def test_anchor_times(self) -> None:
        before = _ts(2026, 12, 14, 3, 59, 0)
        at = _ts(2026, 12, 14, 4, 0, 0)
        self.assertAlmostEqual(scheduler.next_daily_anchor_ts(before), at)
        self.assertAlmostEqual(scheduler.next_daily_anchor_ts(at), _ts(2026, 12, 15, 4, 0, 0))
        self.assertAlmostEqual(scheduler.next_weekly_anchor_ts(before), at)
        self.assertAlmostEqual(
            scheduler.next_weekly_anchor_ts(at), _ts(2026, 12, 21, 4, 0, 0)
        )

    def test_success_failure_backoff_and_persistence(self) -> None:
        path = self.tmp / "task_schedule.json"
        store = scheduler.TaskScheduleStore(path)
        now = _ts(2026, 12, 16, 10, 0, 0)
        self.assertTrue(store.is_due("邮箱一键领取", now=now))
        self.assertIsNone(store.next_run("邮箱一键领取"))
        self.assertIsNone(store.last_run_ok("邮箱一键领取"))
        self.assertEqual(store.backoff_remaining_minutes("邮箱一键领取", now=now), 0.0)
        self.assertIsNone(store.delay_after_run("不存在", True, now=now))

        next_success = store.delay_after_run("邮箱一键领取", True, now=now)
        self.assertAlmostEqual(next_success, scheduler.next_daily_anchor_ts(now))
        self.assertFalse(store.is_due("邮箱一键领取", now=now + 1))
        self.assertTrue(store.is_due("邮箱一键领取", now=next_success))
        self.assertTrue(store.last_run_ok("邮箱一键领取"))
        reloaded = scheduler.TaskScheduleStore(path)
        self.assertAlmostEqual(reloaded.next_run("邮箱一键领取"), next_success)

        weekly_now = _ts(2026, 12, 16, 11, 0, 0)
        weekly_next = store.delay_after_run("协同作战自动匹配", True, now=weekly_now)
        self.assertAlmostEqual(weekly_next, scheduler.next_weekly_anchor_ts(weekly_now))

        task = "拦截战挑战与快速扫荡"
        first = store.delay_after_run(task, False, now=now)
        self.assertAlmostEqual(first, now + 5 * 60)
        self.assertFalse(store.last_run_ok(task))
        second = store.delay_after_run(task, False, now=now + 300)
        self.assertAlmostEqual(second, now + 600)
        self.assertAlmostEqual(store.backoff_remaining_minutes(task, now=now + 300), 5.0)
        third = store.delay_after_run(task, False, now=now + 600)
        self.assertAlmostEqual(third, now + 600 + 30 * 60)
        self.assertAlmostEqual(store.backoff_remaining_minutes(task, now=now + 600), 30.0)
        self.assertFalse(store.is_due(task, now=third - 1))
        self.assertTrue(store.is_due(task, now=third))

        recovered = store.delay_after_run(task, True, now=now + 600 + 1800)
        self.assertAlmostEqual(recovered, scheduler.next_daily_anchor_ts(now + 600 + 1800))
        self.assertEqual(store._records[task]["failures"], 0)

        due_at = store.mark_due_now("邮箱一键领取", now=now + 10)
        self.assertAlmostEqual(due_at, now + 10)
        self.assertAlmostEqual(store.next_run("邮箱一键领取"), now + 10)
        self.assertTrue(store.is_due("邮箱一键领取", now=now + 10))
        self.assertIsNone(store.delay_after_run("不存在", True, now=now))

        custom = scheduler.SchedulePolicy("daily", success_interval_minutes=10)
        interval_next = store.delay_after_run("每日任务与活跃奖励领取", True, now=now, policy=custom)
        self.assertAlmostEqual(interval_next, now + 600)

    def test_policy_clamp_and_corrupt_file(self) -> None:
        path = self.tmp / "task_schedule.json"
        now = _ts(2026, 12, 16, 10, 0, 0)
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "tasks": {
                        "邮箱一键领取": {
                            "next_run": now + 10 * 86400,
                            "ok": True,
                            "updated": now,
                            "failures": 0,
                        },
                        "bad": {"next_run": "nope"},
                    },
                }
            ),
            encoding="utf-8",
        )
        store = scheduler.TaskScheduleStore(path)
        self.assertAlmostEqual(
            store.next_run("邮箱一键领取"), scheduler.next_daily_anchor_ts(now)
        )
        self.assertIsNone(store.next_run("bad"))

        path.write_text("not json", encoding="utf-8")
        self.assertEqual(scheduler.TaskScheduleStore(path)._records, {})
        path.write_text(json.dumps({"version": 99, "tasks": {}}), encoding="utf-8")
        self.assertEqual(scheduler.TaskScheduleStore(path)._records, {})
        path.write_text(json.dumps({"version": 1, "tasks": []}), encoding="utf-8")
        self.assertEqual(scheduler.TaskScheduleStore(path)._records, {})

    def test_default_store_account_scoping(self) -> None:
        self.patch_attr(scheduler, "DEFAULT_PATH", self.tmp / "configs" / "task_schedule.json")
        first = scheduler.default_store()
        self.assertEqual(
            Path(first.path), self.tmp / "configs" / "task_schedule.json"
        )
        self.assertIs(scheduler.default_store(), first)
        accounts.add("B")
        accounts.switch("2")
        second = scheduler.default_store()
        self.assertIsNot(second, first)
        self.assertEqual(
            Path(second.path),
            self.tmp / "configs" / "accounts" / "2" / "task_schedule.json",
        )
        accounts.switch("1")
        third = scheduler.default_store()
        self.assertEqual(Path(third.path), Path(first.path))
        custom = scheduler.TaskScheduleStore(self.tmp / "custom.json")
        scheduler.set_default_store(custom)
        self.assertIs(scheduler.default_store(), custom)


class WeeklyTicksTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.path = self.tmp / "weekly_ticks.json"
        self.week = _ts(2026, 12, 14, 4, 0, 0)  # Monday 04:00 UTC+8

    def test_sync_untick_and_next_week_restore(self) -> None:
        key = "协同作战自动匹配"
        config = {key: True, "邮箱一键领取": True}
        children = [(key, key)]
        self.assertEqual(
            weekly_ticks.sync(config, children, lambda _name: None, now=self.week + 60, path=self.path),
            [],
        )
        self.assertFalse(self.path.exists())

        finished = self.week + 100
        runs = {key: {"ok": True, "finished": finished}}
        changed = weekly_ticks.sync(
            config, children, lambda name: runs.get(name), now=finished + 1, path=self.path
        )
        self.assertEqual(changed, [key])
        self.assertFalse(config[key])
        self.assertTrue(config["邮箱一键领取"])
        state = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(state[key], {"done": finished, "week": self.week})

        # Same completion +-4s: not re-handled.
        again = {key: {"ok": True, "finished": finished + 4}}
        config[key] = False
        self.assertEqual(
            weekly_ticks.sync(
                config, children, lambda name: again.get(name), now=finished + 5, path=self.path
            ),
            [],
        )
        self.assertFalse(config[key])

        # Next week gives the tick back when the record is from the old week.
        next_week = self.week + 7 * 86400
        changed = weekly_ticks.sync(
            config, children, lambda name: runs.get(name), now=next_week + 10, path=self.path
        )
        self.assertEqual(changed, [key])
        self.assertTrue(config[key])
        state = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn(key, state)

        # A new completion this week untick again.
        config[key] = True
        new_finished = next_week + 200
        runs[key] = {"ok": True, "finished": new_finished}
        changed = weekly_ticks.sync(
            config,
            children,
            lambda name: runs.get(name),
            now=new_finished + 1,
            path=self.path,
        )
        self.assertEqual(changed, [key])
        self.assertFalse(config[key])

        # A failed run does not untick.
        config[key] = True
        runs[key] = {"ok": False, "finished": next_week + 300}
        self.assertEqual(
            weekly_ticks.sync(
                config, children, lambda name: runs.get(name), now=next_week + 400, path=self.path
            ),
            [],
        )
        self.assertTrue(config[key])
        # A completion beyond SAME_RUN_SECONDS after the recorded one is new.
        runs[key] = {"ok": True, "finished": new_finished + 10}
        self.assertEqual(
            weekly_ticks.sync(
                config,
                children,
                lambda name: runs.get(name),
                now=new_finished + 20,
                path=self.path,
            ),
            [key],
        )
        self.assertFalse(config[key])

    def test_mark_done_cross_week(self) -> None:
        key = "联盟突袭 (Beta)"
        config = {key: True}
        weekly_ticks.mark_done(
            config, key, finished=self.week + 50, now=self.week + 100,
            path=self.path, started=self.week - 100,
        )
        self.assertTrue(config[key])
        self.assertFalse(self.path.exists())

        weekly_ticks.mark_done(
            config, key, finished=self.week + 50, now=self.week + 100,
            path=self.path, started=self.week + 10,
        )
        self.assertFalse(config[key])
        state = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(state[key]["week"], self.week)

        config[key] = False
        weekly_ticks.mark_done(
            config, key, finished=self.week + 60, now=self.week + 100, path=self.path
        )
        self.assertFalse(config[key])

    def test_corruption_recovery_and_write_failures(self) -> None:
        self.path.write_text("{broken", encoding="utf-8")
        config = {"协同作战自动匹配": False}
        children = [("协同作战自动匹配", "协同作战自动匹配")]
        self.assertEqual(
            weekly_ticks.sync(config, children, lambda _n: None, now=self.week + 10, path=self.path),
            [],
        )
        self.assertTrue(Path(f"{self.path}.corrupt").is_file())
        state = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(state, {weekly_ticks.LOST_KEY: self.week})

        # Next week: lost records give every unticked box back.
        next_week = self.week + 7 * 86400
        changed = weekly_ticks.sync(
            config, children, lambda _n: None, now=next_week + 10, path=self.path
        )
        self.assertEqual(changed, ["协同作战自动匹配"])
        self.assertTrue(config["协同作战自动匹配"])
        state = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotIn(weekly_ticks.LOST_KEY, state)

        # Write failure must not take a tick away.
        config2 = {"协同作战自动匹配": True}
        runs = {"f": {"ok": True, "finished": self.week + 100}}
        other_path = self.tmp / "wt_fail.json"
        with mock.patch.object(weekly_ticks, "_write", return_value=False):
            changed = weekly_ticks.sync(
                config2,
                [("协同作战自动匹配", "f")],
                lambda name: runs.get(name),
                now=self.week + 200,
                path=other_path,
            )
        self.assertEqual(changed, [])
        self.assertTrue(config2["协同作战自动匹配"])

        with mock.patch.object(weekly_ticks, "_write", return_value=False):
            weekly_ticks.mark_done(
                config2, "协同作战自动匹配", finished=self.week + 300,
                now=self.week + 400, path=other_path,
            )
        self.assertTrue(config2["协同作战自动匹配"])

        # Busy read returns [] / no-op.
        with mock.patch.object(weekly_ticks, "read_text_retrying", side_effect=OSError("busy")):
            self.assertEqual(
                weekly_ticks.sync(
                    config2,
                    [("协同作战自动匹配", "f")],
                    lambda name: runs.get(name),
                    now=self.week + 200,
                    path=self.tmp / "busy.json",
                ),
                [],
            )
            weekly_ticks.mark_done(
                config2, "协同作战自动匹配", finished=self.week + 300,
                now=self.week + 400, path=self.tmp / "busy.json",
            )
        self.assertTrue(config2["协同作战自动匹配"])

    def test_default_path_is_account_scoped(self) -> None:
        self.patch_attr(weekly_ticks, "STATE_FILE", self.tmp / "configs" / "weekly_ticks.json")
        accounts.add("B")
        accounts.switch("2")
        config = {"协同作战自动匹配": True}
        weekly_ticks.mark_done(config, "协同作战自动匹配", finished=self.week + 10, now=self.week + 20)
        self.assertFalse(config["协同作战自动匹配"])
        self.assertTrue(
            (self.tmp / "configs" / "accounts" / "2" / "weekly_ticks.json").is_file()
        )
        self.assertFalse((self.tmp / "configs" / "weekly_ticks.json").exists())


class TaskNotificationsTests(unittest.TestCase):
    def _task(self):
        class _Task:
            def __init__(self) -> None:
                self.logs: list[tuple[str, bool]] = []

            def log_info(self, message: str, notify: bool = True) -> None:
                self.logs.append((message, notify))

        return _Task()

    def test_suppression_depth_and_restore(self) -> None:
        task = self._task()
        task_notifications.log_task_completion(task, "独立完成")
        self.assertEqual(task.logs[-1], ("独立完成", True))
        with task_notifications.suppress_task_completion_notifications(task):
            task_notifications.log_task_completion(task, "子任务1")
            with task_notifications.suppress_task_completion_notifications(task):
                task_notifications.log_task_completion(task, "子任务2")
            task_notifications.log_task_completion(task, "子任务1b")
        task_notifications.log_task_completion(task, "外层")
        self.assertEqual(
            task.logs,
            [
                ("独立完成", True),
                ("子任务1", False),
                ("子任务2", False),
                ("子任务1b", False),
                ("外层", True),
            ],
        )
        self.assertFalse(hasattr(task, "_completion_notification_suppression_depth"))

        task2 = self._task()
        setattr(task2, "_completion_notification_suppression_depth", 1)
        with task_notifications.suppress_task_completion_notifications(task2):
            task_notifications.log_task_completion(task2, "已抑制")
        self.assertEqual(task2.logs[-1], ("已抑制", False))
        self.assertEqual(getattr(task2, "_completion_notification_suppression_depth"), 1)


class RunLogTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.folder = self.tmp / "cfg"
        self.folder.mkdir()

    def test_add_entries_fields_and_sort_order(self) -> None:
        day = _ts(2026, 12, 16, 10, 0, 0)
        run_log.add(
            "邮箱一键领取",
            run_log.DONE,
            started=day,
            finished=day + 30,
            note="领取 3 封",
            via="全量日常一条龙",
            images={"ok": ["screenshots/a.png"]},
            trade={"sold": 1},
            folder=self.folder,
        )
        run_log.add(
            "好友友情点互赠",
            run_log.DONE,
            started=day + 40,
            finished=day + 50,
            images={"ok": []},
            folder=self.folder,
        )
        later = day + 100
        run_log.add(
            "邮箱一键领取",
            run_log.DONE,
            started=later,
            finished=later + 5,
            folder=self.folder,
        )
        entries = run_log.entries(day=run_log.day_key(day), folder=self.folder)
        self.assertEqual(len(entries), 3)
        self.assertEqual([e["name"] for e in entries], ["邮箱一键领取", "好友友情点互赠", "邮箱一键领取"])
        first = entries[0]
        self.assertEqual(first["state"], "done")
        self.assertEqual(first["duration"], 30.0)
        self.assertEqual(first["note"], "领取 3 封")
        self.assertEqual(first["via"], "全量日常一条龙")
        self.assertEqual(first["images"], {"ok": ["screenshots/a.png"]})
        self.assertEqual(first["trade"], {"sold": 1})
        self.assertNotIn("trade", entries[1])
        self.assertEqual(entries[1]["images"], {})
        self.assertNotIn("fps_tools", first)
        self.assertEqual(entries[2]["via"], run_log.SINGLE)

        self.assertEqual(run_log.day_key(day), "2026-12-16")
        self.assertEqual(run_log.day_key(_ts(2026, 12, 16, 3, 59, 0)), "2026-12-15")
        self.assertEqual(run_log.day_key(_ts(2026, 12, 16, 4, 0, 0)), "2026-12-16")

    def test_fail_fps_tools_and_duration_none(self) -> None:
        day = _ts(2026, 12, 16, 10, 0, 0)
        with mock.patch("yes_nk.utils.fps_tools.running", return_value=["Bandicam"]):
            run_log.add("任务A", run_log.FAIL, started=None, finished=day, folder=self.folder)
        entries = run_log.entries(day=run_log.day_key(day), folder=self.folder)
        self.assertEqual(entries[0]["duration"], None)
        self.assertEqual(entries[0]["fps_tools"], ["Bandicam"])

        with mock.patch("yes_nk.utils.fps_tools.running", return_value=["Bandicam"]):
            run_log.add("任务B", run_log.DONE, started=day, finished=day + 10, folder=self.folder)
        entries = run_log.entries(day=run_log.day_key(day), folder=self.folder)
        self.assertNotIn("fps_tools", entries[1])

    def test_prune_keeps_seven_days(self) -> None:
        base = _ts(2026, 12, 1, 10, 0, 0)
        for offset in range(9):
            moment = base + offset * 86400
            run_log.add(f"t{offset}", run_log.DONE, started=moment, finished=moment + 1, folder=self.folder)
        data = json.loads((self.folder / "run_log.json").read_text(encoding="utf-8"))
        self.assertEqual(len(data["days"]), run_log.KEEP_DAYS)
        keys = sorted(data["days"])
        self.assertEqual(keys[0], run_log.day_key(base + 2 * 86400))
        self.assertEqual(keys[-1], run_log.day_key(base + 8 * 86400))

    def test_backfill_from_run_reports(self) -> None:
        day = _ts(2026, 12, 16, 10, 0, 0)
        report = {
            "label": "全量日常一条龙",
            "finished": day + 200,
            "rows": [
                {"key": "邮箱一键领取", "name": "邮箱一键领取", "state": "done",
                 "started": day + 1, "finished": day + 31, "duration": 30.0, "note": "完成"},
                {"key": "好友友情点互赠", "name": "好友友情点互赠", "state": "fail",
                 "started": day + 32, "finished": day + 50, "note": "失败"},
                {"key": "无开始", "name": "无开始", "state": "done"},
                {"key": "等待", "name": "等待", "state": "wait", "started": day + 1},
            ],
        }
        other_day_report = {"label": "x", "finished": day - 86400, "rows": [
            {"key": "旧", "state": "done", "started": day - 86400}
        ]}
        (self.folder / "run_reports.json").write_text(
            json.dumps({"a": report, "b": other_day_report}), encoding="utf-8"
        )
        entries = run_log.entries(day=run_log.day_key(day), folder=self.folder)
        self.assertEqual([e["name"] for e in entries], ["邮箱一键领取", "好友友情点互赠"])
        self.assertEqual(entries[0]["via"], "全量日常一条龙")
        self.assertEqual(entries[1]["state"], "fail")
        # Backfill was persisted into run_log.json for the day.
        data = json.loads((self.folder / "run_log.json").read_text(encoding="utf-8"))
        self.assertIn(run_log.day_key(day), data["days"])

    def test_group_by_task_and_week_seconds(self) -> None:
        wednesday = _ts(2026, 12, 16, 10, 0, 0)
        monday = _ts(2026, 12, 14, 5, 0, 0)
        tuesday = _ts(2026, 12, 15, 6, 0, 0)
        previous_week = _ts(2026, 12, 13, 5, 0, 0)
        thursday = _ts(2026, 12, 17, 5, 0, 0)
        run_log.add("A", run_log.DONE, started=monday, finished=monday + 60, folder=self.folder)
        run_log.add("B", run_log.DONE, started=monday + 100, finished=monday + 110, folder=self.folder)
        run_log.add("A", run_log.DONE, started=tuesday, finished=tuesday + 120, folder=self.folder)
        run_log.add("Old", run_log.DONE, started=previous_week, finished=previous_week + 500, folder=self.folder)
        run_log.add("Future", run_log.DONE, started=thursday, finished=thursday + 300, folder=self.folder)

        self.assertEqual(run_log.week_seconds(now=wednesday, folder=self.folder), 190.0)
        day_entries = run_log.entries(day=run_log.day_key(monday), folder=self.folder)
        groups = run_log.group_by_task(day_entries)
        self.assertEqual([name for name, _runs in groups], ["A", "B"])
        self.assertEqual(len(groups[0][1]), 1)

        tuesday_entries = run_log.entries(day=run_log.day_key(tuesday), folder=self.folder)
        self.assertEqual(run_log.group_by_task(tuesday_entries)[0][0], "A")

    def test_corrupt_file_and_account_scoping(self) -> None:
        (self.folder / "run_log.json").write_text("not-json", encoding="utf-8")
        self.assertEqual(run_log.entries(folder=self.folder), [])
        day = _ts(2026, 12, 16, 10, 0, 0)
        run_log.add("A", run_log.DONE, started=day, finished=day + 1, folder=self.folder)
        self.assertEqual(len(run_log.entries(day=run_log.day_key(day), folder=self.folder)), 1)

        self.patch_attr(run_log, "ROOT", self.tmp)
        accounts.add("B")
        accounts.switch("2")
        run_log.add("账号2任务", run_log.DONE, started=day, finished=day + 5)
        account_file = self.tmp / "configs" / "accounts" / "2" / "run_log.json"
        self.assertTrue(account_file.is_file())
        self.assertEqual(
            len(run_log.entries(day=run_log.day_key(day))),
            1,
        )
        self.assertEqual(run_log.entries(day=run_log.day_key(day))[0]["name"], "账号2任务")


if __name__ == "__main__":
    unittest.main()
