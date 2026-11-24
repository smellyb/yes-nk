"""YES-NK 第三步对齐测试：press_confirm / press_next / wait_limits / FrozenWatch / DailyTask 闭环容错。"""

from __future__ import annotations

from dataclasses import dataclass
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


if __name__ == "__main__":
    unittest.main()
