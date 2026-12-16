"""Wave 3-B1 核心记录、崩溃恢复、环境检查与 NIKKE 子任务修复单元测试。"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

from yes_nk.tasks import DailyMissionTask as DailyMissionMod
from yes_nk.tasks import EventStoryTask as EventStoryMod
from yes_nk.tasks import LiberationTask as LiberationMod
from yes_nk.tasks import PopupGuardTrigger as PopupGuardMod
from yes_nk.tasks import RaidAndCoopTasks as RaidMod
from yes_nk.tasks import ShopTask as ShopMod
from yes_nk.tasks import (
    problem_report,
    recovery,
    run_history,
    run_report,
    setup_check,
)
from yes_nk.tasks.BaseNikkeTask import _StandaloneExecutorStub
from yes_nk.utils import accounts, desktop_clone, frozen_screen, keep_awake


class _FakeHit:
    def __init__(self, name: str, x: int = 10, y: int = 20, w: int = 30, h: int = 20) -> None:
        self.name = name
        self.x = x
        self.y = y
        self.width = w
        self.height = h
        self.confidence = 0.95


class EngineCoreUpgradesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        accounts.set_root(self.tmp)
        run_history.set_default_path(self.tmp / "configs" / "task_run_history.json")
        run_report.set_storage_dir(self.tmp)
        problem_report.set_root(self.tmp / "problem_report")
        setup_check.reset()
        desktop_clone.mark_in_clone(None)

    def tearDown(self) -> None:
        desktop_clone.mark_in_clone(None)
        setup_check.reset()
        problem_report.uninstall_log_ring()
        problem_report.set_root(None)
        run_report.set_storage_dir(None)
        run_history.set_default_path(None)
        accounts.set_root(None)
        self._tmp.cleanup()

    # ------------------------------------------------------------------ 1. frozen_screen

    def test_item_clock_tracks_active_time_and_refires(self) -> None:
        clock = frozen_screen.ItemClock(limit=120.0, label="商店")
        clock.look(now=100.0)
        clock.look(now=120.0)  # +20s active
        self.assertAlmostEqual(clock.active, 20.0)
        # Gap > ITEM_ACTIVE_GAP_SECONDS (30s) does not count towards active time
        clock.look(now=300.0)
        self.assertAlmostEqual(clock.active, 20.0)
        for step in range(4):
            clock.look(now=300.0 + (step + 1) * 24.0)  # +96s -> 116s
        self.assertFalse(clock.fired)
        with self.assertRaises(frozen_screen.ItemTooLong) as ctx:
            clock.look(now=396.0 + 10.0)  # 126s >= 120s
        self.assertIsInstance(ctx.exception, frozen_screen.FrozenScreen)
        self.assertTrue(clock.fired)
        self.assertIn("2 分钟", str(ctx.exception))

        # Within ITEM_REFIRE_SECONDS (60s), does not re-raise
        clock.look(now=420.0)  # active=140.0 (+14)
        clock.look(now=445.0)  # active=165.0 (+25, delta=39 < 60)
        # Past ITEM_REFIRE_SECONDS (60s), re-raises
        with self.assertRaises(frozen_screen.ItemTooLong):
            clock.look(now=470.0)  # active=190.0 (+25, delta=64 >= 60)

        # off=True disables further checks
        clock.off = True
        clock.look(now=520.0)

    def test_frozen_screen_monotonic_uses_mouse_guard_clock_or_fallback(self) -> None:
        import yes_nk.utils as _utils_pkg

        fake_mg = types.SimpleNamespace(clock=lambda: 4242.5)
        with (
            mock.patch.dict("sys.modules", {"yes_nk.utils.mouse_guard": fake_mg}),
            mock.patch.object(_utils_pkg, "mouse_guard", fake_mg, create=True),
        ):
            self.assertEqual(frozen_screen.monotonic(), 4242.5)

        broken_mg = types.SimpleNamespace(clock=mock.Mock(side_effect=RuntimeError("boom")))
        with (
            mock.patch.dict("sys.modules", {"yes_nk.utils.mouse_guard": broken_mg}),
            mock.patch.object(_utils_pkg, "mouse_guard", broken_mg, create=True),
            mock.patch("yes_nk.utils.frozen_screen.time.monotonic", return_value=99.25),
        ):
            self.assertEqual(frozen_screen.monotonic(), 99.25)

    # ------------------------------------------------------------------ 2. keep_awake

    def test_keep_awake_on_clone_desktop_and_display_cap(self) -> None:
        self.assertEqual(
            keep_awake.level_for(True, False, False, on_clone_desktop=False),
            keep_awake.DISPLAY,
        )
        self.assertEqual(
            keep_awake.level_for(True, False, False, on_clone_desktop=True),
            keep_awake.SYSTEM,
        )
        self.assertEqual(
            keep_awake.level_for(False, False, True, on_clone_desktop=False),
            keep_awake.SYSTEM,
        )
        self.assertEqual(
            keep_awake.level_for(True, True, False, on_clone_desktop=True),
            keep_awake.NONE,
        )

        desktop_clone.mark_in_clone(True)
        self.assertTrue(keep_awake.on_clone_desktop())
        desktop_clone.mark_in_clone(False)
        self.assertFalse(keep_awake.on_clone_desktop())

        calls: list[bool] = []

        def _orig_prevent(yes: bool = True) -> None:
            calls.append(yes)

        capped = keep_awake._capped(_orig_prevent)
        with mock.patch.object(keep_awake, "_set_thread_state") as m_set:
            desktop_clone.mark_in_clone(False)
            capped(True)
            self.assertEqual(calls, [True])
            m_set.assert_not_called()

            desktop_clone.mark_in_clone(True)
            capped(True)
            m_set.assert_called_once_with(keep_awake.FLAGS[keep_awake.SYSTEM])

    # ------------------------------------------------------------------ 3. run_history

    def test_run_history_04_reset_recent_days_and_record_task_done(self) -> None:
        self.assertEqual(run_history.DAILY_REFRESH_HOUR, 4)
        # 2026-11-23 is Monday
        mon_0359 = datetime(2026, 11, 23, 3, 59, 0, tzinfo=run_history.GAME_TZ).timestamp()
        mon_0400 = datetime(2026, 11, 23, 4, 0, 0, tzinfo=run_history.GAME_TZ).timestamp()
        self.assertEqual(run_history.game_day_key(mon_0359), "2026-11-22")
        self.assertEqual(run_history.game_day_key(mon_0400), "2026-11-23")
        self.assertLess(run_history.week_start_ts(mon_0359), run_history.week_start_ts(mon_0400))

        self.assertTrue(run_history.contains_joined_name("邮箱、商店、竞技场", "商店"))
        self.assertFalse(run_history.contains_joined_name("道具商店每日采购", "商店"))
        self.assertTrue(run_history.is_successful_run({"状态": "已完成"}))
        self.assertFalse(run_history.is_successful_run({"状态": "失败：超时"}))
        self.assertFalse(run_history.is_successful_run({"Error": "boom"}))

        store = run_history.default_store()
        store.record("邮箱一键领取", ok=True, finished=mon_0400 + 10, duration=2.0)
        self.assertTrue(store.is_completed_today("邮箱一键领取", now=mon_0400 + 60))
        self.assertTrue(store.is_completed_this_week("邮箱一键领取", now=mon_0400 + 60))
        dots = store.recent_days("邮箱一键领取", count=7, now=mon_0400 + 60)
        self.assertEqual(len(dots), 7)
        self.assertIs(dots[-1], True)
        self.assertIsNone(dots[0])

        # Cross-04:00 child attribution in record_task_done
        child_mail = types.SimpleNamespace(config_key="邮箱一键领取", task_class=None)
        child_shop = types.SimpleNamespace(config_key="道具商店每日采购", task_class=None)
        batch_task = types.SimpleNamespace(
            name="全量日常一条龙",
            start_time=mon_0359 - 10,
            info={"状态": "完成", "完成": "邮箱一键领取", "失败": "道具商店每日采购"},
            child_tasks=[child_mail, child_shop],
            _child_started={"邮箱一键领取": mon_0359, "道具商店每日采购": mon_0400 + 5},
            _child_finished={"邮箱一键领取": mon_0400 + 2, "道具商店每日采购": mon_0400 + 15},
        )
        store.record_task_done(batch_task, finished=mon_0400 + 20)
        mail_rec = store.last_run("邮箱一键领取")
        shop_rec = store.last_run("道具商店每日采购")
        assert mail_rec is not None and shop_rec is not None
        # Started at 03:59 before 04:00 reset -> attributed to 2026-11-22
        self.assertEqual(run_history.game_day_key(mail_rec["finished"]), "2026-11-22")
        self.assertFalse(shop_rec["ok"])

        # Stopped batch preserves completed children
        stopped_task = types.SimpleNamespace(
            name="全量日常一条龙",
            start_time=mon_0400 + 100,
            info={"状态": "中止", "完成": "好友友情点互赠"},
            child_tasks=[types.SimpleNamespace(config_key="好友友情点互赠", task_class=None)],
            _child_started={"好友友情点互赠": mon_0400 + 101},
            _child_finished={"好友友情点互赠": mon_0400 + 105},
        )
        store.record_stopped_batch(stopped_task, stopped=mon_0400 + 110)
        self.assertTrue(store.is_completed_today("好友友情点互赠", now=mon_0400 + 120))

        # Accounts scoping when no custom path is forced
        run_history.set_default_path(None)
        acc2 = accounts.add("小号")
        accounts.switch(acc2.id)
        with mock.patch("yes_nk.tasks.run_history.test_run.active", return_value=False):
            scoped_store = run_history.default_store()
        self.assertIn(f"accounts\\{acc2.id}" if "\\" in str(scoped_store.path) else f"accounts/{acc2.id}", str(scoped_store.path))

        # install_run_history_recorder safely handles absent ok/Qt
        with mock.patch.dict("sys.modules", {"ok.core.events": None}):
            if hasattr(run_history.install_run_history_recorder, "_installed"):
                delattr(run_history.install_run_history_recorder, "_installed")
            self.assertFalse(run_history.install_run_history_recorder())

    # ------------------------------------------------------------------ 4. run_report

    def test_run_report_extended_fields_pictures_stopped_row_and_hooks(self) -> None:
        custom_file = self.tmp / "custom_reports.json"
        run_report.set_report_file(custom_file)
        alive_writes: list[dict] = []
        alive_clears: list[bool] = []
        notified: list[dict] = []

        fake_alive = types.SimpleNamespace(
            write=lambda rep, path: alive_writes.append({"rep": rep, "path": path}),
            clear=lambda: alive_clears.append(True),
        )
        fake_notify = types.SimpleNamespace(after_run=lambda rep: notified.append(rep))

        import yes_nk.tasks as _tasks_pkg

        with (
            mock.patch.dict("sys.modules", {"yes_nk.tasks.run_alive": fake_alive}),
            mock.patch.object(_tasks_pkg, "run_alive", fake_alive, create=True),
            mock.patch("yes_nk.utils.run_notify.after_run", side_effect=lambda rep: notified.append(rep)),
        ):
            rep = run_report.begin(
                run_report.DAILY_LABEL,
                "all",
                [("邮箱一键领取", "邮箱一键领取"), ("好友友情点互赠", "好友友情点互赠")],
            )
            self.assertEqual(rep["notice"], "")
            self.assertEqual(rep["images"], {})
            self.assertFalse(rep["scheduled"])
            self.assertIn("images", rep["rows"][0])
            self.assertIsNone(rep["rows"][0]["trade"])

            run_report.mark("scheduled", True)
            run_report.set_notice("开启了调试")
            run_report.row_started("邮箱一键领取")
            run_report.add_note("邮箱一键领取", "进度 1/2")
            run_report.replace_note("邮箱一键领取", "进度", "进度 2/2")
            run_report.add_current_note("额外说明")

            img = np.full((60, 80, 3), 120, dtype=np.uint8)
            pic = run_report.save_picture(img, "mail")
            self.assertIsNotNone(pic)
            self.assertTrue(Path(pic).is_file())

            run_report.row_ended("邮箱一键领取", run_report.DONE)
            run_report.row_started("好友友情点互赠")
            finished = run_report.finish(run_report.ENDED_STOPPED)

        assert finished is not None
        self.assertEqual(finished["ended"], run_report.ENDED_STOPPED)
        self.assertTrue(finished["scheduled"])
        self.assertEqual(finished["notice"], "开启了调试")
        self.assertIn("进度 2/2", finished["rows"][0]["note"])
        self.assertIn("额外说明", finished["rows"][0]["note"])
        self.assertGreaterEqual(len(alive_writes), 3)
        self.assertEqual(alive_clears, [True])
        # ENDED_STOPPED must NOT notify run_notify
        self.assertEqual(notified, [])

        # stopped_row locates the interrupted row
        srow = run_report.stopped_row(finished)
        assert srow is not None
        self.assertEqual(srow["key"], "好友友情点互赠")
        self.assertEqual(srow["note"], "手动停止")

        # load / load_run / saved
        loaded = run_report.load(run_report.DAILY_LABEL)
        assert loaded is not None
        self.assertIsNotNone(run_report.load_run(run_report.DAILY_LABEL, loaded["started"]))
        self.assertIsNone(run_report.load_run(run_report.DAILY_LABEL, loaded["started"] + 10.0))
        self.assertEqual(len(run_report.saved()), 1)

        # today_entries delegates to run_log
        entries = run_report.today_entries()
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["name"], "邮箱一键领取")

        # Single-run loose pictures & non-stopped daily triggers run_notify
        loose_img = np.full((40, 60, 3), 80, dtype=np.uint8)
        t_start = datetime.now().timestamp()
        loose_path = run_report.save_picture(loose_img, "recovery")
        self.assertIsNotNone(loose_path)
        pics = run_report.loose_pictures(t_start - 1, t_start + 5)
        self.assertIn("recovery", pics)

        import yes_nk.tasks as _tasks_pkg

        with (
            mock.patch.dict("sys.modules", {"yes_nk.tasks.run_alive": fake_alive}),
            mock.patch.object(_tasks_pkg, "run_alive", fake_alive, create=True),
            mock.patch("yes_nk.utils.run_notify.after_run", side_effect=lambda rep: notified.append(rep)),
        ):
            run_report.begin(run_report.DAILY_LABEL, "all", [("邮箱一键领取", "邮箱一键领取")])
            run_report.row_started("邮箱一键领取")
            run_report.row_ended("邮箱一键领取", run_report.DONE, "完成")
            done_rep = run_report.finish(run_report.ENDED_DONE)
        self.assertEqual(len(notified), 1)
        self.assertEqual(notified[0]["ended"], run_report.ENDED_DONE)
        assert done_rep is not None

    # ------------------------------------------------------------------ 5. problem_report

    def test_problem_report_outside_record_last_check_skip_and_find(self) -> None:
        self.assertEqual(problem_report.SETUP, "setup")
        self.assertEqual(problem_report.check_place("活动页 OCR"), "活动页")
        self.assertEqual(problem_report.check_place("shop_page_check"), "shop_page")

        now_ts = 1763870000.0
        rec = {
            "label": "全量日常一条龙",
            "started": now_ts - 10,
            "finished": now_ts,
            "ended": problem_report.ERROR,
            "problem": {"task": "邮箱一键领取", "stage": "崩溃", "note": "工具意外关闭"},
        }
        saved_path = problem_report.save_outside_record(rec, "line1\nline2")
        self.assertIsNotNone(saved_path)
        assert saved_path is not None
        self.assertTrue(Path(saved_path).is_file())
        self.assertTrue(Path(saved_path).with_name(f"{Path(saved_path).stem}-log.txt").is_file())

        found = problem_report.find("全量日常一条龙", now_ts + 2.0)
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found["ended"], problem_report.ERROR)
        self.assertIsNone(problem_report.find("其他任务", now_ts))

        # Test note_read whole log + READS_KEPT + last_check + note_skip/forget_skip
        ring = problem_report.install_log_ring()
        task = types.SimpleNamespace(name="单人突击", executor=_StandaloneExecutorStub(), info={})
        with problem_report.run_scope(task) as scope:
            problem_report.note_read(task, "活动页 OCR", "开始", now=now_ts)
            problem_report.note_read(task, "活动页 OCR", "进行中", now=now_ts + 1)
            self.assertEqual(
                problem_report.last_check(task, within=120.0, now=now_ts + 2),
                ("活动页 OCR", "进行中"),
            )
            whole_msgs = [m for _a, _l, m in problem_report._current["whole"]]
            self.assertTrue(any("读到 活动页 OCR：进行中" in m for m in whole_msgs))

            frame = np.full((120, 200, 3), 55, dtype=np.uint8)
            problem_report.note_skip(task, frame, now=now_ts + 3)
            self.assertIn("skip", problem_report._current)
            problem_report.forget_skip()
            self.assertNotIn("skip", problem_report._current)
            problem_report.note_skip(task, frame, now=now_ts + 4)
            scope.result = False
        _ = ring

        # Verify atomic write used in save_outside_record
        with mock.patch("yes_nk.tasks.problem_report.write_text_atomic") as m_atomic:
            problem_report.save_outside_record(
                {"label": "t", "finished": now_ts + 100, "ended": "done"}, "abc"
            )
            self.assertEqual(m_atomic.call_count, 2)

        env = problem_report.environment(None)
        self.assertIn("version", env)

    # ------------------------------------------------------------------ 6. recovery & setup_check

    def test_recovery_and_setup_check(self) -> None:
        frame = np.full((60, 80, 3), 90, dtype=np.uint8)
        watch = frozen_screen.FrozenWatch()
        watch.fired = True
        watch.loading_hold = True
        paused_during_ensure: list[int] = []

        class _MockTask:
            name = "恢复测试"
            config = {"返回大厅最大重试次数": 8}
            _frozen_watch = watch
            _why = ""

            def in_lobby(self) -> bool:
                return False

            def _peek_latest_frame(self):
                return frame

            def ensure_in_lobby(self) -> bool:
                paused_during_ensure.append(watch.paused)
                return True

        task = _MockTask()
        self.assertFalse(recovery.home_now(task))
        self.assertTrue(recovery.recover_to_home(task, attempts=3))
        self.assertEqual(paused_during_ensure, [1])
        self.assertEqual(watch.paused, 0)
        self.assertFalse(watch.fired)
        self.assertEqual(task.config["返回大厅最大重试次数"], 8)
        self.assertEqual(task._recovery_why, "")

        # Failing recovery records _recovery_why
        task.ensure_in_lobby = lambda: False  # type: ignore[method-assign]
        task._why = "回大厅超时"
        self.assertFalse(recovery.recover_to_home(task))
        self.assertEqual(task._recovery_why, "回大厅超时")

        # setup_check.accounts_stop on broken accounts.json
        acc_file = self.tmp / "configs" / "accounts.json"
        acc_file.parent.mkdir(parents=True, exist_ok=True)
        acc_file.write_text("{bad json", encoding="utf-8")
        accounts.reset_cache()

        recorded_info: dict[str, str] = {}
        warnings: list[str] = []
        setup_task = types.SimpleNamespace(
            name="测试任务",
            executor=types.SimpleNamespace(current_task=None),
            info_set=lambda k, v: recorded_info.__setitem__(k, v),
            log_warning=lambda msg, notify=True: warnings.append(msg),
            log_info=lambda msg: None,
            next_frame=lambda: frame,
            sleep=lambda s: None,
            ocr=lambda **_kw: [],
        )
        setup_task.executor.current_task = setup_task
        self.assertTrue(setup_check.started_alone(setup_task))
        notice = setup_check.accounts_stop(setup_task)
        self.assertNotEqual(notice, "")
        self.assertEqual(recorded_info.get(run_history.NOT_STARTED_KEY), notice)

        # setup_check.look detects maintenance notice on login screen
        maint_task = types.SimpleNamespace(
            name="登录检查",
            executor=None,
            info_set=lambda k, v: recorded_info.__setitem__(k, v),
            log_warning=lambda msg, notify=True: warnings.append(msg),
            log_info=lambda msg: None,
            next_frame=lambda: np.full((60, 80, 3), 128, dtype=np.uint8),
            sleep=lambda s: None,
            ocr=lambda **_kw: [_FakeHit("点击屏幕开始 系统维护 2026年10月22日 上午8:00 ~ 12:00")],
        )
        wall = datetime(2026, 10, 22, 9, 0, 0, tzinfo=run_history.GAME_TZ).timestamp()
        with mock.patch("yes_nk.utils.fps_tools.running", return_value=["RivaTuner (RTSS)"]):
            msg = setup_check.look(maint_task, now=100.0, wall_now=wall)
        self.assertIn("维护", msg)
        self.assertEqual(recorded_info.get("FPS工具"), "RivaTuner (RTSS)")

    # ------------------------------------------------------------------ 7. NIKKE subtask fixes

    def test_shop_bodytag_dedup_daily_mission_and_inactive_event_skip_notes(self) -> None:
        # 1) ShopTask bodytag period dedup
        shop = ShopMod.ShopTask()
        shop._period_done_enabled = True
        for k in ("购买普通商店道具", "购买竞技场商店技能书", "兑换竞技场通用道具", "兑换废铁商店道具"):
            shop.config[k] = False
        shop.config["兑换躯体标签商店道具"] = True
        bodytag_calls = 0

        def _fake_bodytag() -> int:
            nonlocal bodytag_calls
            bodytag_calls += 1
            return 1

        shop.ensure_in_lobby = lambda: True  # type: ignore[method-assign]
        shop.enter_page = lambda *a, **kw: True  # type: ignore[method-assign]
        shop.back_to_lobby = lambda: True  # type: ignore[method-assign]
        shop._scan_bodytag_shop = _fake_bodytag  # type: ignore[method-assign]

        self.assertTrue(shop.run())
        self.assertEqual(bodytag_calls, 1)
        # Second run same day skips entering shop entirely
        self.assertTrue(shop.run())
        self.assertEqual(bodytag_calls, 1)

        # 2) DailyMissionTask no redundant double back_to_lobby when rebelroad disabled
        mission = DailyMissionMod.DailyMissionTask()
        mission.config["同时领取每周任务奖励"] = False
        mission.config["顺带领取反叛之路奖励"] = False
        back_calls = 0

        def _count_back() -> bool:
            nonlocal back_calls
            back_calls += 1
            return True

        mission.ensure_in_lobby = lambda: True  # type: ignore[method-assign]
        mission.enter_page = lambda *a, **kw: True  # type: ignore[method-assign]
        mission._claim_all_in_current_tab = lambda *a, **kw: 0  # type: ignore[method-assign]
        mission.dismiss_popups_until_clear = lambda *a, **kw: None  # type: ignore[method-assign]
        mission.back_to_lobby = _count_back  # type: ignore[method-assign]
        self.assertTrue(mission.run())
        self.assertEqual(back_calls, 1)

        # 3) Inactive events / liberation set _done_already_note while still returning True
        for task in (
            LiberationMod.LiberationTask(),
            RaidMod.CoopOperationTask(),
            RaidMod.SoloRaidTask(),
            RaidMod.UnionRaidTask(),
            EventStoryMod.EventStoryTask(),
        ):
            task.ensure_in_lobby = lambda: True  # type: ignore[method-assign]
            task.back_to_lobby = lambda: True  # type: ignore[method-assign]
            if isinstance(task, RaidMod.UnionRaidTask):
                task.enter_page = lambda page, *a, **kw: page == "union"  # type: ignore[method-assign]
            else:
                task.enter_page = lambda *a, **kw: False  # type: ignore[method-assign]
            self.assertTrue(task.run())
            self.assertTrue(
                bool(getattr(task, "_done_already_note", "")),
                f"{type(task).__name__} should set _done_already_note when inactive",
            )

        # 4) PopupGuardTrigger propagates TaskDisabledException via reraise_if_stopping
        from ok.task.exceptions import TaskDisabledException

        trig = PopupGuardMod.PopupGuardTrigger()
        trig.ocr = mock.Mock(side_effect=TaskDisabledException())  # type: ignore[method-assign]
        with self.assertRaises(TaskDisabledException):
            trig.run()


if __name__ == "__main__":
    unittest.main()
