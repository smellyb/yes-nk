"""YES-NK 第三步对齐测试：press_confirm / press_next / wait_limits / FrozenWatch / DailyTask 闭环容错。"""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tempfile
import unittest

import numpy as np

from yes_nk.tasks import DailyTask as DailyTaskMod
from yes_nk.tasks import MailTask as MailTaskMod
from yes_nk.tasks import ShopTask as ShopTaskMod
from yes_nk.tasks import run_history, run_report
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
from yes_nk.utils.frozen_screen import (
    CHANGED_LOAD_SECONDS,
    FROZEN_SCREEN_SECONDS,
    LOADING_MAX_SECONDS,
    LOADING_WORDS_SECONDS,
    PRESSED_STILL_SECONDS,
    FrozenScreen,
    FrozenWatch,
    loading_percent,
    loading_words,
    ring_percent,
)
from yes_nk.utils.press_confirm import PressOutcome, press_and_confirm
from yes_nk.utils.press_next import Next, NextOutcome, press_next
from yes_nk.utils.screen_unchanged import screen_changed, small_screen
from yes_nk.utils.wait_limits import (
    STUCK_SECONDS,
    HeldFor,
    MotionWatch,
    ProgressWait,
    StillTimer,
    capped,
    is_loading_dark,
)


@dataclass
class _BoxHit:
    name: str
    x: float = 0.0
    y: float = 0.0
    width: float = 0.0
    height: float = 0.0


class _Clock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += float(seconds)


def _solid_frame(val: int, height: int = 108, width: int = 192) -> np.ndarray:
    return np.full((height, width, 3), int(val), dtype=np.uint8)


class ClosedLoopTasksTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        run_history.set_default_path(self.tmp_path / "task_run_history.json")
        run_report.set_storage_dir(self.tmp_path)

    def tearDown(self) -> None:
        run_history.set_default_path(None)
        run_report.set_storage_dir(None)
        self._tmp.cleanup()

    def test_press_and_confirm_outcomes(self) -> None:
        clock = _Clock()
        presses = 0
        logs: list[str] = []

        def do_press() -> None:
            nonlocal presses
            presses += 1

        # 1. 首次即确认
        out1 = press_and_confirm(
            "打开商店",
            do_press,
            lambda: True,
            sleep=clock.sleep,
            log=logs.append,
            clock=clock,
        )
        self.assertEqual(out1, PressOutcome(True, 1, "confirmed"))

        # 2. 第 1 次未确认、原画面仍在，补按 1 次后确认
        presses = 0
        out2 = press_and_confirm(
            "打开邮箱",
            do_press,
            lambda: presses >= 2,
            still_before=lambda: True,
            sleep=clock.sleep,
            log=logs.append,
            clock=clock,
        )
        self.assertEqual(out2, PressOutcome(True, 2, "confirmed-after-retry"))

        # 3. 画面已切换（moved-on）时绝不补按
        presses = 0
        out3 = press_and_confirm(
            "切换页面",
            do_press,
            lambda: False,
            still_before=lambda: False,
            sleep=clock.sleep,
            log=logs.append,
            clock=clock,
        )
        self.assertEqual(out3, PressOutcome(False, 1, "moved-on"))

        # 4. retries=0 危险按钮绝不补按
        presses = 0
        out4 = press_and_confirm(
            "抽卡消费",
            do_press,
            lambda: False,
            still_before=lambda: True,
            retries=0,
            sleep=clock.sleep,
            log=logs.append,
            clock=clock,
        )
        self.assertEqual(out4, PressOutcome(False, 1, "not-confirmed"))

    def test_press_next_loading_popup_and_remedies(self) -> None:
        clock = _Clock()
        logs: list[str] = []
        seq: list[str] = []
        state = {"screen": "before", "popup_closed": False}

        def press_main() -> None:
            seq.append("press")

        def press_esc() -> None:
            seq.append("esc")

        def press_fixed() -> None:
            seq.append("fixed")
            state["screen"] = "goal"

        nexts = [
            Next("目标页", seen=lambda _f: state["screen"] == "goal", goal=True),
            Next(
                "活动弹窗",
                seen=lambda _f: state["screen"] == "popup",
                then=lambda _f: state.update({"popup_closed": True, "screen": "before"}),
            ),
            Next("加载中", seen=lambda _f: state["screen"] == "loading", loading=True),
            Next("原界面", seen=lambda _f: state["screen"] == "before", before=True),
        ]

        # 1. 原界面停滞时依次尝试：补按 -> 快捷键 Esc -> 固定位置
        out = press_next(
            "进首页",
            press_main,
            nexts,
            capture=lambda: None,
            sleep=clock.sleep,
            log=logs.append,
            key=("Esc", press_esc),
            fixed=press_fixed,
            timeout=0.5,
            retry_after=0.5,
            poll=0.25,
            clock=clock,
        )
        self.assertEqual(out, NextOutcome(True, "目标页", "固定位置"))
        self.assertEqual(seq, ["press", "press", "esc", "fixed"])

        # 2. 遇弹窗自动处理 + loading 延长等待
        clock2 = _Clock()
        ticks = {"n": 0}

        def capture_loading() -> str:
            ticks["n"] += 1
            if ticks["n"] == 1:
                state["screen"] = "popup"
            elif ticks["n"] in (2, 3, 4):
                state["screen"] = "loading"
            else:
                state["screen"] = "goal"
            return state["screen"]

        out2 = press_next(
            "进活动",
            press_main,
            nexts,
            capture=capture_loading,
            sleep=clock2.sleep,
            log=logs.append,
            timeout=1.0,
            poll=0.5,
            clock=clock2,
        )
        self.assertTrue(out2.reached)
        self.assertTrue(state["popup_closed"])

        # 3. harmless=False 绝不执行补按/补救
        seq.clear()
        state["screen"] = "before"
        out3 = press_next(
            "确认购买",
            press_main,
            nexts,
            capture=lambda: None,
            sleep=clock2.sleep,
            log=logs.append,
            key=("Esc", press_esc),
            fixed=press_fixed,
            harmless=False,
            timeout=0.5,
            poll=0.25,
            clock=clock2,
        )
        self.assertFalse(out3.reached)
        self.assertEqual(seq, ["press"])

    def test_wait_limits_and_screen_unchanged(self) -> None:
        self.assertEqual(capped(5.0, 10.0), 5.0)
        self.assertEqual(capped(25.0, 10.0), 10.0)
        self.assertEqual(capped("invalid", 10.0), 10.0)

        f_a = _solid_frame(60)
        f_b = _solid_frame(90)
        self.assertFalse(screen_changed(small_screen(f_a), small_screen(f_a)))
        self.assertTrue(screen_changed(small_screen(f_a), small_screen(f_b)))
        self.assertTrue(screen_changed(None, small_screen(f_a)))

        still = StillTimer()
        self.assertEqual(still.still_for(f_a, 0.0), 0.0)
        self.assertEqual(still.still_for(f_a, 5.0), 5.0)
        self.assertEqual(still.still_for(f_b, 6.0), 0.0)

        held = HeldFor(grace=3.0)
        self.assertEqual(held.look(True, 1.0), 0.0)
        self.assertEqual(held.look(False, 2.5), 1.5)  # 宽容期内不中断
        self.assertEqual(held.look(True, 3.0), 2.0)
        self.assertEqual(held.look(False, 7.0), 0.0)  # 超宽容期清零

        motion = MotionWatch(looks=2)
        self.assertFalse(motion.moving(f_a))
        self.assertFalse(motion.moving(f_b))
        self.assertTrue(motion.moving(_solid_frame(120)))

        dark_loading = _solid_frame(15)
        all_zero = _solid_frame(0)
        self.assertTrue(is_loading_dark(dark_loading))
        self.assertFalse(is_loading_dark(all_zero))
        self.assertFalse(is_loading_dark(_solid_frame(120)))

        pw = ProgressWait(0.0, stuck=STUCK_SECONDS, cap=LOADING_MAX_SECONDS)
        self.assertFalse(pw.over(f_a, 9.5, loading=False))
        self.assertFalse(pw.over(f_a, 15.0, loading=True))  # loading 重置静止计时
        self.assertFalse(pw.over(f_a, 24.5, loading=False))  # 从此帧起重新累计静止时间
        self.assertFalse(pw.over(f_a, 34.0, loading=False))
        self.assertTrue(pw.over(f_a, 34.6, loading=False))

    def test_frozen_watch_modes_and_loading_detection(self) -> None:
        # 1. 普通静止超 FROZEN_SCREEN_SECONDS (10s) 抛 FrozenScreen（采样间隔 <= FROZEN_GAP_SECONDS=5s）
        fw = FrozenWatch()
        frame = _solid_frame(120)
        for t in (0.0, 4.0, 8.0):
            fw.look(frame, now=t)
        with self.assertRaises(FrozenScreen):
            fw.look(frame, now=FROZEN_SCREEN_SECONDS + 0.1)

        # 2. 黑屏加载宽限到 LOADING_MAX_SECONDS (45s)
        fw_dark = FrozenWatch()
        dark = _solid_frame(15)
        for t in range(0, int(LOADING_MAX_SECONDS), 4):
            fw_dark.look(dark, now=float(t))
        with self.assertRaises(FrozenScreen) as ctx_dark:
            fw_dark.look(dark, now=LOADING_MAX_SECONDS + 0.1)
        self.assertIn("黑色加载画面", str(ctx_dark.exception))

        # 3. hold_for_loading 延长到 LOADING_WORDS_SECONDS (45s)
        fw_words = FrozenWatch()
        for t in (0.0, 4.0, 8.0):
            fw_words.look(frame, now=t)
        with self.assertRaises(FrozenScreen):
            fw_words.look(frame, now=10.5)
        fw_words.hold_for_loading("加载中")
        for t in range(14, int(LOADING_WORDS_SECONDS), 4):
            fw_words.look(frame, now=float(t))
        with self.assertRaises(FrozenScreen) as ctx_words:
            fw_words.look(frame, now=LOADING_WORDS_SECONDS + 0.5)
        self.assertIn("加载中", str(ctx_words.exception))

        # 4. 点击切换画面但后续未加载完，延长到 CHANGED_LOAD_SECONDS (20s)
        fw_changed = FrozenWatch()
        fw_changed.look(_solid_frame(50), now=0.0)
        fw_changed.pressed((100, 100))
        for t in (1.0, 5.0, 9.0, 13.0, 17.0):
            fw_changed.look(_solid_frame(140), now=t)
        with self.assertRaises(FrozenScreen) as ctx_chg:
            fw_changed.look(_solid_frame(140), now=1.0 + CHANGED_LOAD_SECONDS + 0.1)
        self.assertIn("画面换了", str(ctx_chg.exception))

        # 5. 同屏反复点击无效超 PRESSED_STILL_SECONDS (30s)
        fw_press = FrozenWatch()
        fw_press.look(frame, now=0.0)
        for t in (4.0, 8.0, 12.0, 16.0, 20.0, 24.0, 28.0):
            fw_press.pressed((10, 10))
            fw_press.look(frame, now=t)
        with self.assertRaises(FrozenScreen) as ctx_press:
            fw_press.look(frame, now=PRESSED_STILL_SECONDS + 0.1)
        self.assertIn("次", str(ctx_press.exception))

        # 6. loading 百分比与关键词识别
        self.assertEqual(loading_words("Now Loading..."), "nowloading")
        self.assertEqual(ring_percent([_BoxHit("94%")]), "94%")
        self.assertEqual(
            loading_percent([_BoxHit("94%", x=1800, y=950, width=40, height=30)], 1920, 1080),
            "94%",
        )
        self.assertEqual(
            loading_percent([_BoxHit("94%", x=100, y=100, width=40, height=30)], 1920, 1080),
            "",
        )

    def test_daily_task_frozen_retry_and_isolation(self) -> None:
        events: list[str] = []
        attempts = {"mail": 0, "shop": 0, "friend": 0}

        class _RetryMail(MailTaskMod.MailTask):
            frozen_retry = True

            def run(self) -> bool:
                attempts["mail"] += 1
                if attempts["mail"] == 1:
                    raise FrozenScreen("进入邮箱页卡死")
                return True

        class _NoRetryShop(ShopTaskMod.ShopTask):
            frozen_retry = False

            def run(self) -> bool:
                attempts["shop"] += 1
                raise FrozenScreen("商店确认弹窗卡死")

        class _OkFriend(DailyTaskMod.FriendPointTask):
            frozen_retry = True

            def run(self) -> bool:
                attempts["friend"] += 1
                return True

        class _RecoveryDailyHarness(DailyTaskMod.DailyTask):
            def __init__(self) -> None:
                super().__init__()
                for key, _cat, _def, _cls in DailyTaskMod.ALL_PIPELINE_SPECS:
                    self.config[key] = key in (
                        "邮箱一键领取",
                        "好友友情点互赠",
                        "道具商店每日采购",
                    )

            def ensure_in_lobby(self) -> bool:
                events.append("lobby")
                return True

            def _build_subtask(self, task_cls):
                if issubclass(task_cls, MailTaskMod.MailTask):
                    sub = _RetryMail()
                elif issubclass(task_cls, ShopTaskMod.ShopTask):
                    sub = _NoRetryShop()
                elif issubclass(task_cls, DailyTaskMod.FriendPointTask):
                    sub = _OkFriend()
                else:
                    sub = task_cls()
                sub.send_key = lambda key, *a, **kw: events.append(f"key:{key}")  # type: ignore[method-assign]
                return sub

        harness = _RecoveryDailyHarness()
        summary = harness.run()

        self.assertEqual(attempts["mail"], 2)  # 幂等邮箱任务回大厅自动重试 1 次成功
        self.assertEqual(attempts["shop"], 1)  # 商店任务不自动重跑，只失败记因
        self.assertEqual(attempts["friend"], 1)  # 后续好友任务照常继续
        self.assertIn("key:ESC", events)
        self.assertEqual(summary["邮箱一键领取"], "ok")
        self.assertEqual(summary["道具商店每日采购"], "incomplete")
        self.assertEqual(summary["好友友情点互赠"], "ok")

        latest = run_report.latest()
        assert latest is not None
        shop_row = next(r for r in latest["rows"] if r["key"] == "道具商店每日采购")
        self.assertEqual(shop_row["state"], run_report.FAIL)
        self.assertIn("商店确认弹窗卡死", shop_row["note"])
        self.assertFalse(run_history.default_store().done_today("道具商店每日采购"))
        self.assertTrue(run_history.default_store().done_today("邮箱一键领取"))

    def test_wait_battle_result_handles_animation_and_defeat(self) -> None:
        class _FakeBattleTask(BaseNikkeTask):
            def __init__(self) -> None:
                super().__init__()
                self.tick = 0
                self.clicked: list[str] = []
                self.frames = [_solid_frame((i * 23) % 200 + 20) for i in range(40)]

            def sleep(self, seconds: float) -> None:
                _ = seconds

            def next_frame(self):
                fr = self.frames[min(self.tick, len(self.frames) - 1)]
                self.tick += 1
                return fr

            def ocr(self, *args, **kwargs):
                match = kwargs.get("match") or []
                # 前 28 次（模拟 14 秒 > 10s STUCK_SECONDS）仍在动画中未出结算；第 29 次出结算
                if self.tick >= 29 and "点击继续" in match:
                    return [_BoxHit("点击继续")]
                return []

            def click_box(self, box, *args, **kwargs) -> None:
                self.clicked.append(box.name)

        t1 = _FakeBattleTask()
        t1._frozen_watch = FrozenWatch()
        done, defeat = t1.wait_battle_result("模拟战斗", max_battle_seconds=60.0)
        self.assertTrue(done)
        self.assertFalse(defeat)
        self.assertEqual(t1.clicked, ["点击继续"])

        class _DefeatTask(_FakeBattleTask):
            def ocr(self, *args, **kwargs):
                match = kwargs.get("match") or []
                if "战斗失败" in match:
                    return [_BoxHit("战斗失败")]
                if "点击继续" in match:
                    return [_BoxHit("点击继续")]
                return []

        t2 = _DefeatTask()
        t2._frozen_watch = FrozenWatch()
        done2, defeat2 = t2.wait_battle_result("爬塔战斗", check_defeat=True)
        self.assertTrue(done2)
        self.assertTrue(defeat2)

    def test_build_subtask_enabled_missing_feature_guard_and_modal_scrim(self) -> None:
        from unittest.mock import patch
        import yes_nk.tasks.BaseNikkeTask as BaseMod
        from yes_nk.scene.NikkeScene import NikkeROI

        class _StubExecutor:
            scene = None
            feature_set = None
            device_manager = type("DM", (), {"supported_ratio": None})()
            paused = False
            method = type("M", (), {"width": 1920, "height": 1080})()
            interaction = type("I", (), {"on_run": lambda _s: None})()
            config: dict = {}

            def enqueue_onetime_task(self, _task) -> None:
                return None

            def nullable_frame(self):
                return None

        daily = DailyTaskMod.DailyTask(_StubExecutor(), None)
        if not hasattr(daily, "_enabled"):
            daily._enabled = True
        sub = daily._build_subtask(MailTaskMod.MailTask)
        self.assertTrue(getattr(sub, "enabled", True))
        self.assertTrue(getattr(sub, "_enabled", True))

        # 缺失 COCO 标注的 Feature 应安全降级为 None，而不是抛 ValueError 中断流水线
        with patch.object(
            sub,
            "find_one",
            side_effect=ValueError("FeatureSet: popup_dont_show_today not found in featureDict"),
        ):
            self.assertIsNone(sub.find_feature_in_roi("popup_dont_show_today", box=NikkeROI.POPUP_CENTER_DIALOG))

        with patch.object(sub, "find_one", side_effect=ValueError("unexpected bug")):
            with self.assertRaises(ValueError):
                sub.find_feature_in_roi("popup_dont_show_today")

        # 模态遮罩暗化底部导航时 in_lobby 必须返回 False，防止未关闭弹窗即判定回大厅
        class _FakeBand:
            def __init__(self, peak: int) -> None:
                self._peak = peak
                self.size = 10

            def max(self) -> int:
                return self._peak

        class _FakeArray:
            def __init__(self, peak: int) -> None:
                self.shape = (900, 1600, 3)
                self._peak = peak

            def __getitem__(self, _slc):
                return _FakeBand(self._peak)

        clean_frame = _FakeArray(255)
        dimmed_modal_frame = _FakeArray(72)
        with (
            patch.object(sub, "ocr_in_roi", return_value=[_BoxHit("大厅"), _BoxHit("妮姬")]),
            patch.object(sub, "_find_any_popup_close_x", return_value=None),
        ):
            self.assertTrue(sub.in_lobby(clean_frame))
            self.assertFalse(sub.in_lobby(dimmed_modal_frame))

        # 实机真图（带已加载 FeatureSet）处于“妮姬/物品栏/队员招募”子页签时，即使底部导航亮着也不得误判为大厅
        import numpy as np

        real_like_frame = np.full((900, 1600, 3), 240, dtype=np.uint8)
        old_fs = getattr(sub.executor, "feature_set", None)
        sub.executor.feature_set = type("_LoadedFS", (), {"width": 1280})()
        try:
            with (
                patch.object(sub, "_find_any_popup_close_x", return_value=None),
                patch.object(sub, "find_feature_in_roi", return_value=None),
                patch.object(
                    sub,
                    "ocr_in_roi",
                    side_effect=lambda _roi, match=None, name="": (
                        [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" else []
                    ),
                ),
            ):
                self.assertFalse(sub.in_lobby(real_like_frame))

            with (
                patch.object(sub, "_find_any_popup_close_x", return_value=None),
                patch.object(
                    sub,
                    "find_feature_in_roi",
                    side_effect=lambda feat, **_kw: (
                        _BoxHit("lobby_cash_shop_icon") if feat == "lobby_cash_shop_icon" else None
                    ),
                ),
                patch.object(
                    sub,
                    "ocr_in_roi",
                    side_effect=lambda _roi, match=None, name="": (
                        [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" else []
                    ),
                ),
            ):
                self.assertTrue(sub.in_lobby(real_like_frame))
        finally:
            sub.executor.feature_set = old_fs

        # 通知确认保护：无消费关键词允许点“确认”，含消费关键词必须拦截
        clicked_texts: list[str] = []
        sub.click_box = lambda box, *a, **kw: clicked_texts.append(box.name)  # type: ignore[method-assign]
        sub.sleep = lambda _s: None  # type: ignore[method-assign]
        with patch.object(
            sub,
            "ocr_in_roi",
            side_effect=[
                [_BoxHit("对所有好友完成社交点数收发")],
                [_BoxHit("确认")],
                [_BoxHit("消耗 300 珠宝购买"), _BoxHit("确认")],
            ],
        ):
            self.assertTrue(sub._dismiss_center_notice_popup())
            self.assertEqual(clicked_texts, ["确认"])
            self.assertFalse(sub._dismiss_center_notice_popup())

        # 验证实机校验后的左列与右列 ROI 范围覆盖关键位置
        self.assertLess(NikkeROI.LOBBY_LEFT_SHOP_OUTPOST[0], 0.25)
        self.assertGreater(NikkeROI.LOBBY_LEFT_SHOP_OUTPOST[2], 0.35)
        self.assertGreaterEqual(NikkeROI.LOBBY_TOP_RIGHT[2], 1.0)
        self.assertGreater(NikkeROI.LOBBY_PASS_BANNER[0], 0.80)
        self.assertGreaterEqual(NikkeROI.DISPATCH_ACTIONS[1], 0.80)
        self.assertIn("物品栏", BaseMod.NikkeScene.LOBBY_ANCHOR_KEYWORDS)
        self.assertIn("队员招募", BaseMod.NikkeScene.LOBBY_ANCHOR_KEYWORDS)

    @staticmethod
    def _wire_mock_task(task, ocr_fn, find_fn=None, *, frame=None):
        """为任务实例注入无头 mock IO，返回记录了点击/动作的事件列表。"""
        events: list[str] = []
        clock = _Clock()
        task._now = clock
        task.sleep = clock.sleep
        task._timed_sleep = clock.sleep
        task._wait_step = lambda s=0.5: clock.sleep(s)
        task.capture_frame = lambda: frame
        task._peek_latest_frame = lambda: frame
        task.watch_frame = lambda fr=None, **_kw: fr
        task.notify_pressed = lambda *_a, **_kw: None
        task.notify_progress = lambda *_a, **_kw: None
        task.click_box = lambda box, *_a, **_kw: events.append(
            f"click:{getattr(box, 'name', box)}"
        )
        task.click_relative = lambda x, y, *_a, **_kw: events.append(
            f"rel:{x:.3f},{y:.3f}"
        )
        task.send_key = lambda k, *_a, **_kw: events.append(f"key:{k}")
        task.ocr_in_roi = lambda box, match=None, name="": ocr_fn(box, match, name)
        if find_fn is not None:
            task.find_one = find_fn
            task.find_feature_in_roi = (
                lambda feat, box=None, threshold=None: find_fn(feat, box=box, threshold=threshold)
            )
        else:
            task.find_one = lambda feat, *_a, **_kw: None
            task.find_feature_in_roi = lambda feat, box=None, threshold=None: None
        return events

    def test_base_popups_feibi_pass_noclaim_and_results(self) -> None:
        from yes_nk.scene.NikkeScene import NikkeROI

        class _PopupProbe(BaseNikkeTask):
            pass

        # 1. 菲比快闪礼包弹窗：同时出现的礼包 -> 点击关闭 -> 确认
        t1 = _PopupProbe()
        events1 = self._wire_mock_task(
            t1,
            lambda box, match, name: (
                [_BoxHit("同时出现的礼包"), _BoxHit("SALE")]
                if name == "feibi_flash_sale"
                else [_BoxHit("点击关闭")]
                if name == "feibi_close_btn"
                else [_BoxHit("确认")]
                if name == "feibi_confirm_close"
                else []
            ),
        )
        self.assertTrue(t1.handle_common_popups())
        self.assertEqual(events1, ["click:点击关闭", "click:确认"])

        # 2. 购买 PASS 推荐弹窗
        t2 = _PopupProbe()
        events2 = self._wire_mock_task(
            t2,
            lambda box, match, name: (
                [_BoxHit("购买PASS")] if name == "pass_recommend_popup" else []
            ),
        )
        self.assertTrue(t2.handle_common_popups())
        self.assertTrue(any(e.startswith("rel:0.895,") for e in events2))

        # 3. 没有可领取的奖励提示弹窗
        t3 = _PopupProbe()
        events3 = self._wire_mock_task(
            t3,
            lambda box, match, name: (
                [_BoxHit("没有可领取的奖励")]
                if name == "popup_no_claimable"
                else [_BoxHit("确认")]
                if name == "popup_no_claimable_ok"
                else []
            ),
        )
        self.assertTrue(t3.handle_common_popups())
        self.assertIn("click:确认", events3)

        # 4. 单人突击最终排名 & 招募结算误停页
        t4 = _PopupProbe()
        events4 = self._wire_mock_task(
            t4,
            lambda box, match, name: (
                [_BoxHit("单人突击最终排名")]
                if name == "solo_raid_result_check"
                else []
            ),
        )
        self.assertTrue(t4.handle_common_popups())
        self.assertTrue(any(e.startswith("rel:") for e in events4))

        t5 = _PopupProbe()
        events5 = self._wire_mock_task(
            t5,
            lambda box, match, name: (
                [_BoxHit("RECRUITMENT"), _BoxHit("RESULT")]
                if name == "recruit_result_check"
                else [_BoxHit("确认")]
                if name == "recruit_result_dismiss"
                else []
            ),
        )
        self.assertTrue(t5.handle_common_popups())
        self.assertIn("click:确认", events5)
        self.assertIsNotNone(NikkeROI.FEIBI_FLASH_SALE_AREA)

    def test_autologin_outpost_and_dispatch_maa_flows(self) -> None:
        from yes_nk.tasks.AutoLoginTask import AutoLoginTask
        from yes_nk.tasks.DispatchTask import DispatchTask
        from yes_nk.tasks.OutpostDefenseTask import OutpostDefenseTask

        # 1. AutoLoginTask: 维护中 & 未登录快速失败
        maint = AutoLoginTask()
        self._wire_mock_task(
            maint,
            lambda box, match, name: (
                [_BoxHit("正在维护")] if name == "login_maintenance_check" else []
            ),
        )
        self.assertFalse(maint.run())
        self.assertIn("维护", maint._why)

        unauth = AutoLoginTask()
        self._wire_mock_task(
            unauth,
            lambda box, match, name: (
                [_BoxHit("微信登陆")] if name == "login_auth_required_check" else []
            ),
        )
        self.assertFalse(unauth.run())
        self.assertIn("未登录", unauth._why)

        # 2. AutoLoginTask: 热更新 -> 登录公告(一周内不再显示) -> 点击开始 -> 30天补给品 -> 累计登录 -> 大厅
        login_stage = {"step": 0}
        login_task = AutoLoginTask()

        def login_ocr(box, match, name):
            s = login_stage["step"]
            if name == "login_update_prompt" and s == 0:
                return [_BoxHit("后台下载")]
            if name == "login_update_confirm" and s == 0:
                login_stage["step"] = 1
                return [_BoxHit("确认")]
            if name == "login_notice_header" and s == 1:
                return [_BoxHit("亲爱的指挥官")]
            if name == "login_notice_aweek" and s == 1:
                return [_BoxHit("一周内不再显示")]
            if name == "login_notice_aweek_click" and s == 1:
                return [_BoxHit("一周内不再显示")]
            if name == "login_notice_close" and s == 1:
                login_stage["step"] = 2
                return [_BoxHit("关闭")]
            if name == "login_touch_continue" and s == 2:
                login_stage["step"] = 3
                return [_BoxHit("点击开始")]
            if name == "login_mooncard_check" and s == 3:
                return [_BoxHit("30天补给品")]
            if name == "login_mooncard_claim" and s == 3:
                login_stage["step"] = 4
                return [_BoxHit("点击领取")]
            if name == "login_event_reward_check" and s == 4:
                return [_BoxHit("累计登录")]
            if name == "login_event_claim" and s == 4:
                login_stage["step"] = 5
                return [_BoxHit("全部领取")]
            if name == "lobby_nav" and s >= 5:
                return [_BoxHit("大厅"), _BoxHit("妮姬")]
            return []

        events_login = self._wire_mock_task(login_task, login_ocr)
        self.assertTrue(login_task.run())
        self.assertIn("click:点击开始", events_login)
        self.assertIn("click:全部领取", events_login)

        # 3. OutpostDefenseTask: "目前没有获得"快速跳过收菜 + outpost_spendzuan 拦截耗钻一举歼灭
        outpost = OutpostDefenseTask()
        outpost.config["执行每日免费一举歼灭"] = True
        outpost_state = {"in_outpost": False, "wipe_open": False}

        def outpost_ocr(box, match, name):
            if name == "lobby_nav":
                return [] if outpost_state["in_outpost"] else [_BoxHit("大厅"), _BoxHit("妮姬")]
            if name == "outpost_defense_title":
                return [_BoxHit("防御前哨基地")] if outpost_state["in_outpost"] else []
            if name == "outpost_no_time_reward":
                return [_BoxHit("目前没有获得")]
            if name == "outpost_wipe_out_ocr":
                outpost_state["wipe_open"] = True
                return [_BoxHit("一举歼灭")]
            if name == "wipe_out_dialog_check":
                return [_BoxHit("进行歼灭")] if outpost_state["wipe_open"] else []
            if name == "wipe_out_free_check":
                return [_BoxHit("免费")]
            if name == "wipe_out_cancel_non_free":
                outpost_state["in_outpost"] = False
                return [_BoxHit("取消")]
            return []

        def outpost_find(feat, *_a, **_kw):
            if feat == "lobby_outpost_defense_btn":
                outpost_state["in_outpost"] = True
                return _BoxHit(feat)
            if feat == "outpost_spendzuan":
                return _BoxHit(feat)
            if feat == "lobby_ark_icon":
                return None if outpost_state["in_outpost"] else _BoxHit(feat)
            return None

        events_outpost = self._wire_mock_task(outpost, outpost_ocr, outpost_find)
        outpost.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(outpost.run())
        self.assertIn("click:取消", events_outpost)
        self.assertNotIn("click:进行歼灭", events_outpost)

        # 4. OutpostDefenseTask: 显式开启钻石一举歼灭，遇“免费珠宝不足”立刻中止
        outpost_gem = OutpostDefenseTask()
        outpost_gem.config["执行每日免费一举歼灭"] = False
        outpost_gem.config["使用钻石一举歼灭"] = True
        outpost_gem.config["钻石一举歼灭次数"] = 2
        events_gem = self._wire_mock_task(
            outpost_gem,
            lambda box, match, name: (
                [_BoxHit("一举歼灭")]
                if name == "outpost_wipe_out_ocr"
                else [_BoxHit("进行歼灭")]
                if name == "wipe_out_dialog_check"
                else [_BoxHit("免费珠宝不足")]
                if name == "outpost_diamond_insufficient"
                else [_BoxHit("取消")]
                if match and "取消" in match
                else []
            ),
        )
        outpost_gem._run_diamond_wipe_out(2)
        self.assertEqual(events_gem.count("click:取消"), 1)

        # 5. DispatchTask: 拦截菲比快闪礼包 + 处理“没有可进行”空派遣提示
        dispatch = DispatchTask()
        dispatch_state = {"in_page": False, "feibi_seen": False}

        def dispatch_ocr(box, match, name):
            if name == "lobby_nav":
                return [] if dispatch_state["in_page"] else [_BoxHit("大厅"), _BoxHit("妮姬")]
            if name == "dispatch_header_check":
                return [_BoxHit("派遣公告栏")] if dispatch_state["in_page"] else []
            if name == "feibi_flash_sale" and not dispatch_state["feibi_seen"]:
                return [_BoxHit("同时出现的礼包")]
            if name == "feibi_close_btn" and not dispatch_state["feibi_seen"]:
                return [_BoxHit("点击关闭")]
            if name == "feibi_confirm_close" and not dispatch_state["feibi_seen"]:
                dispatch_state["feibi_seen"] = True
                return [_BoxHit("确认")]
            if name == "dispatch_claim_all_btn":
                return [_BoxHit("全部领取")]
            if name == "dispatch_nothing_notice":
                return [_BoxHit("没有可进行")]
            if match and "全部派遣" in match:
                return [_BoxHit("全部派遣")]
            return []

        def dispatch_find(feat, *_a, **_kw):
            if feat == "outpost_bulletin_icon":
                dispatch_state["in_page"] = True
                return _BoxHit(feat)
            return None

        events_dispatch = self._wire_mock_task(dispatch, dispatch_ocr, dispatch_find)
        dispatch.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(dispatch.run())
        self.assertIn("click:点击关闭", events_dispatch)
        self.assertIn("click:全部派遣", events_dispatch)

    def test_cash_shop_shop_4tabs_social_recruit_and_pass_rebelroad(self) -> None:
        from yes_nk.tasks.CashShopFreeTask import CashShopFreeTask
        from yes_nk.tasks.DailyMissionTask import DailyMissionTask
        from yes_nk.tasks.PassRewardTask import PassRewardTask
        from yes_nk.tasks.ShopTask import ShopTask
        from yes_nk.tasks.SocialRecruitTask import SocialRecruitTask

        # 1. CashShopFreeTask: 实帧下 shop_soldout 跳过每周，只领取每日/每月免费，拒绝 ￥6
        cash = CashShopFreeTask()
        cash_state = {"in_shop": False, "tab": "每日"}
        dummy_frame = _solid_frame(200, height=720, width=1280)

        def cash_ocr(box, match, name):
            if name == "lobby_nav":
                return [] if cash_state["in_shop"] else [_BoxHit("大厅"), _BoxHit("妮姬")]
            if name == "payshop_title_check":
                return [_BoxHit("付费商店")] if cash_state["in_shop"] else []
            if name.startswith("cash_shop_"):
                if cash_state["tab"] == "每月":
                    return [_BoxHit("￥6 每日特惠"), _BoxHit("免费礼包")]
                return [_BoxHit("每日免费礼包 免费")]
            if name == "payshop_claim_confirm":
                return [_BoxHit("点击领取奖励")]
            if match:
                for t in ("每日", "每周", "每月"):
                    if t in match:
                        cash_state["tab"] = t
                        return [_BoxHit(t)]
                if "普通礼包" in match:
                    return [_BoxHit("普通礼包")]
            return []

        def cash_find(feat, *_a, **_kw):
            if feat == "lobby_cash_shop_icon":
                cash_state["in_shop"] = True
                return _BoxHit(feat)
            if feat == "payshop_basicpack":
                return _BoxHit(feat)
            if feat == "shop_soldout" and cash_state["tab"] == "每周":
                return _BoxHit(feat)
            return None

        events_cash = self._wire_mock_task(cash, cash_ocr, cash_find, frame=dummy_frame)
        cash.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(cash.run())
        self.assertFalse(any("￥6" in e for e in events_cash))
        self.assertEqual(events_cash.count("click:点击领取奖励"), 2)

        # 2. ShopTask: 4页签（普通 + 竞技场不足停止 + 废铁钻石兑换 + 躯体标签40%SALE）
        shop = ShopTask()
        for k in (
            "购买普通商店道具",
            "使用每日免费刷新",
            "购买竞技场商店技能书",
            "兑换废铁商店道具",
            "兑换躯体标签商店道具",
        ):
            shop.config[k] = True
        shop_state = {"in_shop": False, "tab": "普通", "arena_bought": 0}

        def shop_ocr(box, match, name):
            if name == "lobby_nav":
                return [] if shop_state["in_shop"] else [_BoxHit("大厅"), _BoxHit("妮姬")]
            if name == "shop_mall_check":
                return [_BoxHit("百货商店")] if shop_state["in_shop"] else []
            if name in ("arena_shop_header_check", "scrap_shop_header_check", "bodytag_shop_header_check"):
                return [_BoxHit(name)]
            if name == "shop_first_slot":
                return [_BoxHit("100% SALE 免费")]
            if name == "bodytag_first_slot":
                return [_BoxHit("40%SALE")]
            if name in ("shop_buy_dialog_check", "arena_buy_dialog_check", "scrap_buy_dialog_check", "bodytag_buy_dialog_check"):
                return [_BoxHit("购买")]
            if name == "shop_max":
                return [_BoxHit("MAX")]
            if name == "shop_buy_confirm":
                if shop_state["tab"] == "竞技场":
                    shop_state["arena_bought"] += 1
                return [_BoxHit("购买")]
            if name == "shop_insufficient_check":
                return [_BoxHit("不足")] if shop_state["tab"] == "竞技场" and shop_state["arena_bought"] >= 1 else []
            if name == "shop_claim_popup":
                return [_BoxHit("点击领取奖励")]
            if name == "shop_refresh_dialog_check":
                return [_BoxHit("免费刷新")]
            if name == "shop_free_refresh_check":
                return [_BoxHit("免费")]
            if name == "shop_refresh_confirm":
                return [_BoxHit("确认")]
            return []

        def shop_find(feat, *_a, **_kw):
            if feat == "lobby_shop_icon":
                shop_state["in_shop"] = True
                return _BoxHit(feat)
            if feat == "shop_basic_tab":
                shop_state["tab"] = "普通"
                return _BoxHit(feat)
            if feat in ("shop_arena_tab", "shop_arena_tab_v2"):
                shop_state["tab"] = "竞技场"
                return _BoxHit(feat)
            if feat == "shop_scrap_tab":
                shop_state["tab"] = "废铁"
                return _BoxHit(feat)
            if feat == "shop_bodytag_tab":
                shop_state["tab"] = "躯体"
                return _BoxHit(feat)
            if feat == "shop_0zuanpay_btn":
                return _BoxHit(feat)
            if feat in ("shop_code_feng", "shop_code_huo") and shop_state["tab"] == "竞技场":
                return _BoxHit(feat)
            if feat == "shop_scrap_diamond" and shop_state["tab"] == "废铁":
                return _BoxHit(feat)
            if feat == "shop_refresh_btn":
                return _BoxHit(feat)
            return None

        events_shop = self._wire_mock_task(shop, shop_ocr, shop_find)
        shop.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(shop.run())
        self.assertIn("click:shop_0zuanpay_btn", events_shop)
        self.assertIn("click:shop_code_feng", events_shop)
        self.assertNotIn("click:shop_code_huo", events_shop)  # 遇不足即停
        self.assertIn("click:shop_scrap_diamond", events_shop)
        self.assertIn("click:MAX", events_shop)

        # 3. SocialRecruitTask: 每日免费单抽后按默认配置直接退出；无社交卡池时绝不误抽
        recruit_free = SocialRecruitTask()
        rec_state = {"in_page": False}
        events_rec_free = self._wire_mock_task(
            recruit_free,
            lambda box, match, name: (
                [] if rec_state["in_page"] and name == "lobby_nav"
                else [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav"
                else [_BoxHit("积分商店")] if name == "recruit_points_shop_check"
                else [_BoxHit("每日免费1次")] if name == "recruit_daily_free"
                else [_BoxHit("跳过")] if name == "recruit_skip"
                else [_BoxHit("确认")] if name == "recruit_confirm"
                else []
            ),
            lambda feat, *_a, **_kw: (
                (rec_state.__setitem__("in_page", True) or _BoxHit(feat))
                if feat == "lobby_recruit_icon"
                else None
            ),
        )
        recruit_free.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(recruit_free.run())
        self.assertIn("click:每日免费1次", events_rec_free)
        self.assertNotIn("click:teamrecruit_start", events_rec_free)

        recruit_guard = SocialRecruitTask()
        recruit_guard.config["领取每日免费单抽"] = False
        rec_guard_state = {"in_page": False}
        events_rec_guard = self._wire_mock_task(
            recruit_guard,
            lambda box, match, name: (
                [] if rec_guard_state["in_page"] and name == "lobby_nav"
                else [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav"
                else [_BoxHit("积分商店")] if name == "recruit_points_shop_check"
                else [_BoxHit("特殊招募 概率UP")] if name == "recruit_banner_title"
                else [_BoxHit(">")] if match and ">" in match
                else []
            ),
            lambda feat, *_a, **_kw: (
                (rec_guard_state.__setitem__("in_page", True) or _BoxHit(feat))
                if feat in ("lobby_recruit_icon", "recruit_next_banner_btn")
                else None
            ),
        )
        recruit_guard.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertFalse(recruit_guard.run())
        self.assertNotIn("click:teamrecruit_start", events_rec_guard)

        # 4. PassRewardTask (3pass + ui_red_dot2) & DailyMissionTask (反叛之路)
        pass_task = PassRewardTask()
        pass_state = {"open": False, "in_pass": False}
        events_pass = self._wire_mock_task(
            pass_task,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and not pass_state["in_pass"]
                else [_BoxHit("任务"), _BoxHit("奖励")] if name == "pass_page_check" and pass_state["in_pass"]
                else [_BoxHit(match[0])] if match and pass_state["in_pass"]
                else []
            ),
            lambda feat, *_a, **_kw: (
                _BoxHit(feat) if feat == "pass_3pass"
                else _BoxHit(feat) if (feat == "pass_3passopen" and pass_state["open"])
                else _BoxHit(feat, x=1240, y=90, width=16, height=16) if feat == "ui_red_dot2"
                else None
            ),
        )
        orig_click_box = pass_task.click_box

        def _pass_click_box(b, *a, **kw):
            orig_click_box(b, *a, **kw)
            if getattr(b, "name", "") == "pass_3pass":
                pass_state["open"] = True

        pass_task.click_box = _pass_click_box  # type: ignore[method-assign]
        pass_task.click_relative = lambda x, y, *a, **kw: (
            events_pass.append(f"rel:{x:.3f},{y:.3f}") or pass_state.__setitem__("in_pass", True)
        )  # type: ignore[method-assign]
        pass_task.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(pass_task.run())
        self.assertIn("click:pass_3pass", events_pass)
        self.assertIn("click:全部领取", events_pass)

        mission = DailyMissionTask()
        mission_state = {"page": "lobby"}
        events_mission = self._wire_mock_task(
            mission,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and mission_state["page"] == "lobby"
                else [_BoxHit("每日任务")] if name == "mission_tabs_check" and mission_state["page"] == "mission"
                else [_BoxHit("任务"), _BoxHit("奖励")] if name == "rebelroad_tabs_check" and mission_state["page"] == "rebel"
                else [_BoxHit(match[0])] if match
                else []
            ),
            lambda feat, *_a, **_kw: (
                (mission_state.__setitem__("page", "mission") or _BoxHit(feat)) if feat == "lobby_mission_icon"
                else (mission_state.__setitem__("page", "rebel") or _BoxHit(feat)) if feat == "rebelroad_banner"
                else None
            ),
        )
        mission.back_to_lobby = lambda: mission_state.__setitem__("page", "lobby") or True  # type: ignore[method-assign]
        self.assertTrue(mission.run())
        self.assertIn("click:rebelroad_banner", events_mission)

    def test_nikke_growth_advise_equip_loop_sync_and_liberation(self) -> None:
        from yes_nk.tasks.AdviseGiftTask import AdviseGiftTask
        from yes_nk.tasks.EquipmentUpgradeTask import EquipmentUpgradeTask
        from yes_nk.tasks.LiberationTask import LiberationTask
        from yes_nk.tasks.LoopRoomAndSyncTask import LoopRoomAndSyncTask

        # 1. AdviseGiftTask: 批量咨询次数不足 -> 降级收藏前3槽位手动对话 -> 好感上限拦截送礼
        adv = AdviseGiftTask()
        adv.config["顺带赠送 1 次好感礼物"] = True
        adv_state = {"page": "lobby", "chat_ticks": 0, "done_slots": 0}

        def adv_ocr(box, match, name):
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")] if adv_state["page"] == "lobby" else []
            if name == "nikke_page_check":
                return [_BoxHit("咨询")] if adv_state["page"] == "nikke" else []
            if name == "nikke_advise_entry":
                adv_state["page"] = "advise_list"
                return [_BoxHit("咨询")]
            if name in ("advise_list_header", "advise_list_header_check", "advise_batch_btn", "advise_batch_btn_check"):
                return [_BoxHit("批量咨询")] if adv_state["page"] == "advise_list" else []
            if name == "advise_batch_entry":
                return [_BoxHit("批量咨询")]
            if name == "advise_batch_no_times_pre":
                return [_BoxHit("剩余咨询次数不足")]
            if name == "advise_batch_close_pre":
                return [_BoxHit("关闭")]
            if name == "char_base_check":
                return [_BoxHit("咨询")] if adv_state["page"] == "char" else []
            if name == "normal_advise":
                return [_BoxHit("咨询")]
            if name == "advise_start_prompt":
                return [_BoxHit("是否对 角色 进行咨询")]
            if name == "normal_advise_confirm2":
                return [_BoxHit("确认")]
            if name == "advise_chat_active" and adv_state["chat_ticks"] == 0:
                adv_state["chat_ticks"] += 1
                return [_BoxHit("自动")]
            if name == "advise_affinity_up":
                return [_BoxHit("好感度提升")]
            if name == "advise_highest_affinity":
                return [_BoxHit("最高等级")]
            if match and "返回" in match:
                adv_state["page"] = "advise_list"
                return [_BoxHit("返回")]
            return []

        def adv_find(feat, *_a, **_kw):
            if feat == "lobby_nikke_nav":
                adv_state["page"] = "nikke"
                return _BoxHit(feat)
            if feat == "advise_gift_btn":
                return _BoxHit(feat)
            return None

        events_adv = self._wire_mock_task(adv, adv_ocr, adv_find)
        orig_adv_rel = adv.click_relative

        def _adv_rel(x, y, *a, **kw):
            orig_adv_rel(x, y, *a, **kw)
            if y < 0.4:
                adv_state["page"] = "char"
                adv_state["done_slots"] += 1

        adv.click_relative = _adv_rel  # type: ignore[method-assign]
        adv.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(adv.run())
        self.assertIn("click:批量咨询", events_adv)
        self.assertNotIn("click:advise_gift_send", events_adv)

        # 2. EquipmentUpgradeTask: 物品栏 -> 库存 -> 装备 -> 升级 -> 2x 素材 -> gearup_confirm
        eq = EquipmentUpgradeTask()
        eq_state = {"in_inv": False}
        events_eq = self._wire_mock_task(
            eq,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and not eq_state["in_inv"]
                else [_BoxHit("库存")] if name == "inventory_header_check" and eq_state["in_inv"]
                else [_BoxHit("装备")] if name == "gear_tab"
                else [_BoxHit("升级")] if name in ("gear_upgrade_btn_peek", "gear_enter_upgrade")
                else [_BoxHit("关闭")] if name == "gearup_close_x"
                else []
            ),
            lambda feat, *_a, **_kw: (
                (eq_state.__setitem__("in_inv", True) or _BoxHit(feat)) if feat == "gearup_itembar"
                else _BoxHit(feat) if feat == "gearup_confirm"
                else None
            ),
        )
        eq.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(eq.run())
        self.assertIn("click:gearup_confirm", events_eq)
        self.assertTrue(any("gearup_fodder_slot_1" in e for e in events_eq))
        self.assertTrue(any("gearup_fodder_slot_2" in e for e in events_eq))

        # 3. LoopRoomAndSyncTask: sync_box_on 被自动关闭 + LEVEL UP 确认
        lrs = LoopRoomAndSyncTask()
        lrs.config["允许使用时间盒子道具"] = False
        lrs_state = {"in_outpost": False}
        events_lrs = self._wire_mock_task(
            lrs,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and not lrs_state["in_outpost"]
                else [_BoxHit("指挥中心")] if name == "outpost_command_center_check" and lrs_state["in_outpost"]
                else [_BoxHit("进入")] if name == "outpost_facility_enter"
                else [_BoxHit("升级")] if name == "loop_room_upgrade"
                else [_BoxHit("确认")] if name.startswith("loop_room_confirm_") or name == "sync_claim_levelup"
                else [_BoxHit("增强")] if name == "sync_enhance_tab"
                else [_BoxHit("自动选择")] if name == "sync_auto_choose"
                else [_BoxHit("开始增强")] if name == "sync_start_enhance"
                else [_BoxHit("LEVEL UP")] if name == "sync_level_up"
                else [_BoxHit("返回")] if match and "返回" in match
                else []
            ),
            lambda feat, *_a, **_kw: (
                (lrs_state.__setitem__("in_outpost", True) or _BoxHit(feat)) if feat == "lobby_outpost_entry"
                else _BoxHit(feat) if feat in ("outpost_loop_room_icon", "outpost_sync_device_icon", "sync_box_on")
                else None
            ),
        )
        lrs.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(lrs.run())
        self.assertTrue(any("sync_disable_time_box" in e for e in events_lrs))
        self.assertIn("click:开始增强", events_lrs)

        # 4. LiberationTask: 从妮姬进入更生馆 + suddenevent + 消费关键字保护
        lib = LiberationTask()
        lib_state = {"page": "lobby", "claimed": 0}
        events_lib = self._wire_mock_task(
            lib,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and lib_state["page"] == "lobby"
                else [_BoxHit("咨询")] if name == "nikke_page_check" and lib_state["page"] == "nikke"
                else (lib_state.__setitem__("page", "lib") or [_BoxHit("更生")]) if name == "intogengshengguan"
                else [_BoxHit("任务")] if name == "liberation_page_check" and lib_state["page"] == "lib"
                else [_BoxHit("跳过")] if name == "liberation_suddenevent_skip" and lib_state["claimed"] == 1
                else [_BoxHit("消耗 50 珠宝刷新")] if name == "liberation_confirm_guard"
                else [_BoxHit("确认")] if name == "new_gs_char_confirm"
                else []
            ),
            lambda feat, *_a, **_kw: (
                (lib_state.__setitem__("page", "nikke") or _BoxHit(feat)) if feat == "lobby_nikke_nav"
                else (lib_state.__setitem__("claimed", lib_state["claimed"] + 1) or _BoxHit(feat))
                if feat == "liberation_yes_purple" and lib_state["claimed"] < 1
                else None
            ),
        )
        lib.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(lib.run())
        self.assertIn("click:liberation_yes_purple", events_lib)
        self.assertNotIn("click:确认", events_lib)  # 珠宝刷新护栏拦截

    def test_ark_combat_simroom_arena_interception_and_tower(self) -> None:
        import datetime
        from unittest.mock import patch
        from yes_nk.tasks.ArenaTask import ArenaTask
        from yes_nk.tasks.InterceptionTask import InterceptionTask
        from yes_nk.tasks.SimulationRoomTask import SimulationRoomTask
        from yes_nk.tasks.TribeTowerTask import TribeTowerTask

        # 1. SimulationRoomTask: 残留模拟重置 -> 5-C -> 快速模拟 -> 无法快速重试 -> 不再显示退出
        sim = SimulationRoomTask()
        sim_state = {"page": "lobby", "sim_step": 0}
        events_sim = self._wire_mock_task(
            sim,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and sim_state["page"] == "lobby"
                else [_BoxHit("模拟结束")] if name == "sim_residual_check" and sim_state["sim_step"] == 0
                else (sim_state.__setitem__("sim_step", 1) or [_BoxHit("模拟结束")]) if name == "sim_residual_end"
                else [_BoxHit("确认")] if name == "sim_reset_confirm"
                else [_BoxHit("开始模拟")] if name == "sim_room_entry_check"
                else [_BoxHit("快速模拟")] if name in ("sim_quick_check", "sim_quick_click")
                else (sim_state.__setitem__("sim_step", 2) or [_BoxHit("无法进行快速")])
                if name == "sim_not_5c" and sim_state["sim_step"] == 1
                else [_BoxHit("不再显示")] if name == "sim_had_done" and sim_state["sim_step"] >= 2
                else []
            ),
            lambda feat, *_a, **_kw: (
                (sim_state.__setitem__("page", "ark") or _BoxHit(feat)) if feat == "lobby_ark_icon"
                else (sim_state.__setitem__("page", "sim") or _BoxHit(feat)) if feat == "ark_sim_room_entry"
                else _BoxHit(feat) if feat in ("simroom_5c", "simroom_exit")
                else None
            ),
        )
        sim.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(sim.run())
        self.assertIn("click:simroom_5c", events_sim)
        self.assertIn("click:simroom_exit", events_sim)
        self.assertGreaterEqual(events_sim.count("click:快速模拟"), 2)

        # 2. ArenaTask: 特殊领奖 + 新人竞技场 OFF->ON 切换 + 币不足拦截取消
        arena = ArenaTask()
        arena_state = {"page": "lobby", "special_claims": 0, "rookie_round": 0, "toggled_on": False}

        def arena_ocr(box, match, name):
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")] if arena_state["page"] == "lobby" else []
            if name == "arena_select_check":
                return [_BoxHit("新人竞技场"), _BoxHit("特殊竞技场")]
            if match and "特殊竞技场" in match and arena_state["page"] == "arena":
                arena_state["page"] = "special"
                return [_BoxHit("特殊竞技场")]
            if name == "special_arena_title":
                return [_BoxHit("特殊竞技场")]
            if name == "special_arena_claim" and arena_state["special_claims"] == 0:
                arena_state["special_claims"] += 1
                return [_BoxHit("领取")]
            if match and "新人竞技场" in match and arena_state["page"] == "arena":
                arena_state["page"] = "rookie"
                return [_BoxHit("新人竞技场")]
            if name == "rookie_arena_top_check":
                return [_BoxHit("新人")]
            if name == "arena_enter_fight":
                arena_state["rookie_round"] += 1
                return [_BoxHit("进入战斗")]
            if name == "arena_no_chance":
                return [_BoxHit("币不足")] if arena_state["rookie_round"] >= 2 else []
            if name == "arena_cancel_btn":
                return [_BoxHit("取消")]
            if name == "arena_havechance_check":
                return [_BoxHit("快速战斗")]
            if name == "arena_fast_off" and not arena_state["toggled_on"]:
                arena_state["toggled_on"] = True
                return [_BoxHit("OFF")]
            if name == "arena_bottom_fight":
                return [_BoxHit("进入战斗")]
            if match and "返回" in match:
                arena_state["page"] = "arena"
                return [_BoxHit("返回")]
            return []

        events_arena = self._wire_mock_task(
            arena,
            arena_ocr,
            lambda feat, *_a, **_kw: (
                (arena_state.__setitem__("page", "ark") or _BoxHit(feat)) if feat == "lobby_ark_icon"
                else (arena_state.__setitem__("page", "arena") or _BoxHit(feat)) if feat == "ark_arena_entry"
                else None
            ),
        )
        arena.wait_battle_result = lambda *_a, **_kw: (True, False)  # type: ignore[method-assign]
        arena.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(arena.run())
        self.assertIn("click:领取", events_arena)
        self.assertIn("click:OFF", events_arena)
        self.assertIn("click:取消", events_arena)

        # 3. InterceptionTask: 周一手操跳过 + 切换 Boss 到镜像容器 + 每日至少首战后快速扫荡
        inter_mon = InterceptionTask()
        inter_mon.config["是否周一手操boss战"] = True
        with patch("yes_nk.tasks.InterceptionTask.datetime") as mock_dt:
            mock_dt.date.today.return_value = datetime.date(2026, 11, 23)  # Monday
            self.assertTrue(inter_mon.run())

        inter = InterceptionTask()
        inter.config["特殊拦截战Boss"] = "镜像容器"
        inter_state = {"page": "lobby", "boss_idx": 0, "manual_done": False, "quick_done": 0}
        bosses = ["克拉肯", "镜像容器"]

        def inter_ocr(box, match, name):
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")] if inter_state["page"] == "lobby" else []
            if name == "interception_page_check":
                return [_BoxHit("异常拦截战")]
            if name == "interception_boss_check":
                cur = bosses[min(inter_state["boss_idx"], len(bosses) - 1)]
                if match and cur in match:
                    return [_BoxHit(cur)]
                inter_state["boss_idx"] += 1
                return []
            if name == "interception_no_chance":
                return [_BoxHit("已超出进入次数")] if inter_state["quick_done"] >= 1 else []
            if name == "interception_cannot_quick":
                return [_BoxHit("每日至少游玩1次后")] if not inter_state["manual_done"] else []
            if name == "interception_battle":
                inter_state["manual_done"] = True
                return [_BoxHit("进入战斗")]
            if name == "interception_quick":
                inter_state["quick_done"] += 1
                return [_BoxHit("快速战斗")]
            if match and "点击任意处" in match:
                return [_BoxHit("点击任意处")]
            return []

        events_inter = self._wire_mock_task(
            inter,
            inter_ocr,
            lambda feat, *_a, **_kw: (
                (inter_state.__setitem__("page", "ark") or _BoxHit(feat)) if feat == "lobby_ark_icon"
                else (inter_state.__setitem__("page", "inter") or _BoxHit(feat)) if feat == "ark_interception_entry"
                else None
            ),
        )
        inter._wait_battle_finish = lambda *_a, **_kw: True  # type: ignore[method-assign]
        inter.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(inter.run())
        self.assertIn("click:进入战斗", events_inter)
        self.assertIn("click:快速战斗", events_inter)

        # 4. TribeTowerTask: 跳过未开放朝圣者 -> 进泰特拉 -> 关闭菲比礼包
        tower = TribeTowerTask()
        tower.config["挑战无限之塔"] = False
        tower_state = {"page": "lobby", "cur_tower": "", "feibi": False}
        events_tower = self._wire_mock_task(
            tower,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and tower_state["page"] == "lobby"
                else [_BoxHit("开启")] if name == "tower_open_check"
                else (tower_state.__setitem__("cur_tower", match[0]) or [_BoxHit(match[0])])
                if match and any(t in match for t in ("朝圣者", "泰特拉", "米西利斯", "极乐净土"))
                else [_BoxHit("仅在指定期间开放")] if name == "tower_closed_check" and tower_state["cur_tower"] == "朝圣者"
                else [_BoxHit("同时出现的礼包")] if name == "tower_flashsale" and not tower_state["feibi"]
                else (tower_state.__setitem__("feibi", True) or [_BoxHit("点击关闭")]) if name == "tower_flashsale_close"
                else [_BoxHit("进入战斗")] if match and "进入战斗" in match
                else [_BoxHit("返回")] if match and "返回" in match
                else []
            ),
            lambda feat, *_a, **_kw: (
                (tower_state.__setitem__("page", "ark") or _BoxHit(feat)) if feat == "lobby_ark_icon"
                else (tower_state.__setitem__("page", "tower") or _BoxHit(feat)) if feat == "ark_tribe_tower_entry"
                else None
            ),
        )
        tower._wait_tower_battle = lambda *_a, **_kw: (True, False)  # type: ignore[method-assign]
        tower.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(tower.run())
        self.assertIn("click:朝圣者", events_tower)
        self.assertIn("click:泰特拉", events_tower)
        self.assertIn("click:点击关闭", events_tower)
        self.assertNotIn("click:米西利斯", events_tower)  # 未开打满时完成首座开放企业塔即结束

    def test_raid_coop_and_event_story_goddess_fall(self) -> None:
        from yes_nk.tasks.EventStoryTask import (
            EventStoryTask,
            detect_rotated_ocr,
            enhance_crop,
            find_stage_hit_in_ocr_results,
            match_stage_code,
            parse_stage,
            rotate_crop,
            stages_equal,
            stages_equal_loose,
        )
        from yes_nk.tasks.RaidAndCoopTasks import CoopOperationTask, SoloRaidTask, UnionRaidTask

        # 1. stagenum / stagematch / RotatedOCR 纯函数验证
        self.assertEqual(parse_stage("1-01"), (1, 1))
        self.assertIsNone(parse_stage("101"))
        self.assertTrue(stages_equal("1-01", "1-1"))
        self.assertTrue(stages_equal_loose("I-11", "1-11"))
        self.assertEqual(match_stage_code("1-11", "1-11"), "严格")
        hit_match = find_stage_hit_in_ocr_results(
            [
                _BoxHit("CLEAR", x=420, y=200, width=50, height=20),
                _BoxHit("1-11", x=420, y=240, width=50, height=20),
            ],
            ["1-11"],
        )
        self.assertIsNotNone(hit_match)
        self.assertEqual(hit_match[0], "1-11")

        crop = _solid_frame(120, height=20, width=40)
        rot = rotate_crop(crop, 15.0)
        self.assertIsNotNone(rot)
        enh = enhance_crop(crop, scale=2, sharpen_strength=1.0)
        self.assertEqual(enh.shape[:2], (40, 80))

        class _RotHost:
            def ocr(self, **kwargs):
                self.last_frame = kwargs.get("frame")
                return [_BoxHit("0/5", x=10, y=4, width=20, height=10)]

        host = _RotHost()
        rot_hit = detect_rotated_ocr(
            host,  # type: ignore[arg-type]
            (0.2, 0.2, 0.8, 0.8),
            "0/5",
            frame=_solid_frame(50, height=100, width=100),
            angle_step=15,
            angle_range=15,
        )
        self.assertIsNotNone(rot_hit)
        self.assertEqual(rot_hit.name, "0/5")
        self.assertIsNotNone(host.last_frame)

        # 2. CoopOperationTask: 匹配 -> 难度普通 -> 配对 -> 接受 -> 准备 -> 超出奖励次数取消
        coop = CoopOperationTask()
        coop.config["每日匹配次数"] = 2
        coop_state = {"page": "lobby", "finished": 0}
        events_coop = self._wire_mock_task(
            coop,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and coop_state["page"] == "lobby"
                else [_BoxHit("协同作战")] if name == "coop_top_check"
                else [_BoxHit("已超出每日游戏奖励次数")] if name == "coop_limit_check" and coop_state["finished"] >= 1
                else [_BoxHit("取消")] if name == "coop_limit_cancel"
                else [_BoxHit("开始匹配")] if name == "coop_start_match"
                else [_BoxHit("选择匹配难度")] if name == "coop_diff_dialog"
                else [_BoxHit("普通")] if name == "coop_diff_option"
                else [_BoxHit("确认")] if name in ("coop_diff_confirm", "coop_matching_confirm")
                else [_BoxHit("正在配对中")] if name == "coop_matching_dialog"
                else [_BoxHit("已完成匹配")] if name == "coop_match_found_check"
                else [_BoxHit("接受")] if name == "coop_accept_ocr"
                else [_BoxHit("协同作战")] if name == "coop_room_header"
                else [_BoxHit("准备")] if name == "coop_ready_btn"
                else (coop_state.__setitem__("finished", coop_state["finished"] + 1) or [_BoxHit("点击任意处")])
                if name == "coop_exit_result"
                else []
            ),
            lambda feat, *_a, **_kw: (
                (coop_state.__setitem__("page", "coop") or _BoxHit(feat)) if feat == "lobby_coop_banner"
                else _BoxHit(feat) if feat == "teambattle_accept"
                else None
            ),
        )
        coop.wait_battle_result = lambda *_a, **_kw: (True, False)  # type: ignore[method-assign]
        coop.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(coop.run())
        self.assertIn("click:接受", events_coop)
        self.assertIn("click:准备", events_coop)
        self.assertIn("click:取消", events_coop)

        # 3. SoloRaidTask: 通关相应关卡 -> 挑战 -> 01 无法选择换 02 -> 快速战斗 MAX
        solo = SoloRaidTask()
        solo_state = {"page": "lobby", "quick_unlocked": False, "team_02": False}
        events_solo = self._wire_mock_task(
            solo,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and solo_state["page"] == "lobby"
                else [_BoxHit("单人突击")] if name == "solo_raid_top_check"
                else [_BoxHit("快速战斗")] if name == "soloraid_quickfight"
                else [_BoxHit("剩余次数")] if name == "soloraid_havetimes" and solo_state["quick_unlocked"]
                else [_BoxHit("进行战斗")] if name == "soloraid_intofight2"
                else [_BoxHit("快速战斗在通关相应关卡后即可使用")] if name == "soloraid_quickfight_no"
                else [_BoxHit("挑战")] if name == "soloraid_challenge_btn"
                else [_BoxHit("进入战斗")] if name in ("soloraid_intofight", "soloraid_intofight_retry")
                else [_BoxHit("部队中包含无法选择的妮姬")] if name in ("soloraid_noteams_check", "soloraid_noteams_recheck") and not solo_state["team_02"]
                else [_BoxHit("01")] if name == "soloraid_team_01"
                else (solo_state.__setitem__("team_02", True) or [_BoxHit("02")]) if name == "soloraid_team_02"
                else [_BoxHit("确认")] if name == "soloraid_finish_comfirm"
                else []
            ),
            lambda feat, *_a, **_kw: (
                (solo_state.__setitem__("page", "solo") or _BoxHit(feat)) if feat == "lobby_solo_raid_banner"
                else None
            ),
        )
        solo.wait_battle_result = lambda *_a, **_kw: (
            solo_state.__setitem__("quick_unlocked", True) or (True, False)
        )  # type: ignore[method-assign]
        solo.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(solo.run())
        self.assertIn("click:02", events_solo)
        self.assertIn("click:进行战斗", events_solo)

        # 4. UnionRaidTask: 领奖 + Boss + 02 换队 + 进入战斗
        union = UnionRaidTask()
        union.config["每日出刀次数"] = 1
        union_state = {"page": "lobby", "switched": False}
        events_union = self._wire_mock_task(
            union,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and union_state["page"] == "lobby"
                else [_BoxHit("联盟")] if name == "union_header_check"
                else [_BoxHit("联盟突袭")] if name in ("union_raid_entry", "union_raid_check")
                else [_BoxHit("奖励")] if name == "union_tuxi_rewards"
                else [_BoxHit("确认")] if name == "union_claim_tuxi_rewards"
                else [_BoxHit("进入战斗")] if name in ("union_fight_btn", "union_fight_retry")
                else [_BoxHit("无法")] if name in ("union_cantfight_upper", "union_cantfight_lower") and not union_state["switched"]
                else (union_state.__setitem__("switched", True) or [_BoxHit("02")]) if name == "union_team_02"
                else [_BoxHit("点击任意")] if name == "union_fight_finish"
                else []
            ),
            lambda feat, *_a, **_kw: (
                (union_state.__setitem__("page", "union") or _BoxHit(feat)) if feat == "lobby_union_icon"
                else None
            ),
        )
        union.wait_battle_result = lambda *_a, **_kw: (True, False)  # type: ignore[method-assign]
        union.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(union.run())
        self.assertIn("click:02", events_union)
        self.assertIn("click:进入战斗", events_union)

        # 5. EventStoryTask: GoddessFall 签到/任务 + noteam 5妮姬补满 + 快速战斗 MAX + 商店资金不足停止
        ev = EventStoryTask()
        ev.config["商店兑换高级招募券"] = True
        ev.config["商店兑换普通招募券"] = True
        ev_state = {"page": "lobby", "shop_buys": 0, "team_filled": False}
        events_ev = self._wire_mock_task(
            ev,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and ev_state["page"] == "lobby"
                else [_BoxHit("活动地区")] if name == "event_home_hdr"
                else [_BoxHit("签到印章")] if name == "event_qiandao_entry"
                else [_BoxHit("全部领取")] if name in ("event_qiandao_claim_all", "event_mission_claim")
                else [_BoxHit("确定")] if name == "event_qiandao_confirm"
                else [_BoxHit("剧情活动")] if name == "event_story_entry"
                else [_BoxHit("Enter")] if name == "event_enter_btn"
                else [_BoxHit("活动关卡")] if name in ("event_already_stage_list", "event_stage_list_ready")
                else [_BoxHit("1-11", x=450, y=300)] if name == "event_stage_list"
                else [_BoxHit("进入战斗")] if name in ("event_into_fight_btn", "event_into_fight_after_team")
                else [_BoxHit("未编队")] if name == "event_noteam_popup" and not ev_state["team_filled"]
                else (ev_state.__setitem__("team_filled", True) or [_BoxHit("保存")]) if name == "event_noteam_save"
                else [_BoxHit("商店")] if name in ("event_open_shop", "event_in_shop_check")
                else [_BoxHit("购买道具")] if name == "event_shop_buy_dialog"
                else (ev_state.__setitem__("shop_buys", ev_state["shop_buys"] + 1) or [_BoxHit("购买")]) if name == "event_shop_buy_btn"
                else [_BoxHit("资金不足")] if name == "event_shop_nocoin" and ev_state["shop_buys"] >= 1
                else [_BoxHit("点击领取奖励")] if name == "event_shop_claim"
                else [_BoxHit("挑战")] if name == "event_open_challenge"
                else [_BoxHit("CHALLENGE STAGE")] if name == "event_challenge_stage"
                else [_BoxHit("进入战斗")] if name == "event_challenge_fight"
                else []
            ),
            lambda feat, *_a, **_kw: (
                (ev_state.__setitem__("page", "event") or _BoxHit(feat)) if feat in ("goddessfall_into", "lobby_event_banner")
                else _BoxHit(feat) if feat in ("goddessfall_mission", "noteam_btn", "event_premiumticket", "event_basicticket")
                else None
            ),
        )
        ev.wait_battle_result = lambda *_a, **_kw: (True, False)  # type: ignore[method-assign]
        ev.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(ev.run())
        self.assertIn("click:noteam_btn", events_ev)
        self.assertIn("click:保存", events_ev)
        self.assertIn("click:event_premiumticket", events_ev)
        self.assertNotIn("click:event_basicticket", events_ev)  # 资金不足即停

    def test_real_machine_four_fixes_calibration_and_regression(self) -> None:
        import json
        import numpy as np
        from yes_nk.config import PROJECT_ROOT
        from yes_nk.scene.NikkeScene import NikkeROI
        from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
        from yes_nk.tasks.MailTask import MailTask
        from yes_nk.tasks.SocialRecruitTask import RECRUIT_SKIP_ROI, SocialRecruitTask

        # 1. 前哨防御 ROI 必须严格避开上方“前哨基地”标题与右侧“派遣公告栏”
        x1, y1, x2, y2 = NikkeROI.LOBBY_OUTPOST_DEFENSE
        self.assertGreaterEqual(y1, 0.800)
        self.assertLessEqual(x2, 0.335)

        # 2. 校准后的 COCO bbox：lobby_friend_icon 必须明显高于 lobby_union_icon，outpost 不含百分比数字区
        coco = json.loads((PROJECT_ROOT / "assets" / "result.json").read_text(encoding="utf-8"))
        cats = {c["id"]: c["name"] for c in coco["categories"]}
        imgs = {im["id"]: Path(im["file_name"]).stem for im in coco["images"]}
        by_name = {
            cats[ann["category_id"]]: ann["bbox"]
            for ann in coco["annotations"]
            if imgs.get(ann["image_id"]) == cats.get(ann["category_id"])
        }
        fx, fy, fw, fh = by_name["lobby_friend_icon"]
        ux, uy, uw, uh = by_name["lobby_union_icon"]
        ox, oy, ow, oh = by_name["lobby_outpost_defense_btn"]
        self.assertLess(fy + fh, uy)
        self.assertLessEqual(ox + ow, 385)  # 避开右侧 072%/100% 数字区
        self.assertGreaterEqual(oy, 580)

        # 3. 底部导航左半区域暗化检测 + 亮色 X 活动弹窗关闭（即使弹窗底部右偏有亮色“全部领取”按钮）
        daily_login_like = np.full((900, 1600, 3), 25, dtype=np.uint8)
        daily_login_like[830:875, 860:1030] = (240, 180, 40)  # 右偏“全部领取”蓝按钮 [0.537..0.644]
        self.assertFalse(BaseNikkeTask._is_lobby_nav_unobscured(daily_login_like))

        clean_lobby_like = np.full((900, 1600, 3), 30, dtype=np.uint8)
        clean_lobby_like[850:890, 580:760] = (230, 230, 230)  # 左侧“妮姬/部队”亮文字 [0.36..0.475]
        self.assertTrue(BaseNikkeTask._is_lobby_nav_unobscured(clean_lobby_like))

        # 合成暗背景 + (1008, 226) 亮白 X（模拟 战线突破 / 5x5 活动弹窗）
        promo_modal = np.full((900, 1600, 3), 35, dtype=np.uint8)
        for d in range(-8, 9):
            for th in (-1, 0, 1):
                promo_modal[226 + d, 1008 + d + th] = (245, 245, 245)
                promo_modal[226 + d, 1008 - d + th] = (245, 245, 245)

        promo_task = MailTask()
        clicked_boxes: list[tuple[int, int, str]] = []
        promo_task._peek_latest_frame = lambda: promo_modal  # type: ignore[method-assign]
        promo_task.ocr = lambda **kw: (  # type: ignore[method-assign]
            [_BoxHit("剩余时间")]
            if (kw.get("name") or getattr(kw.get("box"), "name", "")) == "event_promo_header"
            else []
        )
        promo_task.click_box = lambda box, *a, **kw: clicked_boxes.append(  # type: ignore[method-assign]
            (int(box.x + box.width / 2), int(box.y + box.height / 2), str(getattr(box, "name", "")))
        )
        promo_task.sleep = lambda _s: None  # type: ignore[method-assign]
        self.assertTrue(promo_task._dismiss_event_promo_popup(promo_modal))
        self.assertEqual(len(clicked_boxes), 1)
        self.assertLessEqual(abs(clicked_boxes[0][0] - 1008), 3)
        self.assertLessEqual(abs(clicked_boxes[0][1] - 226), 3)

        # 4. SocialRecruitTask 实帧下轮询跳过前几帧黑屏/电梯动画，等“跳过”出现再确认退出
        self.assertLessEqual(RECRUIT_SKIP_ROI[0], 1160.0 / 1280.0)
        self.assertGreaterEqual(RECRUIT_SKIP_ROI[3], 55.0 / 720.0)
        recruit = SocialRecruitTask()
        gacha_frame = np.zeros((900, 1600, 3), dtype=np.uint8)
        state = {"ticks": 0, "skipped": False, "confirmed": False, "back": False}

        def rec_ocr(**kw):
            name = kw.get("name") or getattr(kw.get("box"), "name", "")
            if name == "recruit_skip":
                state["ticks"] += 1
                if state["ticks"] >= 3 and not state["skipped"]:
                    return [_BoxHit("跳过")]
                return []
            if name == "recruit_confirm" and state["skipped"] and not state["confirmed"]:
                return [_BoxHit("确认")]
            if name == "recruit_points_shop_check" and state["confirmed"]:
                state["back"] = True
                return [_BoxHit("积分商店")]
            return []

        recruit.ocr = rec_ocr  # type: ignore[method-assign]
        recruit.capture_frame = lambda: gacha_frame  # type: ignore[method-assign]
        recruit._peek_latest_frame = lambda: gacha_frame  # type: ignore[method-assign]
        recruit.sleep = lambda _s: None  # type: ignore[method-assign]
        recruit.find_one = lambda *a, **kw: None  # type: ignore[method-assign]
        recruit.click_box = lambda box, *a, **kw: (  # type: ignore[method-assign]
            state.__setitem__("skipped", True) if "跳过" in getattr(box, "name", "")
            else state.__setitem__("confirmed", True) if "确认" in getattr(box, "name", "")
            else None
        )
        recruit._finish_recruit_animation()
        self.assertTrue(state["skipped"])
        self.assertTrue(state["confirmed"])
        self.assertTrue(state["back"])

    def test_live_095649_six_regressions(self) -> None:
        import os
        import cv2
        import numpy as np
        from yes_nk.tasks.AdviseGiftTask import AdviseGiftTask
        from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
        from yes_nk.tasks.DailyMissionTask import DailyMissionTask
        from yes_nk.tasks.DispatchTask import DispatchTask
        from yes_nk.tasks.InterceptionTask import InterceptionTask
        from yes_nk.tasks.OutpostDefenseTask import OutpostDefenseTask
        from yes_nk.tasks.PassRewardTask import PassRewardTask
        from yes_nk.tasks.ShopTask import ShopTask

        # 1. 战斗暂停模态禁止在 handle_common_popups 中点 X 恢复战斗；ensure_in_lobby 走“放弃战斗 -> 确认”
        combat_task = BaseNikkeTask()
        combat_state = {"screen": "pause", "aborted": False}

        def combat_ocr(box, match, name):
            sc = combat_state["screen"]
            if sc == "lobby" and name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")]
            if sc == "pause":
                if name == "combat_pause_header_check":
                    return [_BoxHit("暂停")]
                if name == "combat_pause_actions_check":
                    return [_BoxHit("放弃战斗"), _BoxHit("快速完成"), _BoxHit("重新挑战")]
                if name == "combat_pause_give_up":
                    return [_BoxHit("放弃战斗")]
                if name == "combat_give_up_confirm":
                    combat_state["aborted"] = True
                    combat_state["screen"] = "lobby"
                    return [_BoxHit("确认")]
            return []

        events_combat = self._wire_mock_task(
            combat_task,
            combat_ocr,
            lambda feat, *_a, **_kw: _BoxHit(feat) if feat == "popup_close_x" and combat_state["screen"] == "pause" else None,
        )
        self.assertFalse(combat_task.handle_common_popups())
        self.assertNotIn("click:popup_close_x", events_combat)
        self.assertTrue(combat_task.ensure_in_lobby())
        self.assertTrue(combat_state["aborted"])
        self.assertIn("click:放弃战斗", events_combat)
        self.assertNotIn("key:ESC", events_combat)

        # 2. “确定要结束游戏吗？”弹窗在 handle_common_popups 下只点“取消”，绝不点“确认”
        exit_task = BaseNikkeTask()
        exit_events = self._wire_mock_task(
            exit_task,
            lambda box, match, name: (
                [_BoxHit("确定要结束游戏吗？")] if name == "exit_game_dialog_check"
                else [_BoxHit("取消")] if name == "exit_game_cancel"
                else []
            ),
        )
        self.assertTrue(exit_task.handle_common_popups())
        self.assertIn("click:取消", exit_events)
        self.assertNotIn("click:确认", exit_events)

        # 3. 拦截战默认战斗等待上限扩展到 >= 360s，且未完成返回 False 不伪造 done+=1
        import inspect

        self.assertGreaterEqual(
            float(inspect.signature(InterceptionTask._wait_battle_finish).parameters["max_battle_seconds"].default),
            360.0,
        )
        inter = InterceptionTask()
        inter_state = {"page": "lobby"}
        inter_events = self._wire_mock_task(
            inter,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and inter_state["page"] == "lobby"
                else [_BoxHit("异常拦截战")] if name == "interception_page_check"
                else [_BoxHit("进入战斗")] if name == "interception_battle"
                else []
            ),
            lambda feat, *_a, **_kw: (
                (inter_state.__setitem__("page", "ark") or _BoxHit(feat)) if feat == "lobby_ark_icon"
                else (inter_state.__setitem__("page", "inter") or _BoxHit(feat)) if feat == "ark_interception_entry"
                else None
            ),
        )
        wait_calls: list[bool] = []

        def _fake_wait(max_battle_seconds: float = 420.0) -> bool:
            wait_calls.append(True)
            return False

        inter._select_mode_and_enter_boss = lambda: None  # type: ignore[method-assign]
        inter._wait_battle_finish = _fake_wait  # type: ignore[method-assign]
        inter.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertFalse(inter.run())
        self.assertEqual(len(wait_calls), 1)
        self.assertIn("click:进入战斗", inter_events)

        # 4. 商店：POPUP_CENTER_DIALOG 之外的 0 钻“购买”+ 免责声明放行 + CN“免费”徽章刷新（无“免费”字确认框）
        shop = ShopTask()
        shop_state = {"in_shop": False, "bought": 0, "refreshed": False}

        def shop_ocr(box, match, name):
            if name == "lobby_nav":
                return [] if shop_state["in_shop"] else [_BoxHit("大厅"), _BoxHit("妮姬")]
            if name == "shop_mall_check":
                return [_BoxHit("百货商店")] if shop_state["in_shop"] else []
            if name == "shop_first_slot":
                return [] if shop_state["bought"] >= 2 or (shop_state["bought"] >= 1 and not shop_state["refreshed"]) else [_BoxHit("100% SALE")]
            if name == "shop_dialog_safety":
                return [_BoxHit("使用珠宝招募或购买道具时，优先扣除免费珠宝。")]
            if name == "shop_buy_dialog_check":
                return [_BoxHit("购买")]
            if name == "shop_claim_popup":
                return [_BoxHit("点击领取奖励")]
            if name == "shop_refresh_badge_free":
                return [] if shop_state["refreshed"] else [_BoxHit("免费")]
            if name == "shop_refresh_dialog_check":
                return [_BoxHit("确认")]
            if name == "shop_refresh_cost_check":
                return [_BoxHit("消耗资金")]
            if name == "shop_refresh_confirm":
                shop_state["refreshed"] = True
                return [_BoxHit("确认")]
            return []

        def shop_find(feat, *_a, **_kw):
            if feat == "lobby_shop_icon":
                shop_state["in_shop"] = True
                return _BoxHit(feat)
            if feat == "shop_0zuanpay_btn":
                shop_state["bought"] += 1
                return _BoxHit(feat, x=815, y=744, width=38, height=34)
            if feat == "shop_refresh_btn":
                return _BoxHit(feat)
            return None

        events_shop = self._wire_mock_task(shop, shop_ocr, shop_find)
        shop.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(shop.run())
        self.assertIn("click:shop_0zuanpay_btn", events_shop)
        self.assertTrue(shop_state["refreshed"])
        self.assertGreaterEqual(shop_state["bought"], 2)

        # 5. 前哨防御 / 每日任务 / 派遣：领取后的 dismiss_transient_popups 不误点业务弹窗 X
        outpost = OutpostDefenseTask()
        outpost.config["执行每日免费一举歼灭"] = True
        op_state = {"page": "lobby", "claimed": False, "wipe_open": False, "wipe_done": False}

        def op_ocr(box, match, name):
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")] if op_state["page"] == "lobby" else []
            if name == "outpost_defense_check":
                return [_BoxHit("获得奖励"), _BoxHit("一举歼灭")] if op_state["page"] == "outpost" else []
            if name == "outpost_claim_reward_popup" and not op_state["claimed"]:
                op_state["claimed"] = True
                op_state["page"] = "outpost"
                return [_BoxHit("点击领取奖励")]
            if name == "outpost_dialog_still_open":
                return [_BoxHit("一举歼灭")]
            if name == "outpost_wipe_out_ocr":
                op_state["wipe_open"] = True
                return [_BoxHit("一举歼灭")]
            if name == "wipe_out_dialog_check":
                return [_BoxHit("进行歼灭")] if op_state["wipe_open"] else []
            if name == "wipe_out_free_check":
                return [_BoxHit("免费")]
            if name == "wipe_out_confirm":
                op_state["wipe_done"] = True
                return [_BoxHit("进行歼灭")]
            if name == "outpost_wipe_claim":
                return [_BoxHit("点击领取奖励")]
            if match and "获得奖励" in match:
                return [_BoxHit("获得奖励")]
            return []

        events_op = self._wire_mock_task(
            outpost,
            op_ocr,
            lambda feat, *_a, **_kw: (
                (op_state.__setitem__("page", "outpost") or _BoxHit(feat)) if feat == "lobby_outpost_defense_btn"
                else _BoxHit("popup_close_x") if feat == "popup_close_x" and op_state["page"] == "outpost"
                else None
            ),
        )
        outpost.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(outpost.run())
        self.assertTrue(op_state["wipe_done"])
        self.assertNotIn("click:popup_close_x", events_op)

        mission = DailyMissionTask()
        mission.config["顺带领取反叛之路奖励"] = False
        ms_state = {"page": "lobby", "weekly_claimed": False}

        def ms_ocr(box, match, name):
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")] if ms_state["page"] == "lobby" else []
            if name == "mission_tabs_check":
                return [_BoxHit("每日任务")] if ms_state["page"] == "mission" else []
            if name == "mission_reward_header_peek":
                return [_BoxHit("奖励")]
            if name == "mission_claim_popup":
                return [_BoxHit("点击领取奖励")]
            if match and "每周任务" in match:
                ms_state["page"] = "weekly"
                return [_BoxHit("每周任务")]
            if match and "全部领取" in match:
                if ms_state["page"] == "weekly":
                    ms_state["weekly_claimed"] = True
                return [_BoxHit("全部领取")]
            return []

        self._wire_mock_task(
            mission,
            ms_ocr,
            lambda feat, *_a, **_kw: (
                (ms_state.__setitem__("page", "mission") or _BoxHit(feat)) if feat == "lobby_mission_icon"
                else _BoxHit("popup_close_x") if feat == "popup_close_x" and ms_state["page"] in ("mission", "weekly")
                else None
            ),
        )
        mission.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(mission.run())
        self.assertTrue(ms_state["weekly_claimed"])

        # 6. AdviseGiftTask 批量咨询后看到 0/10 配额则跳过顶部收藏单人咨询；PassRewardTask 兼容 MISSION PSS + pass_3pass 实帧模板
        adv = AdviseGiftTask()
        adv_state = {"page": "lobby", "next_clicked": False}
        events_adv = self._wire_mock_task(
            adv,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and adv_state["page"] == "lobby"
                else [_BoxHit("咨询")] if name == "nikke_page_check" and adv_state["page"] == "nikke"
                else (adv_state.__setitem__("page", "advise") or [_BoxHit("咨询")]) if name == "nikke_advise_entry"
                else [_BoxHit("批量咨询")] if name in ("advise_list_header", "advise_list_header_check", "advise_batch_btn", "advise_batch_btn_check", "advise_batch_entry", "advise_batch_dialog_btn")
                else [_BoxHit("确认")] if name == "advise_batch_confirm_fallback"
                else (adv_state.__setitem__("next_clicked", True) or [_BoxHit("点击进行下一步")]) if name == "advise_batch_next" and not adv_state["next_clicked"]
                else [_BoxHit("咨询次数"), _BoxHit("0/10")] if name in ("advise_quota_settled_peek", "advise_quota_bar_check") and adv_state["next_clicked"]
                else []
            ),
            lambda feat, *_a, **_kw: (
                (adv_state.__setitem__("page", "nikke") or _BoxHit(feat)) if feat == "lobby_nikke_nav"
                else _BoxHit(feat) if feat == "advise_confirm_batch"
                else None
            ),
        )
        adv.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(adv.run())
        self.assertIn("click:点击进行下一步", events_adv)
        self.assertFalse(any("advise_favorite_nikke_" in e for e in events_adv))

        pass_task = PassRewardTask()
        pass_frame = np.zeros((900, 1600, 3), dtype=np.uint8)
        cv2.circle(pass_frame, (1584, 160), 6, (25, 65, 245), -1)  # BGR 红点
        pass_task._peek_latest_frame = lambda: pass_frame  # type: ignore[method-assign]
        pass_task.find_feature_in_roi = lambda *a, **kw: None  # type: ignore[method-assign]
        dot = pass_task._find_red_dot((0.85, 0.08, 1.0, 0.34))
        self.assertIsNotNone(dot)
        self.assertTrue(os.path.exists("assets/images/pass_3pass.png"))

    def test_live_20261126_091315_regressions(self) -> None:
        import os
        import re
        import cv2
        import numpy as np
        from yes_nk.scene.NikkeScene import NikkeROI
        from yes_nk.tasks.AdviseGiftTask import AdviseGiftTask
        from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
        from yes_nk.tasks.InterceptionTask import InterceptionTask
        from yes_nk.tasks.OutpostDefenseTask import OutpostDefenseTask
        from yes_nk.tasks.ShopTask import ShopTask

        # 1. ensure_in_lobby 在实机 ndarray 帧进入 note_leaving_step 时不因 cur_frame or frame 崩溃；
        #    ocr_in_roi 在真实 ok 执行器 (含 ocr_lib) 下自动将 str 转成 re.Pattern 启用子串匹配
        real_frame = np.full((900, 1600, 3), 180, dtype=np.uint8)
        recorded_matches: list[object] = []

        class _RealOcrExecutor:
            scene = None
            frame = real_frame
            feature_set = None
            ocr_po_translation = None
            paused = False
            config = {}
            device_manager = type("DM", (), {"supported_ratio": None})()
            method = type("M", (), {"width": 1600, "height": 900})()
            interaction = type("I", (), {"on_run": lambda _s: None})()

            @staticmethod
            def ocr_lib(_name="default"):
                return None

        t_real = BaseNikkeTask(executor=_RealOcrExecutor(), app=None)  # type: ignore[arg-type]
        t_real.config["返回大厅最大重试次数"] = 1
        t_real.capture_frame = lambda: real_frame  # type: ignore[method-assign]
        t_real.in_lobby = lambda *_a, **_kw: False  # type: ignore[method-assign]
        t_real.handle_common_popups = lambda *_a, **_kw: False  # type: ignore[method-assign]
        t_real.find_feature_in_roi = lambda *_a, **_kw: None  # type: ignore[method-assign]
        t_real.click_feature_or_ocr = lambda *_a, **_kw: False  # type: ignore[method-assign]
        t_real.click_ocr = lambda *_a, **_kw: False  # type: ignore[method-assign]
        t_real.send_key = lambda *_a, **_kw: None  # type: ignore[method-assign]
        t_real.click_relative = lambda *_a, **_kw: None  # type: ignore[method-assign]
        t_real._wait_step = lambda *_a, **_kw: None  # type: ignore[method-assign]
        t_real._timed_sleep = lambda *_a, **_kw: None  # type: ignore[method-assign]
        t_real.ocr = lambda **kw: recorded_matches.append(kw.get("match")) or []  # type: ignore[method-assign]
        t_real.ocr_in_roi((0.0, 0.0, 1.0, 1.0), match=["快速战斗", "点击任意处"], name="substr_test")
        self.assertTrue(
            isinstance(recorded_matches[0], list)
            and all(isinstance(p, re.Pattern) for p in recorded_matches[0])
        )
        self.assertIsNotNone(recorded_matches[0][0].search("每周快速战斗"))
        self.assertIsNotNone(recorded_matches[0][1].search("点击任意处进行下一步"))
        self.assertFalse(t_real.ensure_in_lobby())

        # 2. InterceptionTask：每周快速战斗亮起（橙色）时直接扫荡跳过战斗，灰暗时先常规首战
        orange_frame = np.full((900, 1600, 3), 200, dtype=np.uint8)
        orange_frame[748:792, 810:1040] = (60, 115, 238)  # 实测 00135 亮起橙色按钮 BGR
        grey_frame = np.full((900, 1600, 3), 200, dtype=np.uint8)
        grey_frame[748:792, 810:1040] = (95, 96, 102)  # 灰暗未解锁态 BGR
        btn_hit = _BoxHit("每周快速战斗", x=840, y=756, width=160, height=28)

        inter_lit = InterceptionTask()
        inter_lit._peek_latest_frame = lambda: orange_frame  # type: ignore[method-assign]
        self.assertTrue(inter_lit._is_quick_battle_lit(btn_hit))

        lit_state = {"page": "lobby", "quick_done": 0}

        def _lit_ocr(box, match, name):
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")] if lit_state["page"] == "lobby" else []
            if name == "interception_page_check":
                return [_BoxHit("异常拦截战")]
            if name == "interception_no_chance":
                return [_BoxHit("已超出进入次数")] if lit_state["quick_done"] >= 1 else []
            if name == "interception_quick":
                lit_state["quick_done"] += 1
                return [btn_hit]
            if name == "interception_quick_confirm":
                return [_BoxHit("确认")]
            if match and "点击任意处进行下一步" in match:
                return [_BoxHit("点击任意处进行下一步")]
            return []

        events_lit = self._wire_mock_task(
            inter_lit,
            _lit_ocr,
            lambda feat, *_a, **_kw: (
                (lit_state.__setitem__("page", "ark") or _BoxHit(feat)) if feat == "lobby_ark_icon"
                else (lit_state.__setitem__("page", "inter") or _BoxHit(feat)) if feat == "ark_interception_entry"
                else None
            ),
        )
        inter_lit._peek_latest_frame = lambda: orange_frame  # type: ignore[method-assign]
        inter_lit._select_mode_and_enter_boss = lambda: None  # type: ignore[method-assign]
        inter_lit.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(inter_lit.run())
        self.assertIn("click:每周快速战斗", events_lit)
        self.assertNotIn("click:进入战斗", events_lit)

        inter_unlit = InterceptionTask()
        inter_unlit._peek_latest_frame = lambda: grey_frame  # type: ignore[method-assign]
        self.assertFalse(inter_unlit._is_quick_battle_lit(btn_hit))
        unlit_state = {"page": "lobby", "battled": False, "quick_done": 0}

        def _unlit_ocr(box, match, name):
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")] if unlit_state["page"] == "lobby" else []
            if name == "interception_page_check":
                return [_BoxHit("异常拦截战")]
            if name == "interception_no_chance":
                return [_BoxHit("已超出进入次数")] if unlit_state["quick_done"] >= 1 else []
            if name == "interception_quick":
                if not unlit_state["battled"]:
                    return [btn_hit]
                unlit_state["quick_done"] += 1
                inter_unlit._peek_latest_frame = lambda: orange_frame  # type: ignore[method-assign]
                return [btn_hit]
            if name == "interception_battle":
                unlit_state["battled"] = True
                return [_BoxHit("进入战斗")]
            if match and "点击任意处进行下一步" in match:
                return [_BoxHit("点击任意处进行下一步")]
            return []

        events_unlit = self._wire_mock_task(
            inter_unlit,
            _unlit_ocr,
            lambda feat, *_a, **_kw: (
                (unlit_state.__setitem__("page", "ark") or _BoxHit(feat)) if feat == "lobby_ark_icon"
                else (unlit_state.__setitem__("page", "inter") or _BoxHit(feat)) if feat == "ark_interception_entry"
                else None
            ),
        )
        inter_unlit._peek_latest_frame = lambda: grey_frame  # type: ignore[method-assign]
        inter_unlit._select_mode_and_enter_boss = lambda: None  # type: ignore[method-assign]
        inter_unlit._wait_battle_finish = lambda *_a, **_kw: True  # type: ignore[method-assign]
        inter_unlit.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(inter_unlit.run())
        self.assertIn("click:进入战斗", events_unlit)
        self.assertNotIn("click:每周快速战斗", events_unlit[:events_unlit.index("click:进入战斗")])

        # 实帧 00135 若存在时直接校验其橙色按钮像素判定为 True
        real_135_path = "screenshots/recorded_frames/20261126-091315/00135_1600x900.png"
        if os.path.exists(real_135_path):
            img135 = cv2.imread(real_135_path)
            inter_img = InterceptionTask()
            inter_img._peek_latest_frame = lambda: img135  # type: ignore[method-assign]
            self.assertTrue(
                inter_img._is_quick_battle_lit(
                    _BoxHit("每周快速战斗", x=840, y=755, width=165, height=30)
                )
            )

        # 3. ShopTask：剥离“免费珠宝不足时，自动扣除付费珠宝。”放行 0 钻商品 + 拦截 90 钻收费弹窗
        self.assertGreaterEqual(NikkeROI.SHOP_SHELF_SLOTS[0][1], 0.48)
        shop = ShopTask()
        shop_mode = {"cost": "消耗资金 0 100% 持有资金 249766"}

        def _shop_dialog_ocr(box, match, name):
            if name == "shop_insufficient_check":
                return [_BoxHit("免费珠宝不足时，自动扣除付费珠宝。")]
            if name == "shop_dialog_safety":
                return [_BoxHit("使用珠宝招募或购买道具时，优先扣除免费珠宝。免费珠宝不足时，自动扣除付费珠宝。")]
            if name == "shop_cost_pill_safety":
                return [_BoxHit(shop_mode["cost"])]
            if name in ("shop_refresh_dialog_check", "shop_free_refresh_check"):
                return [_BoxHit("优先扣除免费珠宝。确认")]
            if name == "shop_refresh_cost_check":
                return [_BoxHit("消耗资金 100 持有资金 249766")]
            if name == "shop_claim_popup":
                return [_BoxHit("点击领取奖励")]
            return []

        events_shop = self._wire_mock_task(
            shop,
            _shop_dialog_ocr,
            lambda feat, *_a, **_kw: _BoxHit(feat) if feat == "shop_0zuanpay_btn" else None,
        )
        ok_free, insufficient_free = shop._complete_dialog_purchase(
            "购买信用点0钻",
            prefer_zero_diamond_btn=True,
        )
        self.assertTrue(ok_free)
        self.assertFalse(insufficient_free)
        self.assertIn("click:shop_0zuanpay_btn", events_shop)

        shop_mode["cost"] = "消耗资金 90 持有资金 249766"
        ok_paid, _ins_paid = shop._complete_dialog_purchase(
            "误点90钻商品",
            prefer_zero_diamond_btn=True,
        )
        self.assertFalse(ok_paid)

        shop._try_free_refresh_basic_shop_events = []
        self.assertFalse(shop._try_free_refresh_basic_shop())  # “优先扣除免费珠宝”+消耗100 绝不能触发刷新

        # 4. OutpostDefenseTask：(每日首次免费，战斗经验值除外) 正常歼灭 + 耗钻免责声明“免费珠宝”拦截取消
        op = OutpostDefenseTask()
        op_state = {"mode": "free", "confirmed": False, "cancelled": False}

        def _op_ocr(box, match, name):
            if name == "outpost_wipe_out_ocr":
                return [_BoxHit("一举歼灭")]
            if name == "wipe_out_dialog_check":
                return [_BoxHit("进行歼灭")]
            if name == "wipe_out_diamond_cost_check":
                return [_BoxHit("是否消耗珠宝，优先扣除免费珠宝。")] if op_state["mode"] == "paid" else []
            if name == "wipe_out_free_check":
                return (
                    [_BoxHit("(每日首次免费，战斗经验值除外)")]
                    if op_state["mode"] == "free"
                    else [_BoxHit("是否消耗珠宝。免费珠宝不足时，自动扣除付费珠宝。")]
                )
            if name == "wipe_out_confirm":
                op_state["confirmed"] = True
                return [_BoxHit("进行歼灭")]
            if name == "wipe_out_cancel_non_free":
                op_state["cancelled"] = True
                return [_BoxHit("取消")]
            return []

        op.config["使用钻石一举歼灭"] = False
        self._wire_mock_task(op, _op_ocr)
        op.ensure_in_lobby = lambda: True  # type: ignore[method-assign]
        op.enter_page = lambda *_a, **_kw: True  # type: ignore[method-assign]
        op.back_to_lobby = lambda: True  # type: ignore[method-assign]
        op.has_ocr = lambda box, kw, name="": name == "outpost_no_time_reward" or (op_state["mode"] == "paid" and name == "wipe_out_diamond_cost_check")  # type: ignore[method-assign]
        op._open_wipe_out_dialog = lambda: True  # type: ignore[method-assign]
        op._claim_wipe_out_reward = lambda: None  # type: ignore[method-assign]
        self.assertTrue(op.run())
        self.assertTrue(op_state["confirmed"])

        op_state["mode"] = "paid"
        op_state["confirmed"] = False
        self.assertTrue(op.run())
        self.assertFalse(op_state["confirmed"])
        self.assertTrue(op_state["cancelled"])

        # 5. AdviseGiftTask：详情页检测到 0/10 后立即跳过并不再继续点后续收藏妮姬
        adv = AdviseGiftTask()
        adv_state = {"page": "lobby", "fav_clicks": 0}

        def _adv_ocr(box, match, name):
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")] if adv_state["page"] == "lobby" else []
            if name == "nikke_page_check":
                return [_BoxHit("咨询")]
            if name == "nikke_advise_entry":
                adv_state["page"] = "advise"
                return [_BoxHit("咨询")]
            if name in ("advise_list_header", "advise_list_header_check", "advise_batch_btn", "advise_batch_btn_check", "advise_batch_entry", "advise_batch_dialog_btn"):
                return [_BoxHit("批量咨询")]
            if name == "advise_batch_confirm_fallback":
                return [_BoxHit("确认")]
            if name == "advise_quota_settled_peek":
                return [_BoxHit("咨询次数 10/10")]  # 模拟批量结果延迟、先见 10/10
            if name == "advise_quota_bar_check":
                return [_BoxHit("咨询次数 10/10")]
            if name == "char_base_check":
                return [_BoxHit("咨询")]
            if name == "advise_detail_quota_check":
                return [_BoxHit("咨询次数 0/10")]
            if name in ("adv_nav_back", "nav_back_btn") or (match and "返回" in match):
                return [_BoxHit("返回")]
            return []

        events_adv = self._wire_mock_task(
            adv,
            _adv_ocr,
            lambda feat, *_a, **_kw: (
                (adv_state.__setitem__("page", "nikke") or _BoxHit(feat)) if feat == "lobby_nikke_nav"
                else _BoxHit(feat) if feat in ("advise_confirm_batch", "nav_back_btn")
                else None
            ),
        )
        adv.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(adv.run())
        self.assertNotIn("click:advise_favorite_nikke_2", events_adv)
        self.assertNotIn("click:advise_favorite_nikke_3", events_adv)

    def test_live_20261126_101657_regressions(self) -> None:
        import os
        import cv2
        import numpy as np
        from yes_nk.scene.NikkeScene import NikkeROI
        from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
        from yes_nk.tasks.InterceptionTask import InterceptionTask
        from yes_nk.tasks.PassRewardTask import PassRewardTask
        from yes_nk.tasks.ShopTask import SHOP_DIALOG_BUY_ROI, ShopTask
        from yes_nk.tasks.SimulationRoomTask import SimulationRoomTask

        # 1. ShopTask:
        #    (a) POPUP_CENTER_DIALOG 中的“可以购买常用的物品。”不能被误判为已打开购买弹窗
        shop = ShopTask()
        self._wire_mock_task(
            shop,
            lambda box, match, name: (
                [_BoxHit("可以购买常用的物品。")]
                if box == NikkeROI.POPUP_CENTER_DIALOG
                else []
            ),
        )
        self.assertFalse(shop._buy_dialog_visible("shop_buy_dialog_check", allow_zero_btn=True))

        #    (b) find_feature_in_roi 在模板大于检索 ROI 或引发 matchTemplate size 异常时安全返回 None 不崩溃
        small_feat = type("Feat", (), {"mat": np.zeros((65, 65, 3), dtype=np.uint8)})()
        guard_exec = type(
            "GuardExec",
            (),
            {
                "scene": None,
                "frame": np.zeros((900, 1600, 3), dtype=np.uint8),
                "ocr_po_translation": None,
                "paused": False,
                "config": {},
                "device_manager": type("DM", (), {"supported_ratio": None})(),
                "method": type("M", (), {"width": 1600, "height": 900})(),
                "interaction": type("I", (), {"on_run": lambda _s: None})(),
                "feature_set": type(
                    "FS",
                    (),
                    {"width": 1600, "feature_exists": lambda _s, _n: True, "feature_dict": {"shop_diamond_icon": small_feat}},
                )(),
            },
        )()
        t_guard = BaseNikkeTask(executor=guard_exec, app=None)  # type: ignore[arg-type]
        t_guard.find_one = lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should pre-skip oversized template"))  # type: ignore[method-assign]
        self.assertIsNone(t_guard.find_feature_in_roi("shop_diamond_icon", box=SHOP_DIALOG_BUY_ROI))

        t_cv_err = BaseNikkeTask()
        t_cv_err.find_one = lambda *_a, **_kw: (_ for _ in ()).throw(cv2.error("(-215:Assertion failed) _img.size.height <= _templ.size.height in function 'cv::matchTemplate'"))  # type: ignore[method-assign]
        self.assertIsNone(t_cv_err.find_feature_in_roi("shop_diamond_icon", box=SHOP_DIALOG_BUY_ROI))

        # 2. InterceptionTask：见“剩余拦截次数 0/3”或灰暗“进入战斗”时干净结束，绝不超时失败
        inter_zero = InterceptionTask()
        events_zero = self._wire_mock_task(
            inter_zero,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav"
                else [_BoxHit("异常拦截战")] if name == "interception_page_check"
                else [_BoxHit("剩余拦截次数0/3"), _BoxHit("进入战斗")] if name == "interception_no_chance"
                else [_BoxHit("进入战斗")] if name == "interception_battle"
                else []
            ),
            lambda feat, *_a, **_kw: _BoxHit(feat) if feat in ("lobby_ark_icon", "ark_interception_entry") else None,
        )
        inter_zero._select_mode_and_enter_boss = lambda: None  # type: ignore[method-assign]
        inter_zero.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(inter_zero.run())
        self.assertNotIn("click:进入战斗", events_zero)

        #    实帧 00116（1/3 亮起）vs 00120（0/3 灰暗）校验 _is_button_lit / _is_quick_battle_lit
        f116 = "screenshots/recorded_frames/20261126-101657/00116_1600x900.png"
        f120 = "screenshots/recorded_frames/20261126-101657/00120_1600x900.png"
        if os.path.exists(f116) and os.path.exists(f120):
            img116 = cv2.imread(f116)
            img120 = cv2.imread(f120)
            quick_hit = _BoxHit("每周快速战斗", x=885, y=751, width=99, height=22)
            battle_hit = _BoxHit("进入战斗", x=881, y=812, width=86, height=26)
            probe = InterceptionTask()
            self.assertTrue(probe._is_quick_battle_lit(quick_hit, frame=img116))
            self.assertTrue(probe._is_button_lit(battle_hit, frame=img116))
            self.assertFalse(probe._is_quick_battle_lit(quick_hit, frame=img120))
            self.assertFalse(probe._is_button_lit(battle_hit, frame=img120))

        # 3. SimulationRoomTask：进入时遇 > CMOS RESET / 超频新赛季弹窗先确认再开始模拟
        sim = SimulationRoomTask()
        sim_state = {"page": "lobby", "cmos_cleared": False, "sim_done": False}
        events_sim = self._wire_mock_task(
            sim,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and sim_state["page"] == "lobby"
                else [_BoxHit("> CMOS RESET"), _BoxHit("模拟室超频新赛季已开始。")] if name == "sim_cmos_reset_check" and not sim_state["cmos_cleared"]
                else (sim_state.__setitem__("cmos_cleared", True) or [_BoxHit("确认")]) if name == "sim_cmos_reset_confirm" and not sim_state["cmos_cleared"]
                else [_BoxHit("开始模拟")] if name in ("sim_room_entry_check", "sim_start_btn") and sim_state["cmos_cleared"]
                else [_BoxHit("快速模拟")] if name in ("sim_quick_check", "sim_quick_click") and sim_state["cmos_cleared"]
                else [_BoxHit("不再显示")] if name == "sim_had_done"
                else []
            ),
            lambda feat, *_a, **_kw: (
                (sim_state.__setitem__("page", "ark") or _BoxHit(feat)) if feat == "lobby_ark_icon"
                else (sim_state.__setitem__("page", "sim") or _BoxHit(feat)) if feat == "ark_sim_room_entry"
                else _BoxHit(feat) if feat in ("simroom_5c", "simroom_exit")
                else None
            ),
        )
        sim.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(sim.run())
        self.assertIn("click:确认", events_sim)
        self.assertIn("click:开始模拟", events_sim)
        self.assertIn("click:快速模拟", events_sim)

        # 4. BaseNikkeTask._dismiss_pass_recommend_popup 在激活 PASS 弹窗含“奖励/任务”双页签时不误关；
        #    PassRewardTask 领完第 1 个通行证退回大厅抽屉收起后，能自动重新展开 pass_3pass 再领第 2 个
        modal_guard = BaseNikkeTask()
        events_guard = self._wire_mock_task(
            modal_guard,
            lambda box, match, name: (
                [_BoxHit("购买PASS")] if name == "pass_recommend_popup"
                else [_BoxHit("奖励"), _BoxHit("任务")] if name == "pass_modal_tabs_guard"
                else []
            ),
        )
        self.assertFalse(modal_guard._dismiss_pass_recommend_popup())
        self.assertEqual(events_guard, [])

        p3 = PassRewardTask()
        p3_state = {"expanded": False, "in_pass": False, "pass_idx": 0}
        events_p3 = self._wire_mock_task(
            p3,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and not p3_state["in_pass"]
                else [_BoxHit("任务"), _BoxHit("奖励")] if name == "pass_page_check" and p3_state["in_pass"]
                else [_BoxHit(match[0])] if match and p3_state["in_pass"]
                else []
            ),
            lambda feat, *_a, **_kw: (
                _BoxHit(feat) if feat == "pass_3pass"
                else _BoxHit(feat) if feat == "pass_3passopen" and p3_state["expanded"]
                else (
                    _BoxHit(feat, x=1583, y=162 + 80 * p3_state["pass_idx"], width=10, height=10)
                    if feat == "ui_red_dot2" and p3_state["expanded"] and p3_state["pass_idx"] < 2
                    else None
                )
            ),
        )
        orig_p3_click = p3.click_box

        def _p3_click(b, *a, **kw):
            orig_p3_click(b, *a, **kw)
            if getattr(b, "name", "") == "pass_3pass":
                p3_state["expanded"] = True

        p3.click_box = _p3_click  # type: ignore[method-assign]
        p3.click_relative = lambda x, y, *a, **kw: (
            events_p3.append(f"rel:{x:.3f},{y:.3f}") or p3_state.__setitem__("in_pass", True)
        )  # type: ignore[method-assign]

        def _p3_close():
            p3_state["in_pass"] = False
            p3_state["expanded"] = False  # 模拟实机关闭 PASS 后 3pass 抽屉自动收起
            p3_state["pass_idx"] += 1

        p3._close_pass_modal = _p3_close  # type: ignore[method-assign]
        p3.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(p3.run())
        self.assertGreaterEqual(events_p3.count("click:pass_3pass"), 2)
        self.assertEqual(len({e for e in events_p3 if e.startswith("rel:")}), 2)
        self.assertEqual(events_p3.count("click:全部领取"), 4)

    def test_live_20261130_101619_regressions(self) -> None:
        import os
        import cv2
        import numpy as np
        from yes_nk.scene.NikkeScene import NikkeROI
        from yes_nk.tasks.AdviseGiftTask import AdviseGiftTask
        from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
        from yes_nk.tasks.CashShopFreeTask import CashShopFreeTask
        from yes_nk.tasks.InterceptionTask import InterceptionTask
        from yes_nk.tasks.OutpostDefenseTask import OutpostDefenseTask
        from yes_nk.tasks.PassRewardTask import PassRewardTask
        from yes_nk.utils.wait_limits import is_loading_splash

        # 1. is_loading_splash 识别白/浅灰/黑 logo 过场（00046/00062/00197）且不误伤正文与合成纯色帧
        self.assertFalse(is_loading_splash(_solid_frame(0)))
        self.assertFalse(is_loading_splash(_solid_frame(120)))
        splash_mock = np.full((900, 1600, 3), 238, dtype=np.uint8)
        splash_mock[420:480, 720:880] = (90, 90, 90)
        self.assertTrue(is_loading_splash(splash_mock))
        for p, expected in (
            ("screenshots/recorded_frames/20261130-101619/00046_1600x900.png", True),
            ("screenshots/recorded_frames/20261130-101619/00062_1600x900.png", True),
            ("screenshots/recorded_frames/20261130-101619/00197_1600x900.png", True),
            ("screenshots/recorded_frames/20261130-101619/00047_1600x900.png", False),
            ("screenshots/recorded_frames/20261130-101619/00090_1600x900.png", False),
        ):
            if os.path.exists(p):
                self.assertEqual(is_loading_splash(cv2.imread(p)), expected, msg=p)

        # 2. CashShopFreeTask & AdviseGiftTask：过场白屏 / 咨询列表 7s 延迟加载下不会提前 3s 放弃
        cash = CashShopFreeTask()
        cash_ticks = {"n": 0, "done": False}
        splash_fr = splash_mock

        def _cash_cap():
            cash_ticks["n"] += 1
            return splash_fr if cash_ticks["n"] <= 14 else np.full((108, 192, 3), 200, dtype=np.uint8)

        events_cash = self._wire_mock_task(
            cash,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and cash_ticks["n"] == 0
                else [_BoxHit("付费商店")] if name == "payshop_title_check" and cash_ticks["n"] >= 14
                else [_BoxHit("每日")] if match and "每日" in match
                else [_BoxHit("免费")] if name == "cash_shop_每日" and not cash_ticks["done"]
                else (cash_ticks.__setitem__("done", True) or [_BoxHit("点击领取奖励")]) if name == "payshop_claim_confirm"
                else []
            ),
            lambda feat, *_a, **_kw: _BoxHit(feat) if feat in ("lobby_cash_shop_icon", "payshop_basicpack") else None,
        )
        cash.capture_frame = _cash_cap  # type: ignore[method-assign]
        cash.watch_frame = lambda fr=None, **_kw: fr  # type: ignore[method-assign]
        cash.is_loading_screen = lambda fr=None: fr is splash_fr  # type: ignore[method-assign]
        cash.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(cash.run())
        self.assertIn("click:免费", events_cash)

        adv = AdviseGiftTask()
        adv_state = {"page": "lobby", "polls": 0}

        def _adv_ocr(box, match, name):
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")] if adv_state["page"] == "lobby" else []
            if name == "nikke_page_check":
                if adv_state["page"] == "nikke":
                    adv_state["polls"] += 1
                    if adv_state["polls"] >= 18:
                        adv_state["page"] = "advise"
                        return []
                    return [_BoxHit("咨询")]
                return []
            if name == "nikke_advise_entry":
                return [_BoxHit("咨询")]
            if name in ("advise_list_header", "advise_list_header_check", "advise_batch_btn", "advise_batch_btn_check", "advise_batch_entry"):
                return [_BoxHit("批量咨询")] if adv_state["page"] == "advise" else []
            if name == "advise_quota_bar_check":
                return [_BoxHit("咨询次数 0/10")]
            return []

        self._wire_mock_task(
            adv,
            _adv_ocr,
            lambda feat, *_a, **_kw: (adv_state.__setitem__("page", "nikke") or _BoxHit(feat)) if feat == "lobby_nikke_nav" else None,
        )
        adv.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(adv.run())

        # 3. InterceptionTask：周一口头首战后经过 LOADING 黑屏回到拦截菜单，继续用每周快速战斗扫完 2/3 & 3/3
        inter = InterceptionTask()
        inter_state = {"phase": "battle", "wait_polls": 0, "done": 0, "quick_cnt": 0}
        dark_fr = _solid_frame(12)
        menu_fr = np.full((900, 1600, 3), 180, dtype=np.uint8)
        menu_fr[748:792, 810:1040] = (60, 115, 238)

        def _inter_cap():
            if inter_state["phase"] == "loading_after_battle":
                inter_state["wait_polls"] += 1
                if inter_state["wait_polls"] < 3:
                    return dark_fr
                inter_state["phase"] = "menu_lit"
                return menu_fr
            return menu_fr

        events_inter = self._wire_mock_task(
            inter,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and inter_state["done"] == 0 and inter_state["phase"] == "battle"
                else [_BoxHit("异常拦截战")] if name == "interception_page_check"
                else [_BoxHit("剩余拦截次数0/3")] if name == "interception_no_chance" and inter_state["quick_cnt"] >= 2
                else [_BoxHit("每周快速战斗", x=840, y=756, width=160, height=28)]
                if name == "interception_quick" and inter_state["phase"] == "menu_lit" and inter_state["quick_cnt"] < 2
                else [_BoxHit("进入战斗")] if name == "interception_battle" and inter_state["phase"] == "battle"
                else [_BoxHit("点击任意处进行下一步")] if match and "点击任意处进行下一步" in match
                else []
            ),
            lambda feat, *_a, **_kw: _BoxHit(feat) if feat in ("lobby_ark_icon", "ark_interception_entry") else None,
            frame=menu_fr,
        )
        inter.capture_frame = _inter_cap  # type: ignore[method-assign]
        inter._peek_latest_frame = _inter_cap  # type: ignore[method-assign]
        inter.watch_frame = lambda fr=None, **_kw: fr  # type: ignore[method-assign]
        inter._select_mode_and_enter_boss = lambda: None  # type: ignore[method-assign]
        inter._wait_battle_finish = lambda *_a, **_kw: (inter_state.__setitem__("phase", "loading_after_battle") or True)  # type: ignore[method-assign]
        orig_inter_click = inter.click_box

        def _inter_click(b, *a, **kw):
            orig_inter_click(b, *a, **kw)
            if getattr(b, "name", "") == "每周快速战斗":
                inter_state["quick_cnt"] += 1

        inter.click_box = _inter_click  # type: ignore[method-assign]
        inter.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(inter.run())
        self.assertEqual(events_inter.count("click:进入战斗"), 1)
        self.assertEqual(events_inter.count("click:每周快速战斗"), 2)

        # 4. OutpostDefenseTask：领奖后叠加“指挥官升级 / 点击领取奖励”弹窗时能连领恢复后继续执行一举歼灭
        op = OutpostDefenseTask()
        op_state = {"in_outpost": False, "reward_opened": False, "claims_left": 2, "wiped": False}
        nonempty_fr = _solid_frame(180)

        def _op_ocr(box, match, name):
            if name == "lobby_nav":
                return [] if op_state["in_outpost"] else [_BoxHit("大厅"), _BoxHit("妮姬")]
            if name == "lobby_outpost_defense_btn":
                op_state["in_outpost"] = True
                return [_BoxHit("前哨防御")]
            if name in ("outpost_defense_check", "outpost_wipe_precheck"):
                return [_BoxHit("获得奖励"), _BoxHit("一举歼灭")] if op_state["in_outpost"] else []
            if match and "获得奖励" in match and not op_state["reward_opened"]:
                op_state["reward_opened"] = True
                return [_BoxHit("获得奖励")]
            if name == "outpost_claim_reward_popup" and op_state["claims_left"] > 0:
                op_state["claims_left"] -= 1
                return [_BoxHit("点击领取奖励")]
            if name == "outpost_dialog_still_open":
                return [_BoxHit("获得奖励"), _BoxHit("一举歼灭")] if op_state["claims_left"] == 0 else []
            return []

        self._wire_mock_task(
            op,
            _op_ocr,
            lambda feat, *_a, **_kw: (
                (op_state.__setitem__("in_outpost", True) or _BoxHit(feat))
                if feat == "lobby_outpost_defense_btn"
                else None
            ),
            frame=nonempty_fr,
        )
        op._open_wipe_out_dialog = lambda: (op_state.__setitem__("wiped", True) or True)  # type: ignore[method-assign]
        op._has_diamond_wipe_cost = lambda: True  # type: ignore[method-assign]
        op.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(op.run())
        self.assertEqual(op_state["claims_left"], 0)
        self.assertTrue(op_state["wiped"])

        # 5. PassRewardTask._try_ocr_pass_fallback 若页面刚打开通行证则直接领取，不再点背景大厅关闭
        pass_fb = PassRewardTask()
        events_fb = self._wire_mock_task(
            pass_fb,
            lambda box, match, name: (
                [_BoxHit("奖励"), _BoxHit("任务")] if name == "pass_page_check"
                else [_BoxHit(match[0])] if match
                else []
            ),
        )
        pass_fb._close_pass_modal = lambda: events_fb.append("closed_modal")  # type: ignore[method-assign]
        self.assertEqual(pass_fb._try_ocr_pass_fallback(), 1)
        self.assertIn("click:全部领取", events_fb)
        self.assertIn("closed_modal", events_fb)

    def test_live_20261130_223633_regressions(self) -> None:
        import os
        import cv2
        import numpy as np
        from yes_nk.scene.NikkeScene import NikkeROI
        from yes_nk.tasks.AdviseGiftTask import AdviseGiftTask
        from yes_nk.tasks.AutoLoginTask import AutoLoginTask
        from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
        from yes_nk.tasks.CashShopFreeTask import CashShopFreeTask
        from yes_nk.tasks.DailyMissionTask import DailyMissionTask
        from yes_nk.tasks.DispatchTask import DISPATCH_CONFIRM_BTN_ROI, DispatchTask
        from yes_nk.tasks.PassRewardTask import PASS_3PASS_DOTS_ROI, PassRewardTask
        from yes_nk.tasks.SimulationRoomTask import SimulationRoomTask

        # 1. DispatchTask：确认按钮锁定底部蓝按钮 ROI，不误点列表行表头静态“派遣”
        self.assertGreaterEqual(DISPATCH_CONFIRM_BTN_ROI[1], 0.78)
        dispatch = DispatchTask()
        clicked_boxes: list[_BoxHit] = []
        disp_state = {"in_page": False, "confirm_open": False, "has_bottom_btn": True}

        def _disp_ocr(box, match, name):
            if name == "lobby_nav":
                return [] if disp_state["in_page"] else [_BoxHit("大厅"), _BoxHit("妮姬")]
            if name == "dispatch_header_check":
                return [_BoxHit("派遣公告栏")] if disp_state["in_page"] else []
            if name == "dispatch_claim_all_btn":
                return []
            if match and "全部派遣" in match:
                disp_state["confirm_open"] = True
                return [_BoxHit("全部派遣", x=777, y=745, width=68, height=21)]
            if name == "dispatch_confirm" and disp_state["confirm_open"]:
                # DISPATCH_CONFIRM_BTN_ROI 内只有底部确认按钮；若不存在则不应落到表头“派遣”
                return (
                    [_BoxHit("派遣", x=865, y=750, width=70, height=24)]
                    if disp_state["has_bottom_btn"]
                    else []
                )
            if name == "dispatch_confirm_fallback" and disp_state["confirm_open"]:
                # POPUP_CENTER_DIALOG 仅有行表头“派遣”，无“确认”
                return []
            return []

        self._wire_mock_task(
            dispatch,
            _disp_ocr,
            lambda feat, *_a, **_kw: (
                (disp_state.__setitem__("in_page", True) or _BoxHit(feat))
                if feat == "outpost_bulletin_icon"
                else None
            ),
        )
        orig_disp_click = dispatch.click_box

        def _record_disp_click(b, *a, **kw):
            clicked_boxes.append(b)
            orig_disp_click(b, *a, **kw)

        dispatch.click_box = _record_disp_click  # type: ignore[method-assign]
        dispatch.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(dispatch.run())
        confirm_clicks = [b for b in clicked_boxes if getattr(b, "name", "") == "派遣"]
        self.assertEqual(len(confirm_clicks), 1)
        self.assertGreater(confirm_clicks[0].y, 700)

        # 若底部按钮未命中且弹窗只有静态表头“派遣”，禁止误点表头
        clicked_boxes.clear()
        disp_state.update({"in_page": False, "confirm_open": False, "has_bottom_btn": False})
        self.assertTrue(dispatch.run())
        self.assertFalse(any(getattr(b, "name", "") == "派遣" for b in clicked_boxes))

        # 2. DailyMissionTask：领完积分后若底部“全部领取”仍为蓝亮态，自动补领 80P/100P 与 20P 活跃度宝箱
        lit_frame = np.full((900, 1600, 3), 240, dtype=np.uint8)
        lit_frame[790:826, 885:1020] = (255, 185, 36)  # 实测 00162/00164 亮起蓝按钮 BGR
        grey_frame = np.full((900, 1600, 3), 240, dtype=np.uint8)
        grey_frame[790:826, 885:1020] = (120, 120, 120)

        mission = DailyMissionTask()
        mission.config["顺带领取反叛之路奖励"] = False
        ms_state = {"page": "lobby", "daily_claims": 0, "weekly_claims": 0}

        def _ms_frame():
            if ms_state["page"] == "mission":
                return lit_frame if ms_state["daily_claims"] < 2 else grey_frame
            if ms_state["page"] == "weekly":
                return lit_frame if ms_state["weekly_claims"] < 2 else grey_frame
            return lit_frame

        def _ms_ocr(box, match, name):
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")] if ms_state["page"] == "lobby" else []
            if name == "mission_tabs_check":
                return [_BoxHit("每日任务")] if ms_state["page"] == "mission" else []
            if match and "每周任务" in match:
                ms_state["page"] = "weekly"
                return [_BoxHit("每周任务")]
            if match and "全部领取" in match:
                return [_BoxHit("全部领取")]
            return []

        events_ms = self._wire_mock_task(
            mission,
            _ms_ocr,
            lambda feat, *_a, **_kw: (
                (ms_state.__setitem__("page", "mission") or _BoxHit(feat))
                if feat == "lobby_mission_icon"
                else None
            ),
            frame=lit_frame,
        )
        mission.capture_frame = _ms_frame  # type: ignore[method-assign]
        mission._peek_latest_frame = _ms_frame  # type: ignore[method-assign]
        mission.watch_frame = lambda fr=None, **_kw: fr  # type: ignore[method-assign]
        orig_ms_click = mission.click_box

        def _ms_click(b, *a, **kw):
            orig_ms_click(b, *a, **kw)
            if getattr(b, "name", "") == "全部领取":
                if ms_state["page"] == "mission":
                    ms_state["daily_claims"] += 1
                elif ms_state["page"] == "weekly":
                    ms_state["weekly_claims"] += 1

        mission.click_box = _ms_click  # type: ignore[method-assign]
        mission.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(mission.run())
        self.assertEqual(ms_state["daily_claims"], 2)
        self.assertEqual(ms_state["weekly_claims"], 2)
        self.assertEqual(events_ms.count("click:全部领取"), 4)

        for p, expected_lit in (
            ("screenshots/recorded_frames/20261130-223633/00159_1600x900.png", True),
            ("screenshots/recorded_frames/20261130-223633/00162_1600x900.png", True),
            ("screenshots/recorded_frames/20261130-223633/00164_1600x900.png", True),
        ):
            if os.path.exists(p):
                real_im = cv2.imread(p)
                mission._peek_latest_frame = lambda f=real_im: f  # type: ignore[method-assign]
                self.assertEqual(mission._is_mission_claim_all_lit(), expected_lit, msg=p)

        # 3. PassRewardTask：3pass 重排后新通行证滑入同一坐标 (1583, 323) 时仍能全部领完，同横幅不死循环
        def _make_pass_frame(slots: list[tuple[int, tuple[int, int, int], bool]]) -> np.ndarray:
            fr = np.full((900, 1600, 3), 180, dtype=np.uint8)
            for idx_s, (y_dot, color_bgr, has_dot) in enumerate(slots):
                y_top = y_dot
                # 在横幅区绘制独特纹理，确保不同通行证 MAE >> 13
                fr[y_top : y_top + 56, 1420:1588] = color_bgr
                fr[y_top + 8 : y_top + 46, 1435 + idx_s * 18 : 1480 + idx_s * 18] = (240, 240, 240)
                if has_dot:
                    cv2.circle(fr, (1587, y_dot + 4), 5, (25, 65, 245), -1)
            return fr

        banner_a = (180, 45, 45)
        banner_b = (45, 195, 70)
        banner_c = (45, 75, 225)
        p3_frames = [
            _make_pass_frame([(162, banner_a, True), (242, banner_b, True), (323, banner_c, True)]),
            # 领完 A 后重排：C 仍在 162，B 滑到 323（同坐标）
            _make_pass_frame([(162, banner_c, True), (323, banner_b, True)]),
            # 领完 C 后，B 仍在 323
            _make_pass_frame([(323, banner_b, True)]),
            # 若 B 的付费红点未消，仍停留 323
            _make_pass_frame([(323, banner_b, True)]),
        ]

        p3 = PassRewardTask()
        p3_state = {"step": 0, "in_pass": False}
        events_p3 = self._wire_mock_task(
            p3,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and not p3_state["in_pass"]
                else [_BoxHit("任务"), _BoxHit("奖励")] if name == "pass_page_check" and p3_state["in_pass"]
                else [_BoxHit(match[0])] if match and p3_state["in_pass"]
                else []
            ),
            lambda feat, *_a, **_kw: (
                _BoxHit(feat) if feat in ("pass_3pass", "pass_3passopen") else None
            ),
        )
        p3.capture_frame = lambda: p3_frames[min(p3_state["step"], len(p3_frames) - 1)]  # type: ignore[method-assign]
        p3._peek_latest_frame = p3.capture_frame  # type: ignore[method-assign]
        p3.click_relative = lambda x, y, *a, **kw: (
            events_p3.append(f"rel:{x:.3f},{y:.3f}") or p3_state.__setitem__("in_pass", True)
        )  # type: ignore[method-assign]

        def _p3_close():
            p3_state["in_pass"] = False
            p3_state["step"] += 1

        p3._close_pass_modal = _p3_close  # type: ignore[method-assign]
        p3.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(p3.run())
        self.assertEqual(events_p3.count("click:全部领取"), 6)

        if os.path.exists("screenshots/recorded_frames/20261130-223633/00168_1600x900.png") and os.path.exists(
            "screenshots/recorded_frames/20261130-223633/00180_1600x900.png"
        ):
            im168 = cv2.imread("screenshots/recorded_frames/20261130-223633/00168_1600x900.png")
            im180 = cv2.imread("screenshots/recorded_frames/20261130-223633/00180_1600x900.png")
            probe_p = PassRewardTask()
            probe_p.find_feature_in_roi = lambda *a, **kw: None  # type: ignore[method-assign]
            probe_p._peek_latest_frame = lambda: im168  # type: ignore[method-assign]
            dots168 = probe_p._find_all_red_dots(PASS_3PASS_DOTS_ROI)
            self.assertEqual(len(dots168), 3)
            probe_p._peek_latest_frame = lambda: im180  # type: ignore[method-assign]
            dots180 = probe_p._find_all_red_dots(PASS_3PASS_DOTS_ROI)
            self.assertEqual(len(dots180), 2)
            sig168_s23 = probe_p._banner_signature(im168, dots168[0])
            sig168_s24 = probe_p._banner_signature(im168, dots168[1])
            sig168_flw = probe_p._banner_signature(im168, dots168[2])
            sig180_top = probe_p._banner_signature(im180, dots180[0])
            sig180_bot = probe_p._banner_signature(im180, dots180[1])
            self.assertTrue(probe_p._banner_seen(sig180_bot, [sig168_s23]))
            self.assertTrue(probe_p._banner_seen(sig180_top, [sig168_s24]))
            self.assertFalse(probe_p._banner_seen(sig180_top, [sig168_s23]))
            self.assertFalse(probe_p._banner_seen(sig180_bot, [sig168_flw]))

        # 4. CashShopFreeTask：同卡仅点 1 次 + 实机暗化售罄卡片跳过 + OCR 售罄拦截
        cash_bright = np.full((900, 1600, 3), 180, dtype=np.uint8)
        cash_dark = np.full((900, 1600, 3), 180, dtype=np.uint8)
        cash_dark[305:595, 18:165] = 28
        cash_dark[550:585, 22:160] = 16

        cash = CashShopFreeTask()
        cash_state = {"in_shop": False, "tab": "每日", "claimed_daily": False}

        def _cash_frame():
            if cash_state["tab"] == "每周":
                return cash_dark
            if cash_state["tab"] == "每日" and cash_state["claimed_daily"]:
                return cash_dark
            return cash_bright

        def _cash_ocr(box, match, name):
            if name == "lobby_nav":
                return [] if cash_state["in_shop"] else [_BoxHit("大厅"), _BoxHit("妮姬")]
            if name == "payshop_title_check":
                return [_BoxHit("付费商店")] if cash_state["in_shop"] else []
            if name == "cash_shop_每日":
                return [_BoxHit("每日免费礼包", x=43, y=320), _BoxHit("免费", x=71, y=557)]
            if name == "cash_shop_每月":
                return [_BoxHit("售罄"), _BoxHit("免费")]
            if name == "payshop_claim_confirm":
                cash_state["claimed_daily"] = True
                return [_BoxHit("点击领取奖励")]
            if match:
                for t in ("每日", "每周", "每月"):
                    if t in match:
                        cash_state["tab"] = t
                        return [_BoxHit(t)]
            return []

        events_cash = self._wire_mock_task(
            cash,
            _cash_ocr,
            lambda feat, *_a, **_kw: (
                (cash_state.__setitem__("in_shop", True) or _BoxHit(feat))
                if feat in ("lobby_cash_shop_icon", "payshop_basicpack")
                else None
            ),
            frame=cash_bright,
        )
        cash.capture_frame = _cash_frame  # type: ignore[method-assign]
        cash._peek_latest_frame = _cash_frame  # type: ignore[method-assign]
        cash.watch_frame = lambda fr=None, **_kw: fr  # type: ignore[method-assign]
        cash.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(cash.run())
        self.assertEqual(events_cash.count("click:每日免费礼包"), 1)
        self.assertNotIn("click:免费", events_cash)
        self.assertEqual(events_cash.count("click:点击领取奖励"), 1)

        for p, expected_sold in (
            ("screenshots/recorded_frames/20261130-223633/00059_1600x900.png", False),
            ("screenshots/recorded_frames/20261130-223633/00061_1600x900.png", True),
            ("screenshots/recorded_frames/20261130-223633/00065_1600x900.png", True),
        ):
            if os.path.exists(p):
                real_cash = cv2.imread(p)
                cash._peek_latest_frame = lambda f=real_cash: f  # type: ignore[method-assign]
                self.assertEqual(cash._is_tab_soldout(), expected_sold, msg=p)

        # 5. AdviseGiftTask：实帧读到 0/10 时若结果弹窗延迟淡入（<2s），等待并点掉“点击进行下一步”
        adv = AdviseGiftTask()
        adv_state = {"poll": 0, "next_clicked": False}

        def _adv_ocr(box, match, name):
            if name == "advise_batch_entry":
                return [_BoxHit("批量咨询")]
            if name == "advise_batch_dialog_btn":
                return [_BoxHit("批量咨询")]
            if name == "advise_batch_confirm_fallback":
                return [_BoxHit("确认")]
            if name == "advise_batch_next":
                adv_state["poll"] += 1
                if adv_state["poll"] >= 3:
                    adv_state["next_clicked"] = True
                    return [_BoxHit("点击进行下一步")]
                return []
            if name == "advise_quota_settled_peek":
                return [_BoxHit("咨询次数 0/10")]
            return []

        events_adv = self._wire_mock_task(adv, _adv_ocr, frame=_solid_frame(180, height=900, width=1600))
        status, done = adv._run_batch_advise()
        self.assertEqual(status, "done")
        self.assertTrue(done)
        self.assertTrue(adv_state["next_clicked"])
        self.assertIn("click:点击进行下一步", events_adv)

        # 6. SimulationRoomTask：5-C 选关页出现“该难度已通关”时直接退出，不误点“快速模拟”
        sim = SimulationRoomTask()
        sim_state = {"page": "lobby"}
        events_sim = self._wire_mock_task(
            sim,
            lambda box, match, name: (
                [_BoxHit("大厅"), _BoxHit("妮姬")] if name == "lobby_nav" and sim_state["page"] == "lobby"
                else [_BoxHit("开始模拟")] if name in ("sim_room_entry_check", "sim_start_btn")
                else [_BoxHit("快速模拟")] if name == "sim_quick_check"
                else [_BoxHit("该难度已通关")] if name == "sim_already_cleared"
                else []
            ),
            lambda feat, *_a, **_kw: (
                (sim_state.__setitem__("page", "ark") or _BoxHit(feat)) if feat == "lobby_ark_icon"
                else (sim_state.__setitem__("page", "sim") or _BoxHit(feat)) if feat == "ark_sim_room_entry"
                else _BoxHit(feat) if feat in ("simroom_5c", "simroom_exit")
                else None
            ),
        )
        sim.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(sim.run())
        self.assertNotIn("click:快速模拟", events_sim)

        # 7. BaseNikkeTask：缺失 COCO 特征负缓存（连续查询缺失特征只调用 1 次 feature_exists）
        from yes_nk.tasks.BaseNikkeTask import _StandaloneExecutorStub

        class _CountingFS:
            width = 1600
            height = 900
            feature_dict: dict[str, object] = {}

            def __init__(self) -> None:
                self.calls = 0

            def feature_exists(self, _name: str) -> bool:
                self.calls += 1
                return False

        fs = _CountingFS()
        fake_ex = _StandaloneExecutorStub()
        fake_ex.feature_set = fs  # type: ignore[assignment]
        fake_ex.frame = cash_bright  # type: ignore[assignment]
        probe_task = BaseNikkeTask(fake_ex, None)
        for _ in range(5):
            self.assertIsNone(probe_task.find_feature_in_roi("nonexistent_feature"))
        self.assertEqual(fs.calls, 1)

        # 8. AutoLoginTask：[2/2] 消息同步不消耗常规轮询额度 + 进大厅后等待并清理延迟弹窗“公告”
        login = AutoLoginTask()
        login_state = {"sync_polls": 0, "delayed_ready": False, "notice_dismissed": False}
        login_frame = _solid_frame(180, height=900, width=1600)

        def _login_ocr(box, match, name):
            if login_state["sync_polls"] < 22:
                if name == "login_sync_check":
                    login_state["sync_polls"] += 1
                    return [_BoxHit("[2/2]"), _BoxHit("消息同步")]
                return []
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")]
            if login_state["delayed_ready"] and not login_state["notice_dismissed"]:
                if name == "login_notice_header":
                    return [_BoxHit("活动公告")]
                if name == "login_notice_close":
                    login_state["notice_dismissed"] = True
                    return [_BoxHit("关闭")]
            return []

        events_login = self._wire_mock_task(login, _login_ocr, frame=login_frame)
        orig_login_sleep = login._timed_sleep

        def _login_sleep(secs: float = 0.0) -> None:
            orig_login_sleep(secs)
            if secs >= 1.4 and login_state["sync_polls"] >= 22:
                login_state["delayed_ready"] = True

        login._timed_sleep = _login_sleep  # type: ignore[method-assign]
        self.assertTrue(login.run())
        self.assertEqual(login_state["sync_polls"], 22)
        self.assertTrue(login_state["notice_dismissed"])
        self.assertNotIn("key:ESC", events_login)

    def test_live_20261201_081222_and_arena_shop_regressions(self) -> None:
        """覆盖 20261201-081222 实机录帧问题及竞技场商店代码手册/特殊领奖/新人5连战需求。"""
        import cv2
        import numpy as np
        from yes_nk.scene.NikkeScene import NikkeROI
        from yes_nk.tasks.AdviseGiftTask import AdviseGiftTask
        from yes_nk.tasks.ArenaTask import (
            _ARENA_BOTTOM_FIGHT_ROI,
            _ARENA_FAST_TOGGLE_ROI,
            _ARENA_HAVECHANCE_ROI,
            _ARENA_SPECIAL_CLAIM_BTN_BLUE_ROI,
            ArenaTask,
        )
        from yes_nk.tasks.AutoLoginTask import AutoLoginTask
        from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
        from yes_nk.tasks.PassRewardTask import (
            PASS_CLAIM_BTN_COLOR_ROI,
            PASS_3PASS_DOTS_ROI,
            PASS_REWARD_TAB_COLOR_ROI,
            PASS_TASK_TAB_COLOR_ROI,
            PassRewardTask,
        )
        from yes_nk.tasks.ShopTask import ARENA_CODE_MANUAL_SLOTS, ShopTask
        from yes_nk.tasks.SocialRecruitTask import SocialRecruitTask

        def _box_center(norm_box: tuple[float, float, float, float]) -> tuple[float, float]:
            return ((norm_box[0] + norm_box[2]) / 2.0, (norm_box[1] + norm_box[3]) / 2.0)

        def _in_norm(box_arg: object, target_norm: tuple[float, float, float, float], w: int = 1600, h: int = 900) -> bool:
            if not hasattr(box_arg, "x"):
                return False
            cx = (float(box_arg.x) + float(getattr(box_arg, "width", 0)) / 2.0) / w
            cy = (float(box_arg.y) + float(getattr(box_arg, "height", 0)) / 2.0) / h
            return target_norm[0] <= cx <= target_norm[2] and target_norm[1] <= cy <= target_norm[3]

        # 1. _is_lobby_nav_unobscured + 派遣弹窗不被误判为活动横幅 + 点击进行下一步
        if os.path.exists("screenshots/recorded_frames/20261201-081222/00019_1600x900.png") and os.path.exists(
            "screenshots/recorded_frames/20261201-081222/00088_1600x900.png"
        ):
            im19 = cv2.imread("screenshots/recorded_frames/20261201-081222/00019_1600x900.png")
            im88 = cv2.imread("screenshots/recorded_frames/20261201-081222/00088_1600x900.png")
            self.assertFalse(BaseNikkeTask._is_lobby_nav_unobscured(im19))
            self.assertTrue(BaseNikkeTask._is_lobby_nav_unobscured(im88))

        dispatch_modal_task = BaseNikkeTask()
        dispatch_events = self._wire_mock_task(
            dispatch_modal_task,
            lambda box, match, name: (
                [_BoxHit("派遣公告栏")]
                if name == "business_modal_header_guard"
                else [_BoxHit("剩余时间")]
                if name == "event_promo_header"
                else [_BoxHit("点击进行下一步")]
                if name == "popup_dismiss"
                else []
            ),
            frame=_solid_frame(20, height=900, width=1600),
        )
        self.assertFalse(dispatch_modal_task._dismiss_event_promo_popup())
        self.assertTrue(dispatch_modal_task.handle_common_popups(close_any_x=False))
        self.assertIn("click:点击进行下一步", dispatch_events)

        # 2. AutoLoginTask：忽略含“进入游戏”的防沉迷长句，并清理 2 轮延迟登录弹窗
        login = AutoLoginTask()
        login_state = {"in_lobby": False, "notice_closed": False, "promo_ready": False, "promo_closed": False}

        def _login_frame():
            # 无遮挡纯大厅亮条 [869:895, 580:760] = 220；有登录活动遮罩时为 25
            fr = np.full((900, 1600, 3), 25, dtype=np.uint8)
            fr[0:20, 0:20] = 200
            if login_state["in_lobby"] and (
                login_state["notice_closed"] and (not login_state["promo_ready"] or login_state["promo_closed"])
            ):
                fr[869:895, 580:760] = 220
            return fr

        def _login_ocr(box, match, name):
            if name == "login_touch_continue":
                return [
                    _BoxHit("《关于进一步严格管理》认证后方可进入游戏，防沉迷说明", x=450, y=820, width=680, height=14),
                    _BoxHit("点击开始", x=760, y=710, width=80, height=28),
                ]
            if name == "lobby_nav" and login_state["in_lobby"]:
                return [_BoxHit("大厅"), _BoxHit("妮姬")]
            if name == "login_notice_header" and login_state["in_lobby"] and not login_state["notice_closed"]:
                return [_BoxHit("活动公告")]
            if name == "login_notice_close" and not login_state["notice_closed"]:
                login_state["notice_closed"] = True
                return [_BoxHit("关闭")]
            if name == "event_promo_header" and login_state["promo_ready"] and not login_state["promo_closed"]:
                return [_BoxHit("战线突破")]
            return []

        events_login = self._wire_mock_task(login, _login_ocr)
        login.capture_frame = _login_frame  # type: ignore[method-assign]
        login._peek_latest_frame = _login_frame  # type: ignore[method-assign]
        orig_login_click = login.click_box

        def _login_click_box(b, *a, **kw):
            orig_login_click(b, *a, **kw)
            if getattr(b, "name", "") == "点击开始":
                login_state["in_lobby"] = True

        login.click_box = _login_click_box  # type: ignore[method-assign]
        orig_login_sleep = login._timed_sleep

        def _login_sleep(secs: float = 0.0) -> None:
            orig_login_sleep(secs)
            if secs >= 1.4 and login_state["notice_closed"]:
                login_state["promo_ready"] = True

        login._timed_sleep = _login_sleep  # type: ignore[method-assign]
        login._find_modal_white_close_x = (  # type: ignore[method-assign]
            lambda *_a, **_kw: _BoxHit("modal_white_close_x")
            if login_state["promo_ready"] and not login_state["promo_closed"]
            else None
        )
        orig_cb_login = login.click_box

        def _login_cb2(b, *a, **kw):
            orig_cb_login(b, *a, **kw)
            if getattr(b, "name", "") == "modal_white_close_x":
                login_state["promo_closed"] = True

        login.click_box = _login_cb2  # type: ignore[method-assign]
        self.assertTrue(login.run())
        self.assertIn("click:点击开始", events_login)
        self.assertFalse(any("防沉迷" in e for e in events_login))
        self.assertTrue(login_state["notice_closed"])
        self.assertTrue(login_state["promo_closed"])

        # 3. SocialRecruitTask：先清大厅残留弹窗，再通过“每天免费一次”进入招募完成社交点单抽
        rec = SocialRecruitTask()
        rec_state = {"popup": True, "in_rec": False, "social": False}
        rec_frame = np.full((900, 1600, 3), 25, dtype=np.uint8)
        rec_frame[870:895, 580:760] = 220

        def _rec_ocr(box, match, name):
            if name == "event_promo_header" and rec_state["popup"]:
                return [_BoxHit("剩余时间")]
            if name == "lobby_nav" and not rec_state["in_rec"]:
                return [_BoxHit("大厅"), _BoxHit("妮姬")]
            if name == "lobby_recruit_free_badge":
                rec_state["in_rec"] = True
                return [_BoxHit("每天免费一次")]
            if name == "recruit_points_shop_check" and rec_state["in_rec"]:
                return [_BoxHit("积分商店")]
            if name == "recruit_social_title" and rec_state["social"]:
                return [_BoxHit("社交点数招募")]
            if name == "social_pull":
                return [_BoxHit("招募1次")]
            return []

        events_rec = self._wire_mock_task(
            rec,
            _rec_ocr,
            lambda feat, *_a, **_kw: (
                _BoxHit(feat)
                if feat == "recruit_next_banner_btn" and not rec_state["in_rec"] is False
                else None
            ),
            frame=rec_frame,
        )
        orig_rec_cb = rec.click_box

        def _rec_cb(b, *a, **kw):
            orig_rec_cb(b, *a, **kw)
            if getattr(b, "name", "") == "recruit_next_banner_btn":
                rec_state["social"] = True
            if getattr(b, "name", "") == "modal_white_close_x":
                rec_state["popup"] = False

        rec.click_box = _rec_cb  # type: ignore[method-assign]
        rec._find_modal_white_close_x = lambda *_a, **_kw: _BoxHit("modal_white_close_x") if rec_state["popup"] else None  # type: ignore[method-assign]
        rec._finish_recruit_animation = lambda: events_rec.append("finish_recruit")  # type: ignore[method-assign]
        rec.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(rec.run())
        self.assertIn("click:每天免费一次", events_rec)
        self.assertIn("click:招募1次", events_rec)

        # 4. AdviseGiftTask：0/10 后超过 2s 加载仍在，等待到“点击进行下一步”
        adv = AdviseGiftTask()
        adv_state = {"elapsed": 0.0, "confirmed": False}

        def _adv_ocr(box, match, name):
            if name in ("advise_batch_entry", "advise_batch_dialog_btn"):
                return [_BoxHit("批量咨询")]
            if name == "advise_batch_next" and adv_state["elapsed"] >= 3.2:
                return [_BoxHit("点击进行下一步")]
            if name == "advise_quota_settled_peek" and adv_state["confirmed"]:
                return [_BoxHit("咨询次数0/10")]
            return []

        events_adv = self._wire_mock_task(
            adv,
            _adv_ocr,
            lambda feat, *_a, **_kw: (
                (adv_state.__setitem__("confirmed", True) or _BoxHit(feat))
                if feat == "advise_confirm_batch"
                else None
            ),
            frame=_solid_frame(180, height=900, width=1600),
        )
        adv._now = lambda: adv_state["elapsed"]  # type: ignore[method-assign]
        adv._timed_sleep = lambda s=0.0: adv_state.__setitem__("elapsed", adv_state["elapsed"] + float(s))  # type: ignore[method-assign]
        status_adv, done_adv = adv._run_batch_advise()
        self.assertEqual(status_adv, "done")
        self.assertTrue(done_adv)
        self.assertIn("click:点击进行下一步", events_adv)

        # 5. PassRewardTask：20261201 实帧指纹区分 SEASON 25 vs 24 + Toast 吞掉页签点击后重试
        if os.path.exists("screenshots/recorded_frames/20261201-081222/00161_1600x900.png") and os.path.exists(
            "screenshots/recorded_frames/20261201-081222/00171_1600x900.png"
        ):
            im161 = cv2.imread("screenshots/recorded_frames/20261201-081222/00161_1600x900.png")
            im171 = cv2.imread("screenshots/recorded_frames/20261201-081222/00171_1600x900.png")
            probe_p = PassRewardTask()
            probe_p.find_feature_in_roi = lambda *a, **kw: None  # type: ignore[method-assign]
            probe_p._peek_latest_frame = lambda: im161  # type: ignore[method-assign]
            d161 = probe_p._find_all_red_dots(PASS_3PASS_DOTS_ROI)
            probe_p._peek_latest_frame = lambda: im171  # type: ignore[method-assign]
            d171 = probe_p._find_all_red_dots(PASS_3PASS_DOTS_ROI)
            self.assertEqual(len(d161), 2)
            self.assertEqual(len(d171), 2)
            s161_s24 = probe_p._banner_signature(im161, d161[0])
            s161_flw = probe_p._banner_signature(im161, d161[1])
            s171_s25 = probe_p._banner_signature(im171, d171[0])
            s171_s24 = probe_p._banner_signature(im171, d171[1])
            self.assertTrue(probe_p._banner_seen(s171_s24, [s161_s24]))
            self.assertTrue(probe_p._banner_seen(s161_flw, [s171_s25]))
            self.assertFalse(probe_p._banner_seen(s171_s25, [s161_s24]))
            self.assertFalse(probe_p._banner_seen(s161_s24, [s171_s25]))

        def _make_modal_frame(active_tab: str, btn_lit: bool) -> np.ndarray:
            fr = np.full((900, 1600, 3), 232, dtype=np.uint8)
            fr[0:20, 0:20] = 40
            for b, rx in (("reward", PASS_REWARD_TAB_COLOR_ROI), ("task", PASS_TASK_TAB_COLOR_ROI)):
                x1, y1, x2, y2 = int(rx[0] * 1600), int(rx[1] * 900), int(rx[2] * 1600), int(rx[3] * 900)
                if b == active_tab:
                    fr[y1:y2, x1:x2] = (243, 134, 90)
            bx1, by1, bx2, by2 = (
                int(PASS_CLAIM_BTN_COLOR_ROI[0] * 1600),
                int(PASS_CLAIM_BTN_COLOR_ROI[1] * 900),
                int(PASS_CLAIM_BTN_COLOR_ROI[2] * 1600),
                int(PASS_CLAIM_BTN_COLOR_ROI[3] * 900),
            )
            fr[by1:by2, bx1:bx2] = (253, 181, 24) if btn_lit else (130, 130, 130)
            return fr

        pm_state = {"tab": "reward", "task_lit": True, "reward_lit": True, "toast": False, "reward_clicks": 0}
        pm_task = PassRewardTask()
        pm_events = self._wire_mock_task(
            pm_task,
            lambda box, match, name: (
                [_BoxHit("已获得35点。")]
                if name == "pass_points_toast" and pm_state["toast"]
                else [_BoxHit("任务")]
                if match and "任务" in str(match)
                else [_BoxHit("奖励")]
                if match and "奖励" in str(match)
                else [_BoxHit("全部领取")]
                if match and "全部领取" in str(match)
                else []
            ),
        )
        pm_task.capture_frame = lambda: _make_modal_frame(  # type: ignore[method-assign]
            pm_state["tab"],
            pm_state["task_lit"] if pm_state["tab"] == "task" else pm_state["reward_lit"],
        )
        pm_task._peek_latest_frame = pm_task.capture_frame  # type: ignore[method-assign]
        pm_orig_cb = pm_task.click_box

        def _pm_cb(b, *a, **kw):
            pm_orig_cb(b, *a, **kw)
            nm = getattr(b, "name", "")
            if nm == "任务":
                pm_state["tab"] = "task"
            elif nm == "全部领取" and pm_state["tab"] == "task":
                pm_state["task_lit"] = False
                pm_state["toast"] = True
            elif nm == "奖励":
                pm_state["reward_clicks"] += 1
                if not pm_state["toast"]:
                    pm_state["tab"] = "reward"

        pm_orig_cr = pm_task.click_relative

        def _pm_cr(x, y, *a, **kw):
            pm_orig_cr(x, y, *a, **kw)
            if abs(x - 0.5) < 0.05 and abs(y - 0.5) < 0.05:
                pm_state["toast"] = False

        pm_task.click_box = _pm_cb  # type: ignore[method-assign]
        pm_task.click_relative = _pm_cr  # type: ignore[method-assign]
        claimed_tabs = pm_task._claim_active_pass_modal()
        self.assertEqual(claimed_tabs, 2)
        self.assertIn("rel:0.500,0.500", pm_events)
        self.assertEqual(pm_events.count("click:全部领取"), 2)

        # 额外验证延迟弹出的“已获得”浮层吞掉首次“奖励”页签点击时，_switch_pass_tab 能自动重试切页
        pm_state.update({"tab": "task", "toast": True, "reward_clicks": 0})
        self.assertTrue(pm_task._switch_pass_tab("reward", "切换通行证奖励页", ["奖励"]))
        self.assertEqual(pm_state["tab"], "reward")
        self.assertGreaterEqual(pm_state["reward_clicks"], 2)

        # 6. ShopTask：竞技场商店第 3/4/5 格滚动长商品名按格采购，跳过已售罄格，不买通用宝箱，遇不足即停
        self.assertTrue(ShopTask().default_config["购买竞技场商店技能书"])
        arena_shop_fr = np.full((900, 1600, 3), 235, dtype=np.uint8)
        arena_shop_fr[0:40, 0:40] = 30
        # 仅第 4 格暗化售罄，第 3、5、6、7 格亮白可用
        s4_box = ARENA_CODE_MANUAL_SLOTS[1][0]
        arena_shop_fr[int(s4_box[1] * 900) : int(s4_box[3] * 900), int(s4_box[0] * 1600) : int(s4_box[2] * 1600)] = 46

        ashop = ShopTask()
        ashop.config["购买普通商店道具"] = False
        ashop.config["购买竞技场商店技能书"] = True
        ashop.config["兑换竞技场通用道具"] = False
        ashop_state = {"in_shop": False, "tab": "普通", "bought_centers": []}

        def _ashop_ocr(box, match, name):
            if name == "lobby_nav":
                return [] if ashop_state["in_shop"] else [_BoxHit("大厅"), _BoxHit("妮姬")]
            if name == "shop_mall_check":
                return [_BoxHit("百货商店")] if ashop_state["in_shop"] else []
            if name == "arena_shop_header_check":
                return [_BoxHit("竞技场商店")] if ashop_state["tab"] == "竞技场" else []
            if name == "arena_shop_slot_0":
                return [_BoxHit("A.N.M.I.†"), _BoxHit("4,000")]
            if name == "arena_shop_slot_2":
                return [_BoxHit("Z.E.U.S.†"), _BoxHit("4,000")]
            if name in ("arena_buy_dialog_check", "shop_buy_confirm"):
                return [_BoxHit("购买")]
            if name == "shop_dialog_safety":
                return [_BoxHit("购买道具 消耗资金 4000")]
            if name == "shop_claim_popup":
                return [_BoxHit("点击领取奖励")]
            return []

        events_ashop = self._wire_mock_task(
            ashop,
            _ashop_ocr,
            lambda feat, *_a, **_kw: (
                (ashop_state.__setitem__("in_shop", True) or _BoxHit(feat))
                if feat == "lobby_shop_icon"
                else (ashop_state.__setitem__("tab", "竞技场") or _BoxHit(feat))
                if feat in ("shop_arena_tab", "shop_arena_tab_v2")
                else None
            ),
            frame=arena_shop_fr,
        )
        orig_ashop_cr = ashop.click_relative

        def _ashop_cr(x, y, *a, **kw):
            orig_ashop_cr(x, y, *a, **kw)
            ashop_state["bought_centers"].append((round(x, 3), round(y, 3)))

        ashop.click_relative = _ashop_cr  # type: ignore[method-assign]
        ashop.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(ashop.run())
        self.assertEqual(len(ashop_state["bought_centers"]), 2)
        c3x, c3y = _box_center(ARENA_CODE_MANUAL_SLOTS[0][0])
        c5x, c5y = _box_center(ARENA_CODE_MANUAL_SLOTS[2][0])
        self.assertIn((round(c3x, 3), round(c3y, 3)), ashop_state["bought_centers"])
        self.assertIn((round(c5x, 3), round(c5y, 3)), ashop_state["bought_centers"])
        self.assertEqual(events_ashop.count("click:购买"), 2)

        # 遇兑换券不足时立即停止竞技场商店扫描，不继续尝试下一格
        ashop_ins = ShopTask()
        ins_clicks: list[tuple[float, float]] = []
        self._wire_mock_task(
            ashop_ins,
            lambda box, match, name: (
                [_BoxHit("竞技场商店")]
                if name == "arena_shop_header_check"
                else [_BoxHit("购买")]
                if name == "arena_buy_dialog_check"
                else [_BoxHit("资金不足")]
                if name == "shop_insufficient_check"
                else []
            ),
            lambda feat, *_a, **_kw: _BoxHit(feat) if feat == "shop_arena_tab" else None,
            frame=arena_shop_fr,
        )
        orig_ins_cr = ashop_ins.click_relative
        ashop_ins.click_relative = lambda x, y, *a, **kw: (  # type: ignore[method-assign]
            orig_ins_cr(x, y, *a, **kw) or ins_clicks.append((round(x, 3), round(y, 3)))
        )
        self.assertEqual(ashop_ins._scan_arena_shop(), 0)
        self.assertEqual(len(ins_clicks), 1)

        # 7. ArenaTask：英文兜底进竞技场 -> 特殊领奖 -> 新人连打第 3 位对手 5 场后遇币不足取消
        arena_real_fr = np.full((900, 1600, 3), 210, dtype=np.uint8)
        arena_real_fr[100:400, 100:800] = 55
        sp_bx1, sp_by1, sp_bx2, sp_by2 = (
            int(_ARENA_SPECIAL_CLAIM_BTN_BLUE_ROI[0] * 1600),
            int(_ARENA_SPECIAL_CLAIM_BTN_BLUE_ROI[1] * 900),
            int(_ARENA_SPECIAL_CLAIM_BTN_BLUE_ROI[2] * 1600),
            int(_ARENA_SPECIAL_CLAIM_BTN_BLUE_ROI[3] * 900),
        )
        arena_real_fr[sp_by1:sp_by2, sp_bx1:sp_bx2] = (253, 181, 24)

        atask = ArenaTask()
        astate = {
            "page": "lobby",
            "special_modal": False,
            "special_claimed": False,
            "fights": 0,
            "in_confirm": False,
            "toggled_off": False,
            "no_chance": False,
        }

        def _arena_ocr(box, match, name):
            if name == "lobby_nav":
                return [_BoxHit("大厅"), _BoxHit("妮姬")] if astate["page"] == "lobby" else []
            if name == "ark_arena_check" and astate["page"] == "ark":
                return [_BoxHit("ARENA")]
            if name == "arena_select_check" and astate["page"] == "arena":
                return [_BoxHit("ROOKIE"), _BoxHit("SPECIAL")]
            if match and "SPECIAL" in match and astate["page"] == "arena":
                astate["page"] = "special"
                return [_BoxHit("SPECIAL")]
            if name == "special_arena_title" and astate["page"] == "special":
                return [_BoxHit("SPECIAL ARENA")]
            if name == "special_arena_modal_check":
                return [_BoxHit("竞技场信息")] if astate["special_modal"] else []
            if name == "special_arena_claim" and astate["special_modal"] and not astate["special_claimed"]:
                astate["special_claimed"] = True
                return [_BoxHit("领取")]
            if match and "ROOKIE" in match and astate["page"] == "arena":
                astate["page"] = "rookie"
                return [_BoxHit("ROOKIE")]
            if name == "rookie_arena_title_check" and astate["page"] == "rookie":
                return [_BoxHit("ROOKIE ARENA")]
            if name in ("arena_list_ready_check", "arena_enter_fight"):
                # 校验确实只在第 3 个对手槽查找/点击“进入战斗”
                if _in_norm(
                    _BoxHit("opp3", x=930, y=745, width=70, height=26),
                    NikkeROI.ARENA_OPPONENT_SLOTS[2],
                ) and box == NikkeROI.ARENA_OPPONENT_SLOTS[2]:
                    return [_BoxHit("进入战斗", x=930, y=745, width=70, height=26)]
                return []
            if name == "arena_no_chance" and astate["no_chance"]:
                return [_BoxHit("币不足")]
            if name == "arena_cancel_btn" and astate["no_chance"]:
                return [_BoxHit("取消")]
            if name == "arena_havechance_check" and astate["in_confirm"] and not astate["no_chance"]:
                return [_BoxHit("快速战斗")]
            if name == "arena_fast_off" and not astate["toggled_off"]:
                astate["toggled_off"] = True
                return [_BoxHit("OFF")]
            if name == "arena_bottom_fight" and astate["in_confirm"]:
                return [_BoxHit("进入战斗", x=820, y=735, width=60, height=26)]
            return []

        events_arena = self._wire_mock_task(
            atask,
            _arena_ocr,
            lambda feat, *_a, **_kw: (
                (astate.__setitem__("page", "ark") or _BoxHit(feat))
                if feat == "lobby_ark_icon"
                else (astate.__setitem__("page", "arena") or _BoxHit(feat))
                if feat == "ark_arena_entry"
                else _BoxHit(feat)
                if feat == "popup_close_x" and astate["special_modal"]
                else (astate.__setitem__("page", "arena") or _BoxHit(feat))
                if feat == "nav_back_btn" and astate["page"] in ("special", "rookie")
                else None
            ),
            frame=arena_real_fr,
        )
        orig_arena_cb = atask.click_box

        def _arena_cb(b, *a, **kw):
            orig_arena_cb(b, *a, **kw)
            nm = getattr(b, "name", "")
            if nm == "popup_close_x":
                astate["special_modal"] = False
            elif nm == "进入战斗":
                if _in_norm(b, NikkeROI.ARENA_OPPONENT_SLOTS[2]):
                    if astate["fights"] >= 5:
                        astate["no_chance"] = True
                    else:
                        astate["in_confirm"] = True
                elif _in_norm(b, _ARENA_BOTTOM_FIGHT_ROI):
                    astate["fights"] += 1
                    astate["in_confirm"] = False
            elif nm == "取消":
                astate["no_chance"] = False

        atask.click_box = _arena_cb  # type: ignore[method-assign]
        orig_arena_click_relative = atask.click_relative

        def _arena_click_relative(x, y, *a, **kw):
            orig_arena_click_relative(x, y, *a, **kw)
            if astate["page"] == "special" and (x, y) == (0.50, 0.22):
                astate["special_modal"] = True

        atask.click_relative = _arena_click_relative  # type: ignore[method-assign]
        atask.wait_battle_result = lambda *_a, **_kw: (True, False)  # type: ignore[method-assign]
        atask.back_to_lobby = lambda: True  # type: ignore[method-assign]
        self.assertTrue(atask.run())
        self.assertTrue(astate["special_claimed"])
        self.assertFalse(astate["special_modal"])
        self.assertEqual(astate["fights"], 5)
        self.assertIn("click:OFF", events_arena)
        # 追加第 6 次尝试（config 设 6）必须拦截币不足并点取消
        atask.config["新人竞技场最大免费次数"] = 6
        astate["fights"] = 5
        self.assertFalse(atask._fight_arena_round("新人竞技场", 5, 6))
        self.assertIn("click:取消", events_arena)


if __name__ == "__main__":
    unittest.main()
