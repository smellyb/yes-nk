"""全流程录帧问题专项回归测试（只读录帧，隔离实机配置）。"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

from yes_nk.gui import task_config_store
from yes_nk.scene.NikkeScene import NikkeROI
from yes_nk.tasks import AdviseGiftTask as AdviseMod
from yes_nk.tasks import ArenaTask as ArenaMod
from yes_nk.tasks import AutoLoginTask as LoginMod
from yes_nk.tasks import CashShopFreeTask as CashMod
from yes_nk.tasks import DailyTask as DailyMod
from yes_nk.tasks import DispatchTask as DispatchMod
from yes_nk.tasks import EventStoryTask as EventMod
from yes_nk.tasks import LiberationTask as LibMod
from yes_nk.tasks import LoopRoomAndSyncTask as LoopMod
from yes_nk.tasks import OutpostDefenseTask as OutpostMod
from yes_nk.tasks import PassRewardTask as PassMod
from yes_nk.tasks import SocialRecruitTask as RecruitMod
from yes_nk.tasks import TribeTowerTask as TowerMod
from yes_nk.tasks import run_history
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
from yes_nk.utils import image_io
from yes_nk.utils.frozen_screen import FrozenWatch, loading_percent, ring_percent
from yes_nk.utils.wait_limits import is_loading_splash


@dataclass
class _BoxHit:
    name: str
    x: float = 0.0
    y: float = 0.0
    width: float = 40.0
    height: float = 20.0
    confidence: float = 0.95


def _box_name(box: object) -> str:
    if isinstance(box, tuple) and len(box) >= 5:
        return str(box[4] or "")
    return str(getattr(box, "name", "") or "")


def _set_frame(task: BaseNikkeTask, frame: object) -> None:
    if getattr(task, "executor", None) is not None:
        task.executor.frame = frame
    task.next_frame = lambda: frame  # type: ignore[method-assign]


def _real_bg_frame(h: int = 900, w: int = 1600) -> np.ndarray:
    fr = np.full((h, w, 3), 24, dtype=np.uint8)
    fr[100:260, 100:420] = 210
    return fr


_AUDIT_FRAMES = Path(__file__).resolve().parents[1] / "screenshots" / "recorded_frames" / "20261209-101932"


def _pixel_roi(box, name=""):
    x1, y1, x2, y2 = box
    return _BoxHit(name, x1 * 1600, y1 * 900, (x2 - x1) * 1600, (y2 - y1) * 900)


class FrameAuditRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        run_history.set_default_path(self.tmp_path / "task_run_history.json")

    def tearDown(self) -> None:
        run_history.set_default_path(None)
        self._tmp.cleanup()

    def test_outpost_zero_padded_percent_ignored_and_white_splash_held(self) -> None:
        # 前哨防御 000%/00%/031% 不再被误判为加载百分比；合法加载进度仍正常识别
        self.assertEqual(ring_percent([_BoxHit("000%")]), "")
        self.assertEqual(ring_percent([_BoxHit("00%")]), "")
        self.assertEqual(ring_percent([_BoxHit("031%")]), "")
        self.assertEqual(ring_percent([_BoxHit("0%")]), "0%")
        self.assertEqual(ring_percent([_BoxHit("7%")]), "7%")
        self.assertEqual(ring_percent([_BoxHit("94%")]), "94%")
        self.assertEqual(ring_percent([_BoxHit("100%")]), "100%")

        self.assertEqual(loading_percent([_BoxHit("000%", x=1450, y=820)], 1600, 900), "")
        self.assertEqual(loading_percent([_BoxHit("7%", x=1450, y=820)], 1600, 900), "7%")

        # 浅灰厂牌过场图（类 ELYSION 过场）不应在 12s 触发 FrozenScreen
        splash = np.full((900, 1600, 3), 238, dtype=np.uint8)
        splash[410:480, 740:860] = 60
        self.assertTrue(is_loading_splash(splash))

        task = BaseNikkeTask()
        task._frozen_watch = FrozenWatch(seconds=10.0)
        task.detect_loading_sign = lambda _fr=None: ""  # type: ignore[method-assign]
        _set_frame(task, splash)
        for sec in (0.0, 4.0, 8.0, 12.0, 16.0, 20.0, 24.0, 28.0, 32.0, 36.0, 40.0, 44.0, 46.0):
            self.assertIs(task.watch_frame(splash, now=sec), splash)
        self.assertTrue(task._frozen_watch.loading_hold)

    def test_daily_build_subtask_loads_saved_per_task_config(self) -> None:
        cfg_file = self.tmp_path / "ArenaTask.json"
        cfg_file.write_text(
            json.dumps(
                {
                    "新人竞技场优先对手位(1-3)": 2,
                    "收取特殊竞技场累积奖励": False,
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        daily = DailyMod.DailyTask()
        sub = daily._build_subtask(ArenaMod.ArenaTask, config_dir=self.tmp_path)
        self.assertEqual(sub.config["新人竞技场优先对手位(1-3)"], 2)
        self.assertFalse(sub.config["收取特殊竞技场累积奖励"])

    def test_arena_rois_and_rookie_wait_across_loading_screen(self) -> None:
        # 方舟排名「全部领取」位于右下角
        self.assertGreaterEqual(NikkeROI.ARK_RANKING_CLAIM_ROI[0], 0.85)
        self.assertGreaterEqual(NikkeROI.ARK_RANKING_CLAIM_ROI[1], 0.85)
        arena = ArenaMod.ArenaTask()
        t = [0.0]
        arena._now = lambda: t[0]  # type: ignore[method-assign]
        arena.sleep = lambda sec: t.__setitem__(0, t[0] + float(sec))  # type: ignore[method-assign]
        arena.dismiss_transient_popups = lambda **_kw: False  # type: ignore[method-assign]

        dark_loading = np.full((900, 1600, 3), 10, dtype=np.uint8)
        dark_loading[850:870, 50:200] = 200  # loading_dark + progress bar
        ready_frame = _real_bg_frame()

        arena.capture_frame = lambda: dark_loading if t[0] < 16.0 else ready_frame  # type: ignore[method-assign]
        arena.next_frame = arena.capture_frame  # type: ignore[method-assign]
        arena._peek_latest_frame = arena.capture_frame  # type: ignore[method-assign]
        arena.is_loading_screen = lambda fr=None: t[0] < 16.0  # type: ignore[method-assign]
        arena.ocr = lambda box=None, match=None, **kw: (  # type: ignore[method-assign]
            [_BoxHit("进入战斗")]
            if (t[0] >= 16.0 and _box_name(box) == "arena_list_ready_check")
            else []
        )
        arena._wait_opponent_list_ready(NikkeROI.ARENA_OPPONENT_SLOTS[2], 2)
        self.assertGreaterEqual(t[0], 16.0)

    def test_tribe_tower_skips_closed_columns_and_stuck_select_page(self) -> None:
        tower = TowerMod.TribeTowerTask()
        tower.sleep = lambda _s: None  # type: ignore[method-assign]
        _set_frame(tower, _real_bg_frame())
        tower.config["目标企业塔顺序"] = "朝圣者,极乐净土"
        tower.config["打满企业塔(每日3次)"] = False

        battle_calls: list[str] = []
        tower._run_tower_battles = lambda lbl, runs: (battle_calls.append(lbl) or "done")  # type: ignore[method-assign]
        tower.click_box = lambda *_a, **_kw: None  # type: ignore[method-assign]
        tower.click_relative = lambda *_a, **_kw: None  # type: ignore[method-assign]

        now_val = [0.0]
        tower._now = lambda: now_val[0]  # type: ignore[method-assign]
        tower._timed_sleep = lambda s: now_val.__setitem__(0, now_val[0] + float(s))  # type: ignore[method-assign]

        def tower_ocr(box=None, match=None, **kw):
            bname = _box_name(box)
            # 朝圣者列关闭；极乐净土点击后仍留在选塔界面（未跳转）
            if bname == "tower_col_header_closed" and isinstance(box, tuple) and box[0] > 0.55:
                return [_BoxHit("关闭")]
            if bname == "tower_col_footer_closed" and isinstance(box, tuple) and box[0] > 0.55:
                return [_BoxHit("目前无法进入")]
            if bname == "tower_select_screen_check":
                return [_BoxHit("可选择任意一座塔进入")]
            if match and "极乐净土" in str(match):
                return [_BoxHit("极乐净土之塔")]
            return []

        tower.ocr = tower_ocr  # type: ignore[method-assign]
        tower._run_corporate_towers()
        self.assertEqual(battle_calls, [])

    def test_loop_room_dock_synchro_core_and_popup_close(self) -> None:
        loop = LoopMod.LoopRoomAndSyncTask()
        loop.sleep = lambda _s: None  # type: ignore[method-assign]
        clicks: list[tuple[float, float] | str] = []
        loop.click_box = lambda b, *a, **kw: clicks.append(getattr(b, "name", ""))  # type: ignore[method-assign]
        loop.click_relative = lambda x, y, *a, **kw: clicks.append((round(x, 2), round(y, 2)))  # type: ignore[method-assign]

        # 1) 底栏“循环室”兜底点击
        def loop_ocr(box=None, match=None, **kw):
            bname = _box_name(box)
            if bname == "outpost_dock_loop_room":
                return [_BoxHit("循环室_dock")]
            return []

        loop.ocr = loop_ocr  # type: ignore[method-assign]
        loop._run_loop_room()
        self.assertIn("循环室_dock", clicks)

        # 2) 同步器橙核兜底点击 + 退出关闭详情卡「关闭」
        clicks.clear()

        def sync_ocr(box=None, match=None, **kw):
            bname = _box_name(box)
            if bname == "outpost_dock_sync_device":
                return [_BoxHit("同步器_dock")]
            if bname == "sync_main_screen_check":
                return [_BoxHit("同步等级")]
            if bname == "sync_enhance_modal_check":
                return [_BoxHit("自动选择")]
            if bname == "outpost_building_popup_close":
                return [_BoxHit("关闭")]
            if bname == "outpost_building_popup_close_btn":
                return [_BoxHit("关闭_card")]
            return []

        loop.ocr = sync_ocr  # type: ignore[method-assign]
        loop._run_sync_device()
        self.assertIn((0.5, 0.2), clicks)
        self.assertIn("关闭_card", clicks)

    def test_liberation_handles_help_modal_and_elevator(self) -> None:
        lib = LibMod.LiberationTask()
        lib.sleep = lambda _s: None  # type: ignore[method-assign]
        clicks: list[object] = []
        lib.click_box = lambda b, *a, **kw: clicks.append(getattr(b, "name", ""))  # type: ignore[method-assign]
        lib.click_relative = lambda x, y, *a, **kw: clicks.append((round(x, 2), round(y, 2)))  # type: ignore[method-assign]

        stage = [0]

        def lib_ocr(box=None, match=None, **kw):
            bname = _box_name(box)
            if bname == "lobby_nikke_nav":
                return [_BoxHit("妮姬")]
            if bname == "nikke_page_check":
                return [_BoxHit("咨询")]
            if bname == "intogengshengguan":
                return [_BoxHit("更生")]
            if stage[0] == 0 and bname == "liberation_help_check":
                return [_BoxHit("关于【更生】")]
            if stage[0] == 1 and bname == "liberation_elevator_check":
                return [_BoxHit("REHAB")]
            if stage[0] >= 2 and bname == "liberation_page_check":
                return [_BoxHit("更换任务")]
            return []

        orig_click_rel = lib.click_relative

        def step_click_rel(x, y, *a, **kw):
            orig_click_rel(x, y, *a, **kw)
            stage[0] += 1

        lib.click_relative = step_click_rel  # type: ignore[method-assign]
        lib.ocr = lib_ocr  # type: ignore[method-assign]
        self.assertTrue(lib._enter_liberation())
        self.assertIn((0.62, 0.25), clicks)
        self.assertIn((0.5, 0.5), clicks)

    def test_cash_shop_stepup_without_category_text(self) -> None:
        cash = CashMod.CashShopFreeTask()
        cash.sleep = lambda _s: None  # type: ignore[method-assign]
        clicks: list[str] = []
        cash.click_box = lambda b, *a, **kw: clicks.append(getattr(b, "name", ""))  # type: ignore[method-assign]

        def ocr_fn(box=None, match=None, **kw):
            bname = _box_name(box)
            if "limited" in bname:
                return []  # 实机左侧图标无文字
            if "stepup" in bname and ("peek" in bname or "tab" in bname):
                return [_BoxHit("STEPUP礼食")]
            if bname == "cash_shop_stepup_grid":
                return [_BoxHit("免费礼包", x=250)]
            return []

        cash.ocr = ocr_fn  # type: ignore[method-assign]
        self.assertEqual(cash._claim_stepup_free_pack(), 1)
        self.assertIn("免费礼包", clicks)

    def test_pass_reward_dark_theme_tabs_and_gray_claim_all(self) -> None:
        fr = _real_bg_frame()
        # 奖励 tab 黑色选中，任务 tab 白灰未选中，全部领取 灰化
        def fill(box, bgr):
            h, w = fr.shape[:2]
            fr[int(box[1] * h) : int(box[3] * h), int(box[0] * w) : int(box[2] * w)] = bgr

        fill(PassMod.PASS_REWARD_TAB_COLOR_ROI, (45, 45, 45))
        fill(PassMod.PASS_TASK_TAB_COLOR_ROI, (234, 234, 234))
        fill(PassMod.PASS_CLAIM_BTN_COLOR_ROI, (148, 148, 150))

        self.assertEqual(PassMod.PassRewardTask._active_pass_tab(fr), "reward")
        self.assertFalse(PassMod.PassRewardTask._is_pass_claim_all_lit(fr))

        # 切换到任务 tab 选中 + 蓝色可用按钮
        fill(PassMod.PASS_REWARD_TAB_COLOR_ROI, (234, 234, 234))
        fill(PassMod.PASS_TASK_TAB_COLOR_ROI, (45, 45, 45))
        fill(PassMod.PASS_CLAIM_BTN_COLOR_ROI, (240, 140, 20))
        self.assertEqual(PassMod.PassRewardTask._active_pass_tab(fr), "task")
        self.assertTrue(PassMod.PassRewardTask._is_pass_claim_all_lit(fr))

    def test_event_story_waits_for_home_after_touch_and_uses_3d_roi(self) -> None:
        ev = EventMod.EventStoryTask()
        fr = _real_bg_frame()
        _set_frame(ev, fr)
        t = [0.0]
        ev._now = lambda: t[0]  # type: ignore[method-assign]
        ev._timed_sleep = lambda sec: t.__setitem__(0, t[0] + float(sec))  # type: ignore[method-assign]
        ev.sleep = lambda _s: None  # type: ignore[method-assign]

        clicks: list[str] = []
        ev.click_box = lambda b, *a, **kw: clicks.append(getattr(b, "name", ""))  # type: ignore[method-assign]

        state = {"touched": False, "checks": 0}

        def ev_ocr(box=None, match=None, **kw):
            bname = _box_name(box)
            if bname == "event_intro_touch" and not state["touched"]:
                state["touched"] = True
                return [_BoxHit("TOUCH TO CONTINUE")]
            if bname in ("event_home_hdr", "event_home_check") and state["touched"]:
                state["checks"] += 1
                if state["checks"] >= 5:
                    return [_BoxHit("活动地区")]
            if bname == "event_qiandao_entry_3d":
                return [_BoxHit("签到印章_3D")]
            return []

        ev.ocr = ev_ocr  # type: ignore[method-assign]
        ev._skip_event_intro_if_needed()
        self.assertIn("TOUCH TO CONTINUE", clicks)
        self.assertGreaterEqual(state["checks"], 5)

        ev._claim_checkin_and_missions()
        self.assertIn("签到印章_3D", clicks)


class DecemberFrameAuditTests(unittest.TestCase):
    def recorded_frame(self, index: str) -> np.ndarray:
        path = _AUDIT_FRAMES / f"{index}_1600x900.png"
        if not path.is_file():
            self.skipTest(f"录帧缺失：{path.name}")
        frame = image_io.read(path)
        self.assertIsNotNone(frame, f"读取失败：{path.name}")
        return frame

    @staticmethod
    def clock(task: BaseNikkeTask) -> list[float]:
        now = [0.0]
        task._now = lambda: now[0]
        task._timed_sleep = lambda sec: now.__setitem__(0, now[0] + sec)
        return now

    def test_outpost_free_requires_safe_button_on_recorded_frames(self) -> None:
        for index, is_paid in (("00049", False), ("00052", True)):
            with self.subTest(frame=index):
                task = OutpostMod.OutpostDefenseTask()
                frame = self.recorded_frame(index)
                task._peek_latest_frame = lambda: frame
                task.ensure_in_lobby = task.back_to_lobby = task.enter_page = Mock(return_value=True)
                task._open_wipe_out_dialog = Mock(return_value=True)
                task.find_feature_in_roi = Mock(return_value=None)
                task.confirm_click_ocr = Mock(return_value=True)
                task.click_ocr = Mock(return_value=False)
                task.dismiss_popups_until_clear = Mock()
                task._claim_wipe_out_reward = Mock()

                button = [_BoxHit("进行歼灭")]
                text = [_BoxHit("(每日首次免费，战斗经验值除外)"), _BoxHit("今日剩余次数 11")]
                if is_paid:
                    button.insert(0, _BoxHit("50"))
                    text[-1] = _BoxHit("今日剩余次数 10")
                reads = {
                    "wipe_out_cost_button": button,
                    "wipe_out_free_check": text,
                    "outpost_no_time_reward": [_BoxHit("目前没有获得")],
                }
                task.ocr_in_roi = lambda box, match=None, name="": task._filter_ocr_hits(reads.get(name, []), match)
                self.assertEqual(task._wipe_button_has_cost_badge(frame), is_paid)
                self.assertEqual(task._has_diamond_wipe_cost(), is_paid)
                self.assertTrue(task.run())
                if is_paid:
                    task.confirm_click_ocr.assert_not_called()
                    self.assertIn("wipe_out_cancel_non_free", [item.kwargs["name"] for item in task.click_ocr.call_args_list])
                    button.pop(0)
                    self.assertTrue(task._has_diamond_wipe_cost())  # 金额 OCR 漏读时，图标和费用底板仍能拦截
                else:
                    task.confirm_click_ocr.assert_called_once_with(
                        "确认免费一举歼灭", OutpostMod._WIPE_EXECUTE_LABELS, NikkeROI.OUTPOST_WIPE_OUT_SPENDZUAN,
                        harmless=False, wait_after=0.8, name="wipe_out_confirm",
                    )
                    task._claim_wipe_out_reward.assert_called_once()
                    task.confirm_click_ocr.reset_mock()
                    task.confirm_click_ocr.return_value = False
                    self.assertTrue(task.run())
                    task.confirm_click_ocr.assert_called_once()  # 即使画面反馈未能确认，也不补按
                    button.insert(0, _BoxHit("5"))
                    self.assertFalse(task._has_free_wipe_label())
                    button.insert(0, _BoxHit("70"))
                    task._peek_latest_frame = lambda: None
                    self.assertTrue(task._has_diamond_wipe_cost())  # 按钮数字本身足以拦截

    def test_outpost_diamond_confirmation_ignores_recorded_disclaimer(self) -> None:
        task = OutpostMod.OutpostDefenseTask()
        frame = self.recorded_frame("00053")
        task._peek_latest_frame = lambda: frame
        static = [
            _BoxHit("是否消耗珠宝进行一举歼灭？"), _BoxHit("优先扣除免费珠宝。"),
            _BoxHit("免费珠宝不足时，"), _BoxHit("自动扣除付费珠宝。"),
        ]
        task.ocr_in_roi = Mock(return_value=static)
        self.assertFalse(task._has_diamond_insufficient_notice("outpost_diamond_insufficient"))
        task.ocr_in_roi.assert_called_once_with(
            NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND, name="outpost_diamond_insufficient",
        )
        task._open_wipe_out_dialog = Mock(return_value=True)
        task.confirm_click_ocr = Mock(return_value=True)
        task.click_ocr = Mock(return_value=True)
        task._claim_wipe_out_reward = Mock()
        for notice in ("", "免费珠宝不足", "付费珠宝不足", "珠宝不足"):
            with self.subTest(notice=notice):
                task.confirm_click_ocr.reset_mock()
                task._claim_wipe_out_reward.reset_mock()

                def read(box, match=None, name=""):
                    if box != NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND:
                        return []
                    hits = static + ([_BoxHit(notice)] if name.endswith("_after") and notice else [])
                    return task._filter_ocr_hits(hits, match)

                task.ocr_in_roi = read
                task._run_diamond_wipe_out(1)
                confirmations = [item.kwargs["name"] for item in task.confirm_click_ocr.call_args_list]
                self.assertEqual("outpost_diamond_confirm_ok" in confirmations, not notice)
                self.assertEqual(task._claim_wipe_out_reward.called, not notice)

    def _wire_outpost_diamond_io(self, task, *, ocr_fn, on_click=None):
        state = {"now": 0.0, "clicks": [], "infos": [], "warnings": []}
        task._now = lambda: state["now"]

        def sleep(sec: float) -> None:
            state["now"] += float(sec)

        task._timed_sleep = sleep
        task._wait_step = lambda s=0.5: sleep(s)
        task.capture_frame = lambda: None
        task._peek_latest_frame = lambda: None
        task.watch_frame = lambda fr=None, **_kw: fr
        task.notify_pressed = lambda *_a, **_kw: None
        task.notify_progress = lambda *_a, **_kw: None
        task.dismiss_transient_popups = Mock(return_value=0)
        task._open_wipe_out_dialog = Mock(return_value=True)
        task.log_info = lambda message, notify=False: state["infos"].append(str(message))
        task.log_warning = lambda message, notify=False: state["warnings"].append(str(message))
        task.ocr_in_roi = lambda box, match=None, name="": task._filter_ocr_hits(ocr_fn(box, name), match)

        def click_box(box, *_a, **_kw):
            box_name = str(getattr(box, "name", box))
            state["clicks"].append(box_name)
            if on_click is not None:
                on_click(box_name)

        task.click_box = click_box
        return state

    def test_outpost_diamond_delayed_confirm_uses_determine_button_fallback(self) -> None:
        task = OutpostMod.OutpostDefenseTask()
        st = {
            "exec_clicked": False,
            "dialog_visible": False,
            "polls_after_exec": 0,
            "dont_show_checked": False,
            "claim_visible": False,
        }
        dialog_hints = [_BoxHit("是否消耗珠宝进行一举歼灭？"), _BoxHit("今日不再显示")]
        claim_box = (0.20, 0.20, 0.80, 0.88)

        def ocr(box, name):
            if box == NikkeROI.OUTPOST_WIPE_OUT_EXECUTE:
                return [_BoxHit("进行歼灭")] if not st["exec_clicked"] else []
            if box == NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND:
                return dialog_hints if st["dialog_visible"] else []
            if box == NikkeROI.POPUP_CENTER_DIALOG:
                return dialog_hints if st["dialog_visible"] else []
            if box == NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_OK:
                return []  # 确认按钮位置偏离主 ROI，只能通过右下安全区命中
            if box == OutpostMod._WIPE_DIAMOND_CONFIRM_FALLBACK_ROI:
                return [_BoxHit("确定")] if st["dialog_visible"] else []
            if box == claim_box:
                return [_BoxHit("点击领取奖励")] if st["claim_visible"] else []
            return []

        state = self._wire_outpost_diamond_io(task, ocr_fn=ocr)
        base_sleep = task._timed_sleep

        def sleep(sec: float) -> None:
            base_sleep(sec)
            if st["exec_clicked"] and not st["dialog_visible"] and not st["claim_visible"]:
                st["polls_after_exec"] += 1
                if st["polls_after_exec"] >= 2:  # 二次确认弹窗延迟 2 次轮询后出现
                    st["dialog_visible"] = True

        task._timed_sleep = sleep
        task._wait_step = lambda s=0.5: sleep(s)

        def on_click(box_name: str) -> None:
            if box_name == "进行歼灭":
                st["exec_clicked"] = True
            elif box_name == "今日不再显示":
                st["dont_show_checked"] = True
            elif box_name == "确定":
                st["dialog_visible"] = False
                st["claim_visible"] = True
            elif box_name == "点击领取奖励":
                st["claim_visible"] = False

        # 重新绑定 click_box 以挂接状态机回调
        def click_box(box, *_a, **_kw):
            box_name = str(getattr(box, "name", box))
            state["clicks"].append(box_name)
            on_click(box_name)

        task.click_box = click_box
        task._run_diamond_wipe_out(1)

        self.assertTrue(st["dont_show_checked"])
        self.assertIn("确定", state["clicks"])
        self.assertIn("点击领取奖励", state["clicks"])
        self.assertIn("已完成第 1/1 次钻石一举歼灭", state["infos"])
        self.assertEqual(state["warnings"], [])

    def test_outpost_diamond_unclickable_confirm_does_not_report_completion(self) -> None:
        task = OutpostMod.OutpostDefenseTask()
        st = {"exec_clicked": False, "dialog_visible": False}
        dialog_hits = [_BoxHit("是否消耗珠宝进行一举歼灭？"), _BoxHit("取消")]

        def ocr(box, name):
            if box == NikkeROI.OUTPOST_WIPE_OUT_EXECUTE:
                return [_BoxHit("进行歼灭")] if not st["exec_clicked"] else []
            if box in (NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_DIAMOND, NikkeROI.POPUP_CENTER_DIALOG):
                return dialog_hits if st["dialog_visible"] else []
            return []

        def on_click(box_name: str) -> None:
            if box_name == "进行歼灭":
                st["exec_clicked"] = True
                st["dialog_visible"] = True
            elif box_name == "取消":
                st["dialog_visible"] = False

        state = self._wire_outpost_diamond_io(task, ocr_fn=ocr, on_click=on_click)
        task._run_diamond_wipe_out(2)

        self.assertFalse(any("已完成" in info for info in state["infos"]))
        self.assertTrue(any("未能点击" in warn for warn in state["warnings"]))
        self.assertEqual(state["clicks"].count("进行歼灭"), 1)
        self.assertIn("取消", state["clicks"])
        self.assertNotIn("点击领取奖励", state["clicks"])

    def test_outpost_diamond_claim_screen_directly_after_execute(self) -> None:
        task = OutpostMod.OutpostDefenseTask()
        st = {"exec_clicked": False, "claim_visible": False}
        claim_box = (0.20, 0.20, 0.80, 0.88)

        def ocr(box, name):
            if box == NikkeROI.OUTPOST_WIPE_OUT_EXECUTE:
                return [_BoxHit("进行歼灭")] if not st["exec_clicked"] else []
            if box == claim_box:
                return [_BoxHit("点击领取奖励")] if st["claim_visible"] else []
            return []

        def on_click(box_name: str) -> None:
            if box_name == "进行歼灭":
                st["exec_clicked"] = True
                st["claim_visible"] = True
            elif box_name == "点击领取奖励":
                st["claim_visible"] = False

        state = self._wire_outpost_diamond_io(task, ocr_fn=ocr, on_click=on_click)
        task._run_diamond_wipe_out(1)

        self.assertIn("进行歼灭", state["clicks"])
        self.assertIn("点击领取奖励", state["clicks"])
        self.assertIn("已完成第 1/1 次钻石一举歼灭", state["infos"])
        self.assertEqual(state["warnings"], [])

    def test_outpost_diamond_center_dialog_fallback_requires_confirm_and_cancel(self) -> None:
        task = OutpostMod.OutpostDefenseTask()
        st = {"exec_clicked": False, "dialog_visible": False, "claim_visible": False}
        claim_box = (0.20, 0.20, 0.80, 0.88)

        def ocr(box, name):
            if box == NikkeROI.OUTPOST_WIPE_OUT_EXECUTE:
                return [_BoxHit("进行歼灭")] if not st["exec_clicked"] else []
            if box == NikkeROI.POPUP_CENTER_DIALOG:
                if st["dialog_visible"]:
                    return [_BoxHit("是否消耗珠宝"), _BoxHit("确认"), _BoxHit("取消")]
                return []
            if box == NikkeROI.OUTPOST_WIPE_OUT_CONFIRM_OK:
                return [_BoxHit("确认")] if st["dialog_visible"] else []
            if box == claim_box:
                return [_BoxHit("点击领取奖励")] if st["claim_visible"] else []
            return []

        def on_click(box_name: str) -> None:
            if box_name == "进行歼灭":
                st["exec_clicked"] = True
                st["dialog_visible"] = True
            elif box_name == "确认":
                st["dialog_visible"] = False
                st["claim_visible"] = True
            elif box_name == "点击领取奖励":
                st["claim_visible"] = False

        state = self._wire_outpost_diamond_io(task, ocr_fn=ocr, on_click=on_click)
        task._run_diamond_wipe_out(1)

        self.assertIn("确认", state["clicks"])
        self.assertIn("点击领取奖励", state["clicks"])
        self.assertIn("已完成第 1/1 次钻石一举歼灭", state["infos"])
        self.assertEqual(state["warnings"], [])

    def test_enter_page_preserves_target_and_other_business_modals(self) -> None:
        task = BaseNikkeTask()
        latest = ["old"]
        task.capture_frame = lambda: "old"
        task._peek_latest_frame = lambda: latest[0]
        task._peek_common_popup = Mock(return_value=True)
        task._is_known_business_modal = Mock(return_value=True)
        task.handle_common_popups = Mock(return_value=True)

        def look(_label, nexts, *_args):
            popup = next(item for item in nexts if item.name == "弹窗遮挡")
            latest[0] = "target"
            self.assertFalse(popup.seen("old"))
            task._peek_common_popup.assert_not_called()
            latest[0] = "old"
            self.assertTrue(popup.seen("old"))
            latest[0] = "target"
            self.assertFalse(popup.then("old"))
            task.handle_common_popups.assert_not_called()
            latest[0] = None
            self.assertFalse(popup.then("target"))
            self.assertTrue(popup.then("old"))
            task._is_known_business_modal.return_value = False
            self.assertTrue(popup.then("old"))
            return True, "outpost_defense"

        with patch("yes_nk.utils.press_next._look", side_effect=look):
            result = task.enter_page("outpost_defense", lambda: True, lambda fr: fr == "target", handle_popups=True)
        self.assertTrue(result)
        self.assertEqual(task.handle_common_popups.call_args_list, [call(close_any_x=False), call(close_any_x=True)])

    def test_special_arena_clicks_cat_and_refreshes_before_retrying(self) -> None:
        arena = ArenaMod.ArenaTask()
        _set_frame(arena, self.recorded_frame("00318"))
        self.clock(arena)
        arena._special_modal_visible = Mock(side_effect=[False, False, False, False, True])
        arena.click_relative = Mock()
        arena.click_ocr = Mock()
        arena.watch_frame = Mock(wraps=arena.watch_frame)
        self.assertTrue(arena._open_special_reward_modal())
        self.assertEqual(arena.click_relative.call_args_list, [
            call(0.50, 0.22), call(*arena._box_center(ArenaMod._ARENA_SPECIAL_REWARD_TRIGGER_BOX)),
        ])
        self.assertEqual(arena.watch_frame.call_count, 4)
        arena.click_ocr.assert_not_called()

    def test_special_arena_marks_done_only_after_reward_modal_is_checked(self) -> None:
        for opened in (False, True):
            with self.subTest(opened=opened):
                arena = ArenaMod.ArenaTask()
                arena._click_entry_race_closed = Mock(return_value=(True, False))
                arena._is_season_closed = Mock(return_value=False)
                arena._has_real_frame = Mock(return_value=True)
                arena._open_special_reward_modal = Mock(return_value=opened)
                arena._special_modal_visible = Mock(return_value=False)
                arena._is_special_claim_btn_lit = Mock(return_value=False)
                arena._find_any_popup_close_x = Mock(return_value=None)
                arena.click_ocr = Mock(return_value=True)
                arena._exit_sub_arena = Mock()
                arena.mark_period_done = Mock()
                arena._log_warn = Mock()
                arena._run_special_arena()
                if opened:
                    arena.mark_period_done.assert_called_once_with("arena_special", "day")
                else:
                    arena.mark_period_done.assert_not_called()
                    arena._log_warn.assert_called_once()
                arena._exit_sub_arena.assert_called_once()

    def test_arena_skips_popup_and_list_ocr_on_recorded_loading_frame(self) -> None:
        arena = ArenaMod.ArenaTask()
        now = self.clock(arena)
        loading = self.recorded_frame("00330")
        ready = _real_bg_frame()
        ready[260:] = 180
        arena.detect_loading_sign = Mock(return_value="")
        self.assertTrue(arena.is_loading_screen(loading))
        arena.capture_frame = arena._peek_latest_frame = lambda: loading if now[0] < 30.0 else ready
        arena.dismiss_transient_popups = Mock()

        def read(*args, **kwargs):
            self.assertGreaterEqual(now[0], 30.0)
            return True

        arena.has_ocr = Mock(side_effect=read)
        arena._wait_opponent_list_ready(NikkeROI.ARENA_OPPONENT_SLOTS[2], 2)
        arena.has_ocr.assert_called_once()
        arena.dismiss_transient_popups.assert_not_called()

        for at_hub in (True, False):
            with self.subTest(at_hub=at_hub):
                now[0] = 0.0
                arena._is_arena_hub = Mock(side_effect=lambda: read() and at_hub)
                arena.enter_page = Mock()
                arena._exit_sub_arena()
                arena._is_arena_hub.assert_called_once()
                if at_hub:
                    arena.enter_page.assert_not_called()
                else:
                    self.assertEqual(arena.enter_page.call_args.kwargs["timeout"], 10.0)

    def test_pass_claim_button_states_from_recorded_frames(self) -> None:
        for index, expected in (("00383", True), ("00389", False), ("00412", True), ("00413", True)):
            with self.subTest(frame=index):
                self.assertIs(PassMod.PassRewardTask._is_pass_claim_all_lit(self.recorded_frame(index)), expected)

    def test_pass_tab_switch_uses_fresh_capture(self) -> None:
        task = PassMod.PassRewardTask()
        stale, fresh = _real_bg_frame(), _real_bg_frame()
        task._peek_latest_frame = Mock(return_value=stale)
        task.capture_frame = Mock(return_value=fresh)
        task.confirm_click_ocr = Mock(return_value=True)
        task._active_pass_tab = Mock(side_effect=lambda fr: "reward" if fr is fresh else "task")
        self.assertTrue(task._switch_pass_tab("reward", "切换通行证奖励页", ["奖励"]))
        task.capture_frame.assert_called_once()
        task.confirm_click_ocr.assert_called_once()

    def test_recruit_checks_final_page_and_rejects_ticket_or_jewel_text(self) -> None:
        task = RecruitMod.SocialRecruitTask()
        task.config["切换卡池最大翻页次数"] = 2
        task.ensure_in_lobby = task.back_to_lobby = Mock(return_value=True)
        task.enter_page = lambda *args, target_check, **kwargs: target_check(None)
        task._is_current_banner_social = Mock(return_value=False)
        task._finish_recruit_animation = Mock()
        task._wait_step = Mock()
        task.click_box = Mock()
        checked: list[int] = []
        pages = [0]

        def switch(*args, **kwargs):
            pages[0] += 1
            return True

        def read(box, match=None, name=""):
            if name == "recruit_daily_free":
                self.assertEqual(box, RecruitMod.RECRUIT_DAILY_FREE_ROI)
                self.assertEqual(match, ["每日免费1次", "每日免费"])
                checked.append(pages[0])
                return [
                    _BoxHit("每日免费1次 x 1"), _BoxHit("每日免费1次 X10"),
                    _BoxHit("每日免费1次 ×1"), _BoxHit("每日免费1次 × 10"),
                    _BoxHit("每日免费1次 珠宝"), _BoxHit("每日免费1次 rmb"),
                ] + ([_BoxHit("每日免费1次")] if pages[0] == 2 else [])
            if name == "recruit_page_check":
                return task._filter_ocr_hits([_BoxHit("招募1名")], match)
            return []

        task.confirm_click_feature_or_ocr = Mock(side_effect=switch)
        task.confirm_click_ocr = Mock()
        task.ocr_in_roi = read
        self.assertTrue(task.run())
        self.assertEqual(checked, [0, 1, 2])
        self.assertEqual(task.confirm_click_feature_or_ocr.call_count, 2)
        task.click_box.assert_called_once_with(_BoxHit("每日免费1次"))
        task.confirm_click_ocr.assert_not_called()

    def test_recruit_uses_cn_labels_after_free_pull_when_social_is_enabled(self) -> None:
        for single in (True, False):
            with self.subTest(single=single):
                task = RecruitMod.SocialRecruitTask()
                task.config["每日免费单抽后仍抽社交点"] = True
                task.config["切换卡池最大翻页次数"] = 1
                task.config["仅执行单抽 (10 社交点)"] = single
                task.ensure_in_lobby = task.enter_page = task.back_to_lobby = Mock(return_value=True)
                task._try_daily_free_recruit = Mock(return_value=True)
                task._is_current_banner_social = Mock(side_effect=[False, True])
                task.confirm_click_feature_or_ocr = Mock(side_effect=lambda label, *a, **kw: "切换" in label)
                task.confirm_click_ocr = Mock(return_value=True)
                task._finish_recruit_animation = Mock()
                self.assertTrue(task.run())
                task._try_daily_free_recruit.assert_called_once()
                self.assertIn("招募1名" if single else "招募10名", task.confirm_click_ocr.call_args.args[1])
                task._finish_recruit_animation.assert_called_once()

    def test_recruit_uses_one_ocr_per_animation_region_and_banner(self) -> None:
        task = RecruitMod.SocialRecruitTask()
        _set_frame(task, _real_bg_frame())
        task._frame_cache_enabled = True
        task.roi = _pixel_roi
        task.click_ocr = Mock(return_value=False)
        task.dismiss_popups_until_clear = Mock()
        clicks = task.click_ocr
        task.ocr = Mock(side_effect=lambda box, **kw: [_BoxHit("招募10名")] if box.name == "recruit_page_check" else [])
        task._finish_recruit_animation()
        self.assertEqual([item.kwargs["name"] for item in clicks.call_args_list], ["recruit_skip", "recruit_confirm"])

        task.ocr = Mock(return_value=[_BoxHit("限定活动", 300, 500), _BoxHit("社交点数招募", 710, 650)])
        self.assertTrue(task._is_current_banner_social())
        task.ocr.assert_called_once()

    def test_dispatch_waits_for_facilities_and_accepts_bottom_bulletin(self) -> None:
        task = DispatchMod.DispatchTask()
        task.config["清理每周突发剧情"] = True
        loading = self.recorded_frame("00330")
        outpost = self.recorded_frame("00067")
        frame = [loading]
        task._peek_latest_frame = lambda: frame[0]
        task.in_lobby = Mock(side_effect=[True, False])
        task.is_period_done = Mock(return_value=False)
        task.find_feature_in_roi = Mock(return_value=None)
        task.mark_period_done = Mock()
        task.ocr_in_roi_upscaled = Mock(return_value=[_BoxHit("0/5")])

        def ocr(box, match=None, name=""):
            if frame[0] is outpost and box == DispatchMod._OUTPOST_FACILITIES_ROI:
                return task._filter_ocr_hits([_BoxHit("指挥中心"), _BoxHit("派遣公告栏")], match)
            return []

        task.ocr_in_roi = ocr

        def enter(*args, target_check, timeout, **kwargs):
            self.assertEqual(timeout, 16.0)
            self.assertFalse(target_check(loading))
            task.ocr_in_roi_upscaled.assert_not_called()
            frame[0] = outpost
            self.assertTrue(target_check(outpost))
            self.assertTrue(task._outpost_bulletin_visible())
            return True

        task.enter_page = enter
        self.assertEqual(task._run_brief_encounter(), 0)
        task.mark_period_done.assert_called_once_with("brief_encounter", "week")

    def test_dispatch_requires_story_progress_even_with_gray_bubble(self) -> None:
        cases = ((False, False, "1/5", 0), (True, False, "1/5", 1), (False, True, "1/5", 1), (False, False, "0/5", 1))
        for confirmed, skipped, next_count, expected in cases:
            with self.subTest(confirmed=confirmed, skipped=skipped, next_count=next_count):
                task = DispatchMod.DispatchTask()
                task.config["清理每周突发剧情"] = True
                _set_frame(task, _real_bg_frame())
                task.in_lobby = task.is_period_done = Mock(return_value=False)
                task.mark_period_done = Mock()
                task.is_box_colorful = Mock(side_effect=AssertionError("突发剧情气泡可以是灰色"))
                task._wait_step = task.click_relative = task.dismiss_transient_popups = Mock()
                task._find_any_popup_close_x = Mock(return_value=None)
                task.confirm_click_ocr = Mock(return_value=confirmed)
                task.ocr_in_roi_upscaled = Mock(side_effect=[[_BoxHit("1/5")], [_BoxHit(next_count)]])
                skip_results = iter((skipped, False))
                task.click_ocr = Mock(side_effect=lambda *a, name, **kw: next(skip_results) if name == "brief_story_skip" else False)
                self.assertEqual(task._run_brief_encounter(), expected)
                self.assertEqual(task.click_ocr.call_args_list[0].kwargs["name"], "brief_bubble_click")
                self.assertEqual(task.mark_period_done.called, bool(expected))

    def test_stepup_tab_roi_and_single_card_soldout_or_paid_guard(self) -> None:
        self.assertEqual(CashMod.PAYSHOP_SUB_TABS_ROI[2], 0.58)
        for card_status in ("售罄", "已购买", "0 / 1", "¥6", "100珠宝", "1/1"):
            with self.subTest(card_status=card_status):
                task = CashMod.CashShopFreeTask()
                task.is_period_done = Mock(return_value=False)
                task.confirm_click_ocr = Mock(return_value=True)
                task._wait_step = task._claim_reward_popup = task.mark_period_done = Mock()
                task.click_box = Mock()
                task.ocr_in_roi = lambda box, match=None, name="": (
                    [_BoxHit("STEP\t UP礼食")] if box == CashMod.PAYSHOP_SUB_TABS_ROI
                    else [_BoxHit(card_status), _BoxHit("免费")] if box == CashMod.PAYSHOP_FREE_CARD_ROI
                    else []
                )
                available = card_status == "1/1"
                self.assertEqual(task._claim_stepup_free_pack(), int(available))
                self.assertEqual(task.confirm_click_ocr.call_args.args[1], ["STEP UP", "STEPUP", "STEP", "阶梯", "步进"])
                self.assertEqual(task.click_box.called, available)

    def test_login_customer_center_requires_six_unauthed_rounds(self) -> None:
        for anchor in ("登出", "微信区", "QQ区", "服务器", ""):
            with self.subTest(anchor=anchor):
                task = LoginMod.AutoLoginTask()
                task.config["清理每日签到与限时礼包弹窗"] = False
                task._wait_step = Mock()
                task._check_fatal_login_state = Mock(return_value=None)
                task._handle_hot_update = task._handle_login_notice = Mock(return_value=False)
                task._click_login_start_prompt = Mock(return_value=False)
                task.in_lobby = Mock(side_effect=[False] * 7 + [True])
                task.ensure_in_lobby = Mock(return_value=False)
                task.capture_frame = Mock(return_value=None)
                task.ocr_in_roi = Mock(side_effect=lambda box, match=None, name="": (
                    [_BoxHit("客户中心"), _BoxHit(anchor if anchor == "登出" else "公告")]
                    if name == "login_customer_center"
                    else task._filter_ocr_hits([_BoxHit(anchor)], match)
                ))
                self.assertEqual(task.run(), bool(anchor))
                if not anchor:
                    self.assertIn("未登录", task._why)
                    self.assertEqual(task._wait_step.call_count, 5)

    def test_login_sync_and_fading_start_prompt(self) -> None:
        task = LoginMod.AutoLoginTask()
        task.is_loading_screen = Mock(return_value=False)
        task._wait_step = Mock()
        task.click_box = Mock()
        for text in ("自动登录成功", "自动登录", "连接服务器", "[3/10]"):
            with self.subTest(sync=text):
                task.ocr_in_roi = lambda box, match=None, name="": task._filter_ocr_hits([_BoxHit(text)], match)
                self.assertTrue(task._is_login_sync_screen(_real_bg_frame()))
        for text in ("京击开始", "点击开"):
            with self.subTest(prompt=text):
                task.click_box.reset_mock()
                options = [_BoxHit("未成年实名注册后方可进入游戏"), _BoxHit("请先阅读并同意游戏条款完成实名认证然后进入游戏"), _BoxHit(text)]
                task.ocr_in_roi = lambda box, match=None, name="": task._filter_ocr_hits(options, match)
                self.assertTrue(task._click_login_start_prompt())
                task.click_box.assert_called_once_with(options[-1])

    def test_login_skips_gray_checkin_button_on_recorded_frame(self) -> None:
        task = LoginMod.AutoLoginTask()
        _set_frame(task, self.recorded_frame("00020"))
        hit = _BoxHit("全部领取", x=768, y=704, width=65, height=21)
        task.ocr_in_roi = lambda box, match=None, name="": [hit] if name == "login_checkin_claim" else []
        task.confirm_click_ocr = Mock(return_value=True)
        task.handle_common_popups = Mock(return_value=True)
        self.assertTrue(task._is_login_checkin_disabled(hit, task._peek_latest_frame()))
        self.assertTrue(task._handle_post_login_overlays())
        task.confirm_click_ocr.assert_not_called()
        task.handle_common_popups.assert_called_once()

    def test_batch_advise_waits_for_popup_or_lower_quota(self) -> None:
        for settles_with_popup in (True, False):
            with self.subTest(settles_with_popup=settles_with_popup):
                task = AdviseMod.AdviseGiftTask()
                _set_frame(task, _real_bg_frame())
                now = self.clock(task)
                task.has_ocr = Mock(return_value=False)
                task.confirm_click_feature_or_ocr = Mock(return_value=True)
                task.dismiss_transient_popups = Mock()
                task.click_ocr = Mock(side_effect=lambda *a, name, **kw: (
                    name in ("advise_batch_entry", "advise_batch_dialog_btn")
                    or (name == "advise_batch_next" and settles_with_popup and now[0] >= 5.0)
                ))
                task.ocr_in_roi = lambda box, match=None, name="": (
                    [_BoxHit("咨询次数 10/10" if settles_with_popup or now[0] < 5.0 else "咨询次数 8 / 10")]
                    if name == "advise_quota_settled_peek" else []
                )
                self.assertEqual(task._run_batch_advise(), ("done", True))
                self.assertGreaterEqual(now[0], 5.0)
                self.assertLess(now[0], 5.5)

    def test_popup_ocr_snapshot_filters_centers_and_leaves_its_scope(self) -> None:
        task = BaseNikkeTask()
        frame = _real_bg_frame()
        _set_frame(task, frame)
        task._frame_cache_enabled = True
        task.roi = _pixel_roi
        left = (0.09995, 0.2, 0.45, 0.5)
        right = (0.5, 0.2, 0.7, 0.5)
        outside = (0.0, 0.2, 0.45, 0.5)
        left_hit = _BoxHit("左确认", 250, 250)
        right_hit = _BoxHit("右关闭", 900, 250)
        overlapping = _BoxHit("边缘确认", 715, 250)

        def ocr(*, box, threshold, **kwargs):
            if box.name == "common_popup_snapshot":
                self.assertIs(kwargs["frame"], frame)
                return [left_hit, right_hit, overlapping]
            return [_BoxHit(box.name)]

        def scan(**kwargs):
            task.ocr.assert_not_called()
            self.assertEqual(task.ocr_in_roi(left, re.compile("确认"), "left"), [left_hit])
            self.assertEqual(task.ocr_in_roi(right, ["关闭"], "right"), [right_hit])
            self.assertEqual(task.ocr_in_roi(outside, name="outside"), [_BoxHit("outside")])
            task.config["OCR 匹配阈值"] = 0.9
            self.assertEqual(task.ocr_in_roi(left, name="changed_threshold"), [_BoxHit("changed_threshold")])
            return False

        task.ocr = Mock(side_effect=ocr)
        task._handle_common_popups = scan
        self.assertFalse(task.handle_common_popups())
        self.assertIsNone(task._popup_ocr_snapshot)
        task.config["OCR 匹配阈值"] = 0.78
        self.assertEqual(task.ocr_in_roi(right, name="after_scope"), [_BoxHit("after_scope")])
        self.assertEqual(
            [item.kwargs["box"].name for item in task.ocr.call_args_list],
            ["common_popup_snapshot", "outside", "changed_threshold", "after_scope"],
        )

    def test_popup_ocr_snapshot_invalidates_on_click_or_new_frame_and_on_exception(self) -> None:
        for replace_frame in (False, True):
            with self.subTest(replace_frame=replace_frame):
                task = BaseNikkeTask()
                _set_frame(task, _real_bg_frame())
                task._frame_cache_enabled = True
                task.roi = _pixel_roi
                task.ocr = Mock(return_value=[])
                box = (0.2, 0.2, 0.4, 0.4)

                def scan(**kwargs):
                    task.ocr_in_roi(box, name="before")
                    if replace_frame:
                        _set_frame(task, _real_bg_frame())
                    else:
                        task._invalidate_frame_cache()
                    task.ocr_in_roi(box, name="after")
                    raise RuntimeError("popup scan interrupted")

                task._handle_common_popups = scan
                with self.assertRaisesRegex(RuntimeError, "popup scan interrupted"):
                    task.handle_common_popups()
                self.assertIsNone(task._popup_ocr_snapshot)
                self.assertEqual(
                    [item.kwargs["box"].name for item in task.ocr.call_args_list],
                    ["common_popup_snapshot", "after"],
                )

    def test_feature_lookup_skips_names_absent_from_local_coco(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "result.json"
            manifest.write_text(json.dumps({"categories": [{"id": 1, "name": "defined_feature"}]}), encoding="utf-8")
            task = BaseNikkeTask()
            feature_set = SimpleNamespace(
                width=1600, height=900, coco_json=manifest, feature_dict={}, feature_exists=Mock(return_value=True),
            )
            task.executor.feature_set = feature_set
            task.find_one = Mock(return_value=_BoxHit("defined_feature"))
            self.assertIsNone(task.find_feature_in_roi("absent_feature"))
            feature_set.feature_exists.assert_not_called()
            self.assertIsNotNone(task.find_feature_in_roi("defined_feature"))
            feature_set.feature_exists.assert_called_once_with("defined_feature")

    def test_lobby_near_miss_ignores_loading_copy_and_reports_short_anchor(self) -> None:
        task = BaseNikkeTask()
        task._find_any_popup_close_x = task.find_feature_in_roi = Mock(return_value=None)
        task.ocr_in_roi = Mock()
        with patch("yes_nk.tasks.BaseNikkeTask.near_miss.note") as note:
            for line in ("别忘了持续升级妮姬。", "妮姬，升级", "欢迎进入大厅请等待"):
                task.ocr_in_roi.return_value = [_BoxHit(line)]
                self.assertFalse(task.in_lobby())
            note.assert_not_called()
            task.ocr_in_roi.return_value = [_BoxHit("妮姬")]
            self.assertFalse(task.in_lobby())
            note.assert_called_once()

    def test_task_defaults_probe_enables_without_running_task_enable_hook(self) -> None:
        class SampleTask:
            def __init__(self):
                self.load_config()
                self.enable()
                self.description = "任务说明"
                self.default_config = {"已启用": self._enabled, "配置项": 3}

            def load_config(self):
                raise AssertionError("读取默认值不应加载任务配置")

            def enable(self):
                raise AssertionError("读取默认值不应运行任务启用钩子")

        self.assertEqual(
            task_config_store._inspect_task_defaults(SampleTask),
            ("任务说明", {"已启用": True, "配置项": 3}),
        )


if __name__ == "__main__":
    unittest.main()
