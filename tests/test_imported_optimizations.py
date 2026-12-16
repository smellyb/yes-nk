"""借鉴 NIKKEAutoScript / ok-nikke 全部优化模块的完整单元测试（无副作用，不改动实机配置与注册表）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

from yes_nk.compat import auto_hdr_registry, ocr_memory, windows_graphics
from yes_nk.interaction.synthetic_touch import to_virtual_screen_coord
from yes_nk.scene.NikkeScene import INTERRUPT_KEYWORDS, NikkeROI
from yes_nk.tasks import AdviseGiftTask as AdviseMod
from yes_nk.tasks import ArenaTask as ArenaMod
from yes_nk.tasks import CashShopFreeTask as CashMod
from yes_nk.tasks import DailyTask as DailyMod
from yes_nk.tasks import DispatchTask as DispatchMod
from yes_nk.tasks import EventStoryTask as EventMod
from yes_nk.tasks import NKDiagnosisTask as DiagMod
from yes_nk.tasks import PassRewardTask as PassMod
from yes_nk.tasks import ShopTask as ShopMod
from yes_nk.tasks import run_history
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
from yes_nk.utils.advise_db import AdviseAnswerDB, matches_nickname_placeholder, normalize_text
from yes_nk.utils.click_guard import ClickLoopError, ClickLoopGuard
from yes_nk.utils.event_stage_parser import (
    ocr_tiles,
    parse_stage_rows,
    stage_id_candidates,
)
from yes_nk.utils.frozen_screen import FrozenScreen
from yes_nk.utils.ocr_scale import (
    BAND_HEIGHT_STEP,
    TILE_LIMIT,
    UPSCALE_MAX,
    compute_ocr_upscale,
    map_crop_box_to_frame,
    quantize_band_height,
    screen_scale,
)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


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


class ImportedOptimizationsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        run_history.set_default_path(self.tmp_path / "task_run_history.json")

    def tearDown(self) -> None:
        run_history.set_default_path(None)
        self._tmp.cleanup()

    def test_cn_server_guarantees_preserved(self) -> None:
        self.assertEqual(run_history.DAILY_REFRESH_HOUR, 4)
        self.assertEqual(len(DailyMod.ALL_PIPELINE_SPECS), 22)
        arena = ArenaMod.ArenaTask()
        self.assertEqual(arena.default_config["新人竞技场对手策略"], "固定最后一名")
        self.assertEqual(arena.default_config["新人竞技场优先对手位(1-3)"], 3)

    # 1. Advise DB + AdviseGiftTask
    def test_advise_db_four_tiers_and_bundled_dataset(self) -> None:
        self.assertEqual(normalize_text(" 喝一杯，咖啡！ "), "喝一杯咖啡")
        self.assertTrue(matches_nickname_placeholder("去见指挥官吧。", "去见{AccountData.NickName}吧。"))
        self.assertFalse(matches_nickname_placeholder("去见拉毗吧。", "完全不匹配的模板"))

        sample_json = self.tmp_path / "advise_sample.json"
        sample_json.write_text(
            json.dumps(
                {
                    "characters": {
                        "拉毗": [
                            {"good": ["正面回答A"], "bad": ["错误回答A"]},
                            {"good": ["好答案B"], "bad": ["必错项B"]},
                            {"good": ["精确好答案C", "和{AccountData.NickName}一起喝茶"], "bad": []},
                            {"good": ["明天一起在前哨基地训练吧"], "bad": ["完全不训练去睡觉"]},
                        ]
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        db = AdviseAnswerDB(sample_json)
        self.assertEqual(db.choose_best_option("拉毗", ["错误回答A", "正面回答A"]), (1, "exact_pair"))
        self.assertEqual(db.choose_best_option("拉毗", ["必错项B", "陌生改版句式"]), (1, "bad_elimination"))
        self.assertEqual(db.choose_best_option("拉毗", ["废话", "精确好答案C"]), (1, "exact_good"))
        self.assertEqual(db.choose_best_option("拉毗", ["毫无关联", "和指挥官一起喝茶"]), (1, "exact_good"))
        self.assertEqual(db.choose_best_option("拉毗", ["今天去睡觉吧", "明天一起在前哨基地里训练"]), (1, "fuzzy"))

        bundled = AdviseAnswerDB()
        self.assertGreaterEqual(bundled.character_count, 170)
        total_entries = sum(
            len(v) for v in json.loads(bundled.path.read_text(encoding="utf-8"))["characters"].values()
        )
        self.assertGreaterEqual(total_entries, 3500)

    def test_advise_gift_task_count_cluster_and_db_choice(self) -> None:
        m = AdviseMod._ADVISE_COUNT_PATTERN.search("剩余 O/1O 次")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1).replace("O", "0"), "0")
        self.assertTrue(AdviseMod.AdviseGiftTask._is_zero_quota_text("O/10"))

        hits = [
            _BoxHit("自动", x=100, y=50, height=20),
            _BoxHit("第一句第一行", x=300, y=420, height=22),
            _BoxHit("第一句第二行", x=300, y=432, height=22),
            _BoxHit("第二句选项", x=300, y=560, height=22),
        ]
        grouped = AdviseMod.AdviseGiftTask._cluster_dialog_options(hits, frame_height=720.0)
        self.assertEqual([g[0] for g in grouped], ["第一句第一行第一句第二行", "第二句选项"])

        task = AdviseMod.AdviseGiftTask()
        task.sleep = lambda _s: None  # type: ignore[method-assign]
        task.config["优先使用快速咨询"] = False
        clicked_texts: list[str] = []
        state = {"confirmed": False, "answered": False}

        def fake_ocr(box=None, match=None, **kwargs):
            bname = _box_name(box)
            if bname == "advise_detail_char_name":
                return [_BoxHit("拉毗")]
            if bname == "normal_advise":
                return [_BoxHit("咨询")]
            if bname == "advise_confirm2_peek" or bname == "normal_advise_confirm2":
                return [_BoxHit("确认")]
            if bname == "advise_dialog_options" and state["confirmed"] and not state["answered"]:
                return [
                    _BoxHit("嗯，没错。", x=400, y=430, height=24),
                    _BoxHit("这应该只是一般常见的问题。", x=400, y=540, height=24),
                ]
            if bname == "advise_affinity_up" and state["answered"]:
                return [_BoxHit("好感度提升")]
            return []

        task.ocr = fake_ocr  # type: ignore[method-assign]
        task.find_one = lambda *a, **kw: None  # type: ignore[method-assign]

        def fake_click_box(b, *a, **kw):
            txt = getattr(b, "name", "")
            clicked_texts.append(txt)
            if txt == "确认":
                state["confirmed"] = True
            elif "问题" in txt or "没错" in txt:
                state["answered"] = True

        task.click_box = fake_click_box  # type: ignore[method-assign]
        sample_db = self.tmp_path / "rt_advise.json"
        sample_db.write_text(
            json.dumps(
                {"characters": {"拉毗": [{"good": ["这应该只是一般常见的问题。"], "bad": ["嗯，没错。"]}]}}
            ),
            encoding="utf-8",
        )
        with mock.patch.object(AdviseMod, "default_advise_db", return_value=AdviseAnswerDB(sample_db)):
            self.assertTrue(task._advise_single_character())
        self.assertIn("这应该只是一般常见的问题。", clicked_texts)
        self.assertNotIn("嗯，没错。", clicked_texts)

    # 2. ocr_scale
    def test_ocr_scale_functions(self) -> None:
        self.assertAlmostEqual(screen_scale(2560, 1440), 1.0)
        self.assertAlmostEqual(screen_scale(1920, 1080), 0.75)
        self.assertEqual(compute_ocr_upscale(120, 40, 2560, 1440), 1.0)
        factor_1080 = compute_ocr_upscale(200, 40, 1920, 1080)
        self.assertGreater(factor_1080, 1.0)
        self.assertLessEqual(factor_1080, UPSCALE_MAX)
        self.assertLessEqual(compute_ocr_upscale(800, 800, 1280, 720) * 800, UPSCALE_MAX * 800)
        self.assertGreaterEqual(TILE_LIMIT, 960)
        self.assertEqual(quantize_band_height(45, BAND_HEIGHT_STEP), 64)
        self.assertEqual(quantize_band_height(64, BAND_HEIGHT_STEP), 64)

        mapped = map_crop_box_to_frame(_BoxHit("txt", x=40, y=20, width=80, height=24), 100, 200, 2.0)
        self.assertEqual((mapped.x, mapped.y, mapped.width, mapped.height), (120, 210, 40, 12))

    # 3. ClickLoopGuard
    def test_click_loop_guard(self) -> None:
        guard = ClickLoopGuard(window=15, max_same=12, max_pair=6, enabled=True)
        for _ in range(11):
            guard.record("btn_a")
        with self.assertRaises(ClickLoopError) as ctx:
            guard.record("btn_a")
        self.assertIsInstance(ctx.exception, FrozenScreen)

        for _ in range(5):
            guard.record("btn_x")
            guard.record("btn_y")
        guard.record("btn_x")
        with self.assertRaises(ClickLoopError):
            guard.record("btn_y")

        guard.reset()
        guard.enabled = False
        for _ in range(20):
            guard.record("btn_a")

    # 4. run_history monthly & period helpers
    def test_run_history_month_boundary_and_clear(self) -> None:
        tz = timezone(timedelta(hours=8))
        before_reset = datetime(2026, 12, 1, 3, 30, tzinfo=tz).timestamp()
        after_reset = datetime(2026, 12, 1, 4, 30, tzinfo=tz).timestamp()
        nov_anchor = datetime(2026, 11, 1, 4, 0, tzinfo=tz).timestamp()
        dec_anchor = datetime(2026, 12, 1, 4, 0, tzinfo=tz).timestamp()
        self.assertEqual(run_history.month_start_ts(before_reset), nov_anchor)
        self.assertEqual(run_history.month_start_ts(after_reset), dec_anchor)

        store = run_history.default_store()
        store.record("period:shop_scrap", True, finished=before_reset)
        self.assertTrue(store.done_this_month("period:shop_scrap", now=before_reset))
        self.assertFalse(store.done_this_month("period:shop_scrap", now=after_reset))
        self.assertTrue(store.done_in_period("month", "period:shop_scrap", now=before_reset) if False else store.done_in_period("period:shop_scrap", "month", now=before_reset))

        store.record("period:a", True, finished=after_reset)
        store.record("period:b", True, finished=after_reset)
        self.assertTrue(store.clear_key("period:a"))
        self.assertFalse(store.clear_key("period:a"))
        self.assertEqual(store.clear_prefix("period:"), 2)

    # 5. BaseNikkeTask primitives
    def test_base_task_cache_upscale_colorful_race_blank_and_battle_interrupt(self) -> None:
        task = BaseNikkeTask()
        task.sleep = lambda _s: None  # type: ignore[method-assign]

        fr1 = np.full((720, 1280, 3), 120, dtype=np.uint8)
        fr2 = np.full((720, 1280, 3), 120, dtype=np.uint8)
        _set_frame(task, fr1)
        task._frame_cache_enabled = True
        ocr_calls = 0

        def count_ocr(*args, **kwargs):
            nonlocal ocr_calls
            ocr_calls += 1
            return [_BoxHit("测试文本", x=10, y=10, width=30, height=12)]

        task.ocr = count_ocr  # type: ignore[method-assign]
        self.assertEqual(len(task.ocr_in_roi((0.1, 0.1, 0.3, 0.3), match="测试")), 1)
        self.assertEqual(len(task.ocr_in_roi((0.1, 0.1, 0.3, 0.3), match="文本")), 1)
        self.assertEqual(ocr_calls, 1)  # 同帧缓存命中
        _set_frame(task, fr2)
        task.capture_frame()
        self.assertEqual(len(task.ocr_in_roi((0.1, 0.1, 0.3, 0.3), match="测试")), 1)
        self.assertEqual(ocr_calls, 2)

        # ocr_in_roi_upscaled
        task._force_upscaled_ocr = True
        seen_crop_shapes: list[tuple[int, ...]] = []

        def upscale_ocr(*args, **kwargs):
            crop = kwargs.get("frame")
            if crop is not None:
                seen_crop_shapes.append(crop.shape)
            return [_BoxHit("3/5", x=20, y=20, width=30, height=16)]

        task.ocr = upscale_ocr  # type: ignore[method-assign]
        uhits = task.ocr_in_roi_upscaled((0.1, 0.1, 0.3, 0.2), match="3/5", scale_factor=2.0, quantize_height=True)
        self.assertEqual(len(uhits), 1)
        self.assertTrue(seen_crop_shapes)
        self.assertEqual(seen_crop_shapes[0][0] % 64, 0)  # 32px quantized height * 2.0 scale

        # is_box_colorful
        self.assertIsNone(task.is_box_colorful((0.1, 0.1, 0.2, 0.2), frame=None))
        _set_frame(task, None)
        self.assertIsNone(task.is_box_colorful((0.1, 0.1, 0.2, 0.2)))
        mono = np.full((720, 1280, 3), 120, dtype=np.uint8)
        mono[0:20, 0:20] = 200
        self.assertFalse(task.is_box_colorful((0.2, 0.2, 0.4, 0.4), frame=mono))
        vivid = mono.copy()
        vivid[144:288, 256:512] = (240, 180, 20)
        self.assertTrue(task.is_box_colorful((0.2, 0.2, 0.4, 0.4), frame=vivid))

        # race_until & reclick
        ticks = {"n": 0, "reclicked": 0}

        def pred_win():
            ticks["n"] += 1
            return ticks["n"] >= 5

        key, val = task.race_until(
            {"win": pred_win, "never": lambda: False},
            timeout=3.0,
            reclick_fn=lambda: ticks.__setitem__("reclicked", ticks["reclicked"] + 1),
            reclick_at=0.25,
            poll_interval=0.1,
        )
        self.assertEqual((key, val), ("win", True))
        self.assertEqual(ticks["reclicked"], 1)

        # close_popup_by_blank
        blank_clicks: list[tuple[float, float]] = []
        task.click_relative = lambda x, y, *a, **kw: blank_clicks.append((x, y))  # type: ignore[method-assign]
        self.assertTrue(task.close_popup_by_blank(lambda: len(blank_clicks) >= 2, attempts=3, wait_timeout=0.3))
        self.assertEqual(len(blank_clicks), 2)

        # wait_battle_result interrupt sentinel
        task._frame_cache_enabled = False
        _set_frame(task, None)
        task.ocr = lambda box=None, match=None, **kw: (  # type: ignore[method-assign]
            [_BoxHit(INTERRUPT_KEYWORDS[0])]
            if _box_name(box) == "battle_interrupt_check"
            else []
        )
        ok, defeat = task.wait_battle_result("测试战斗中断", max_battle_seconds=5.0, check_interrupts=True)
        self.assertFalse(ok)
        self.assertFalse(defeat)

    # 6. ShopTask
    def test_shop_soldout_strip_race_duplicate_codes_and_scrap_currencies(self) -> None:
        shop = ShopMod.ShopTask()
        shop.sleep = lambda _s: None  # type: ignore[method-assign]
        fr = np.full((900, 1600, 3), 230, dtype=np.uint8)
        fr[0:20, 0:20] = 20
        box = ShopMod.ARENA_CODE_MANUAL_SLOTS[0][0]
        bh = box[3] - box[1]
        sy1, sy2 = int((box[1] + 0.36 * bh) * 900), int((box[1] + 0.55 * bh) * 900)
        sx1, sx2 = int(box[0] * 1600), int(box[2] * 1600)
        fr[sy1:sy2, sx1:sx2] = 40  # 仅 SOLD OUT 中腰暗带
        _set_frame(shop, fr)
        self.assertTrue(shop._is_shop_card_soldout_visual(box))

        # 竞速捕获资金不足
        shop._force_purchase_race = True
        shop.ocr = lambda box=None, match=None, **kw: (  # type: ignore[method-assign]
            [_BoxHit("购买")]
            if _box_name(box) == "shop_buy_confirm"
            else [_BoxHit("资金不足")]
            if _box_name(box) == "shop_insufficient_check"
            else []
        )
        ok_buy, insuf = shop._complete_dialog_purchase("竞速不足测试")
        self.assertFalse(ok_buy)
        self.assertTrue(insuf)

        # 竞技场商店同元素多格代码手册全部购买
        arena_shop = ShopMod.ShopTask()
        arena_shop.sleep = lambda _s: None  # type: ignore[method-assign]
        arena_shop.config["竞技场商店代码元素优先"] = "风压"
        arena_shop._force_arena_wide_slots = True
        arena_shop._switch_shop_tab = lambda *_a, **_kw: True  # type: ignore[method-assign]
        arena_shop._has_real_wide_frame = lambda: False  # type: ignore[method-assign]
        bought_labels: list[str] = []
        arena_shop._buy_arena_slot_box = lambda sbox, lbl, name: bought_labels.append(lbl) or (True, False)  # type: ignore[method-assign]

        def fake_elem_find(feat, box=None, **kw):
            if feat == "shop_code_feng" and box in (
                ShopMod.ARENA_CODE_MANUAL_SLOTS[0][0],
                ShopMod.ARENA_CODE_MANUAL_SLOTS[2][0],
            ):
                return _BoxHit(feat)
            return None

        arena_shop.find_feature_in_roi = fake_elem_find  # type: ignore[method-assign]
        self.assertEqual(arena_shop._scan_arena_shop(), 2)
        self.assertEqual(len(bought_labels), 2)

        # 废铁商店双货币隔离：core 用尽仍继续买 bone
        scrap = ShopMod.ShopTask()
        scrap.sleep = lambda _s: None  # type: ignore[method-assign]
        scrap._switch_shop_tab = lambda *_a, **_kw: True  # type: ignore[method-assign]
        scrap._has_real_wide_frame = lambda: False  # type: ignore[method-assign]
        scrap.find_feature_in_roi = lambda feat, box=None, **kw: _BoxHit(feat, x=100, y=300) if feat == "shop_scrap_diamond" else None  # type: ignore[method-assign]
        scrap.ocr_in_roi = lambda box, match=None, name="": (  # type: ignore[method-assign]
            [_BoxHit("优秀团队合作宝箱", x=220, y=300)] if "scrap_bone_" in name else []
        )
        scrap.enter_page = lambda *a, **kw: True  # type: ignore[method-assign]
        scrap_calls: list[str] = []

        def fake_complete(label, **_kw):
            scrap_calls.append(label)
            if "废铁珠宝" in label:
                return False, True  # core 货币不足
            return True, False  # bone 正常买入

        scrap._complete_dialog_purchase = fake_complete  # type: ignore[method-assign]
        self.assertEqual(scrap._scan_scrap_shop(), 1)
        self.assertTrue(any("废铁珠宝" in c for c in scrap_calls))
        self.assertTrue(any("废铁合作宝箱" in c for c in scrap_calls))

    # 7. ArenaTask
    def test_arena_season_race_cp_ratio_hsv_and_ark_ranking(self) -> None:
        arena = ArenaMod.ArenaTask()
        arena.sleep = lambda _s: None  # type: ignore[method-assign]
        arena._force_entry_race = True
        arena.ocr = lambda box=None, match=None, **kw: (  # type: ignore[method-assign]
            [_BoxHit("赛季已结束")]
            if "season_end_race" in _box_name(box)
            else []
        )
        entered, closed = arena._click_entry_race_closed("rookie_arena", lambda: True, lambda _fr: True, "测试")
        self.assertFalse(entered)
        self.assertTrue(closed)

        # CP ratio & refresh
        cp_task = ArenaMod.ArenaTask()
        cp_task.sleep = lambda _s: None  # type: ignore[method-assign]
        cp_task.config["新人竞技场对手策略"] = "战力压制优先"
        cp_task.config["新人竞技场战力压制系数"] = 0.846
        round_data = [
            (950000, 900000, 880000),  # 均 > 694580*0.846=587614 -> 刷新
            (700000, 420000, 510000),  # 选中第2位 420000 (idx=1)
        ]
        state = {"ref": 0}

        def cp_ocr(box=None, match=None, **kw):
            bname = _box_name(box)
            if bname == "arena_own_cp":
                return [_BoxHit("694,580")]
            if bname.startswith("arena_opp_cp_"):
                slot = int(bname.rsplit("_", 1)[1])
                return [_BoxHit(str(round_data[state["ref"]][slot]))]
            if bname == "arena_refresh_opponents":
                state["ref"] += 1
                return [_BoxHit("更新目录")]
            return []

        cp_task.ocr_in_roi_upscaled = lambda box, match=None, name="", **_kw: cp_ocr(box=(0, 0, 1, 1, name))  # type: ignore[method-assign]
        cp_task.ocr = cp_ocr  # type: ignore[method-assign]
        cp_task.click_box = lambda *a, **kw: None  # type: ignore[method-assign]
        self.assertEqual(cp_task._select_rookie_opponent_slot(), 1)
        self.assertEqual(state["ref"], 1)

        # HSV 红色 vs 蓝色主导判断
        red_bar = np.zeros((30, 80, 3), dtype=np.uint8)
        red_bar[:, :, 2] = 230  # BGR Red/Orange
        red_bar[:, :, 1] = 80
        blue_bar = np.zeros((30, 80, 3), dtype=np.uint8)
        blue_bar[:, :, 0] = 230  # BGR Blue
        blue_bar[:, :, 1] = 80
        self.assertTrue(ArenaMod.is_red_dominant_hsv(red_bar))
        self.assertFalse(ArenaMod.is_red_dominant_hsv(blue_bar))

        # Ark Ranking 红点颜色检测
        ark_fr = np.full((900, 1600, 3), 40, dtype=np.uint8)
        ark_fr[0:100, 0:100] = 200
        ark_task = ArenaMod.ArenaTask()
        _set_frame(ark_task, ark_fr)
        self.assertFalse(ark_task._has_ark_ranking_red_dot())
        # 在 ARK_RANKING_ICON_ROI 内绘一个 6x6 红点 (area=36)
        rx = int((NikkeROI.ARK_RANKING_ICON_ROI[0] + 0.05) * 1600)
        ry = int((NikkeROI.ARK_RANKING_ICON_ROI[1] + 0.03) * 900)
        ark_fr[ry : ry + 6, rx : rx + 6] = (15, 20, 240)
        self.assertTrue(ark_task._has_ark_ranking_red_dot())

    # 8. CashShopFreeTask STEP UP & DispatchTask Brief Encounter
    def test_cash_shop_stepup_and_dispatch_brief_encounter(self) -> None:
        cash = CashMod.CashShopFreeTask()
        cash.sleep = lambda _s: None  # type: ignore[method-assign]
        clicks: list[str] = []
        cash.click_box = lambda b, *a, **kw: clicks.append(getattr(b, "name", ""))  # type: ignore[method-assign]

        # 1) 消费限制弹窗处理
        cash.ocr = lambda box=None, match=None, **kw: (  # type: ignore[method-assign]
            [_BoxHit("20岁以上")]
            if ("spending_limit" in _box_name(box) and match is not None)
            else [_BoxHit("消费限制确认"), _BoxHit("20岁以上")]
            if "spending_limit" in _box_name(box)
            else []
        )
        self.assertTrue(cash._dismiss_spending_limit_dialog())
        self.assertIn("20岁以上", clicks)

        # 2a) STEP UP 单卡包含 ￥6 付费标记时整卡安全拦截
        def stepup_single_paid_ocr(box=None, match=None, **kw):
            bname = _box_name(box)
            if "limited" in bname:
                return [_BoxHit("限时礼包")]
            if "stepup" in bname and ("peek" in bname or "tab" in bname):
                return [_BoxHit("STEP UP")]
            if bname == "cash_shop_stepup_card":
                return [_BoxHit("免费试玩", x=100), _BoxHit("￥6 礼包", x=100)]
            return []

        cash.ocr = stepup_single_paid_ocr  # type: ignore[method-assign]
        self.assertEqual(cash._claim_stepup_free_pack(), 0)

        # 2b) STEP UP 多格陈列拦截 ￥6 付费项，仅领免费项
        def stepup_ocr(box=None, match=None, **kw):
            bname = _box_name(box)
            if "limited" in bname:
                return [_BoxHit("限时礼包")]
            if "stepup" in bname and ("peek" in bname or "tab" in bname):
                return [_BoxHit("STEP UP")]
            if bname == "cash_shop_stepup_grid":
                return [_BoxHit("￥6 礼包", x=100), _BoxHit("免费 礼包", x=300)]
            return []

        cash.ocr = stepup_ocr  # type: ignore[method-assign]
        clicks.clear()
        self.assertEqual(cash._claim_stepup_free_pack(), 1)
        self.assertIn("免费 礼包", clicks)
        self.assertNotIn("￥6 礼包", clicks)

        # 3) DispatchTask 突发剧情计数解析、0/5 跳过、以及 2/5 执行闭环
        self.assertEqual(DispatchMod._parse_brief_encounter_count([_BoxHit("O/5")]), (0, 5))
        self.assertEqual(DispatchMod._parse_brief_encounter_count([_BoxHit("3/5")]), (3, 5))
        disp = DispatchMod.DispatchTask()
        disp.sleep = lambda _s: None  # type: ignore[method-assign]
        self.assertFalse(disp.default_config["清理每周突发剧情"])
        self.assertEqual(disp._run_brief_encounter(), 0)

        disp.config["清理每周突发剧情"] = True
        disp.ocr = lambda box=None, match=None, **kw: (  # type: ignore[method-assign]
            [_BoxHit("0/5")]
            if "brief_encounter_count" in _box_name(box)
            else []
        )
        self.assertEqual(disp._run_brief_encounter(), 0)

        disp_state = {"rem": 2, "steps": 0}
        disp.in_lobby = lambda *_a, **_kw: False  # type: ignore[method-assign]

        def brief_ocr(box=None, match=None, **kw):
            bname = _box_name(box)
            if bname == "brief_encounter_count":
                return [_BoxHit(f"{disp_state['rem']}/5")]
            if bname == "brief_card1_click":
                return [_BoxHit("前往")]
            if bname == "brief_enter_confirm":
                return [_BoxHit("确认")]
            if bname == "brief_story_skip":
                disp_state["steps"] += 1
                if disp_state["steps"] % 2 == 1:
                    disp_state["rem"] = max(0, disp_state["rem"] - 1)
                    return [_BoxHit("SKIP")]
                return []
            return []

        disp.ocr = brief_ocr  # type: ignore[method-assign]
        disp.ocr_in_roi_upscaled = lambda box, match=None, name="", **_kw: brief_ocr(box=(0, 0, 1, 1, name))  # type: ignore[method-assign]
        disp.click_box = lambda *a, **kw: None  # type: ignore[method-assign]
        disp.click_relative = lambda *a, **kw: None  # type: ignore[method-assign]
        self.assertEqual(disp._run_brief_encounter(), 2)

        # 4) EventStoryTask _other_claim_all_panel_present 防误关闭活动任务弹窗
        ev = EventMod.EventStoryTask()
        ev.ocr = lambda box=None, match=None, **kw: (  # type: ignore[method-assign]
            [_BoxHit("每日任务")]
            if _box_name(box) == "event_mission_claim_guard"
            else []
        )
        self.assertTrue(ev._other_claim_all_panel_present())

        # 5) NKDiagnosisTask 环境自检结构完整
        report = DiagMod.collect_environment_diagnostics()
        self.assertEqual(report["auto_hdr_registry"], "unset")
        self.assertIn("hdr_wgc_active", report)
        self.assertIn("onnxruntime_threads_capped", report)
        self.assertIn("openvino_cache_capped", report)

    # 9. EventStoryTask Stage Parser + Tiles
    def test_event_stage_parser_consensus_and_tiles(self) -> None:
        self.assertEqual(stage_id_candidates("第一关 1-01"), [])
        self.assertEqual(stage_id_candidates("PART1"), [])
        self.assertEqual(stage_id_candidates("2045F"), [])
        self.assertEqual(stage_id_candidates("0/5"), [])
        self.assertEqual(stage_id_candidates("l-O6"), ["1-06"])
        self.assertEqual(stage_id_candidates("1=11"), ["1-11"])
        self.assertEqual(stage_id_candidates("16"), ["1-16", "1-06"])

        hits = [
            _BoxHit("1-05", x=100, y=100, height=20),
            _BoxHit("16", x=100, y=160, height=20),
            _BoxHit("1-07", x=100, y=220, height=20),
        ]
        resolved = parse_stage_rows(hits)
        self.assertEqual([code for code, _ in resolved], ["1-05", "1-06", "1-07"])

        # 纵向重叠分片 OCR + 32px 量化验证
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        tile_heights: list[int] = []

        def fake_tile_ocr(tile_img):
            tile_heights.append(tile_img.shape[0])
            return [_BoxHit("1-06", x=20, y=30, width=40, height=18, confidence=0.95)]

        mapped = ocr_tiles(frame, (0.3, 0.2, 0.7, 0.7), fake_tile_ocr, target_tile_height=160)
        self.assertTrue(tile_heights)
        self.assertTrue(all(h % BAND_HEIGHT_STEP == 0 for h in tile_heights))
        self.assertGreaterEqual(len(mapped), 1)

    # 10. Compat & Interaction
    def test_compat_auto_hdr_ort_threads_wgc_restore_and_synthetic_touch(self) -> None:
        raw = "GpuPreference=2;AutoHDREnable=2097;CustomKey=1;"
        parsed = auto_hdr_registry.parse_gpu_preferences(raw)
        self.assertEqual(parsed["GpuPreference"], "2")
        self.assertEqual(parsed["AutoHDREnable"], "2097")
        parsed["AutoHDREnable"] = "2096"
        formatted = auto_hdr_registry.format_gpu_preferences(parsed)
        self.assertTrue(formatted.endswith(";"))
        self.assertIn("GpuPreference=2", formatted)

        # ONNXRuntime 线程注入且不覆盖显式正数
        class _DummyOpts:
            def __init__(self) -> None:
                self.intra_op_num_threads = 0
                self.inter_op_num_threads = 0
                self.entries: dict[str, str] = {}

            def has_session_config_entry(self, key: str) -> bool:
                return key in self.entries

            def add_session_config_entry(self, key: str, val: str) -> None:
                self.entries[key] = val

        class _DummyOrigSession:
            def __init__(self, path, sess_options=None, **kw) -> None:
                self.sess_options = sess_options

        dummy_ort = types.SimpleNamespace(
            SessionOptions=_DummyOpts,
            InferenceSession=_DummyOrigSession,
        )
        self.assertTrue(ocr_memory.patch_onnxruntime_inference_session(dummy_ort))
        s_default = dummy_ort.InferenceSession("m.onnx")
        self.assertEqual(s_default.sess_options.intra_op_num_threads, 4)
        self.assertEqual(s_default.sess_options.inter_op_num_threads, 1)
        self.assertEqual(s_default.sess_options.entries["session.intra_op.allow_spinning"], "0")

        explicit_opts = _DummyOpts()
        explicit_opts.intra_op_num_threads = 2
        s_custom = dummy_ort.InferenceSession("m.onnx", sess_options=explicit_opts)
        self.assertEqual(s_custom.sess_options.intra_op_num_threads, 2)

        # 最小化窗口还原（SW_SHOWNOACTIVATE=4, SW_RESTORE=9）
        mock_user32 = mock.MagicMock()
        mock_user32.IsIconic.return_value = 1
        with (
            mock.patch.object(windows_graphics.sys, "platform", "win32"),
            mock.patch.object(windows_graphics.ctypes, "windll", types.SimpleNamespace(user32=mock_user32), create=True),
        ):
            self.assertTrue(windows_graphics._restore_minimized_window_if_needed(12345, require_foreground=False))
            self.assertTrue(windows_graphics._restore_minimized_window_if_needed(12345, require_foreground=True))
        mock_user32.ShowWindow.assert_any_call(12345, 4)
        mock_user32.ShowWindow.assert_any_call(12345, 9)

        # 虚拟桌面负偏移坐标换算
        self.assertEqual(to_virtual_screen_coord(100, 200, virt_x=-1920, virt_y=0), (2020, 200))
        self.assertEqual(to_virtual_screen_coord(500, 300, virt_x=100, virt_y=50), (400, 250))


if __name__ == "__main__":
    unittest.main()
