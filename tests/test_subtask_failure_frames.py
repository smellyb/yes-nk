"""子任务失败现场定格（避免 back_to_lobby 覆盖）与实时步骤遥测回归测试。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np

from yes_nk.tasks import (
    AdviseGiftTask,
    ArenaTask,
    CashShopFreeTask,
    DispatchTask,
    EquipmentUpgradeTask,
    FriendPointTask,
    InterceptionTask,
    LoopRoomAndSyncTask,
    MailTask,
    OutpostDefenseTask,
    PassRewardTask,
    RaidAndCoopTasks,
    ShopTask,
    SimulationRoomTask,
    SocialRecruitTask,
    TribeTowerTask,
    problem_report,
    run_history,
)


@dataclass
class _FakeHit:
    name: str
    x: float = 100.0
    y: float = 100.0
    width: float = 40.0
    height: float = 20.0
    confidence: float = 0.95


def _solid_frame(tag: int) -> np.ndarray:
    return np.full((720, 1280, 3), tag, dtype=np.uint8)


class SubtaskFailureFrameAndTelemetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        run_history.set_default_path(self.tmp_path / "task_run_history.json")
        problem_report.set_root(self.tmp_path / "problem_report")

    def tearDown(self) -> None:
        problem_report.uninstall_log_ring()
        problem_report.set_root(None)
        run_history.set_default_path(None)
        self._tmp.cleanup()

    def _wire_failure_probe(
        self,
        task: object,
        pre_lobby_frame: np.ndarray,
        lobby_frame: np.ndarray,
    ) -> dict[str, object]:
        state: dict[str, object] = {
            "frame": pre_lobby_frame,
            "back_called": False,
        }
        task.sleep = lambda _s: None  # type: ignore[attr-defined]
        task._timed_sleep = lambda _s: None  # type: ignore[attr-defined]
        task.ensure_in_lobby = lambda: True  # type: ignore[attr-defined]
        task._peek_latest_frame = lambda: state["frame"]  # type: ignore[attr-defined]
        task.capture_frame = lambda: state["frame"]  # type: ignore[attr-defined]
        task.next_frame = lambda: state["frame"]  # type: ignore[attr-defined]

        def _fake_back_to_lobby() -> bool:
            state["back_called"] = True
            state["frame"] = lobby_frame
            return True

        task.back_to_lobby = _fake_back_to_lobby  # type: ignore[attr-defined]
        return state

    def test_entry_failure_preserves_pre_lobby_frame_and_why_across_subtasks(self) -> None:
        """代表性子任务进入失败并在 return False 前回大厅时，必须在回大厅前定格故障帧并填写 _why。"""
        specs = [
            ("MailTask", lambda: MailTask.MailTask(), 1),
            ("FriendPointTask", lambda: FriendPointTask.FriendPointTask(), 1),
            ("OutpostDefenseTask", lambda: OutpostDefenseTask.OutpostDefenseTask(), 1),
            ("DispatchTask", lambda: DispatchTask.DispatchTask(), 1),
            ("CashShopFreeTask", lambda: CashShopFreeTask.CashShopFreeTask(), 1),
            ("ShopTask", lambda: ShopTask.ShopTask(), 1),
            ("SocialRecruitTask", lambda: SocialRecruitTask.SocialRecruitTask(), 1),
            ("AdviseGiftTask", lambda: AdviseGiftTask.AdviseGiftTask(), 1),
            ("EquipmentUpgradeTask", lambda: EquipmentUpgradeTask.EquipmentUpgradeTask(), 1),
            ("LoopRoomAndSyncTask", lambda: LoopRoomAndSyncTask.LoopRoomAndSyncTask(), 1),
            ("InterceptionTask", lambda: InterceptionTask.InterceptionTask(), 1),
            ("SimulationRoomTask", lambda: SimulationRoomTask.SimulationRoomTask(), 1),
            ("ArenaTask", lambda: ArenaTask.ArenaTask(), 1),
            ("TribeTowerTask", lambda: TribeTowerTask.TribeTowerTask(), 1),
            ("UnionRaidTask", lambda: RaidAndCoopTasks.UnionRaidTask(), 1),
        ]

        for label, factory, fail_at_call in specs:
            with self.subTest(task=label):
                task = factory()
                pre_lobby = _solid_frame(42)
                lobby = _solid_frame(210)
                state = self._wire_failure_probe(task, pre_lobby, lobby)
                task.enter_page = lambda *a, **kw: False  # type: ignore[method-assign]
                if label == "EquipmentUpgradeTask":
                    task._fallback_nikke_equip_upgrade = lambda: False  # type: ignore[method-assign]
                _ = fail_at_call

                recorded: list[tuple[object, object]] = []
                with mock.patch.object(
                    problem_report,
                    "note_leaving_step",
                    side_effect=lambda t, fr, *_a, **_kw: recorded.append((t, fr)),
                ):
                    ok = task.run()

                self.assertFalse(ok)
                self.assertTrue(state["back_called"], f"{label} 应调用 back_to_lobby()")
                self.assertTrue(recorded, f"{label} 应在回大厅前调用 problem_report.note_leaving_step")
                self.assertIs(recorded[-1][1], pre_lobby)
                self.assertIsNot(recorded[-1][1], lobby)
                self.assertIs(getattr(task, "_failure_frame", None), pre_lobby)
                self.assertTrue(str(getattr(task, "_why", "")).strip(), f"{label}._why 不应为空")

    def test_mid_flow_failures_preserve_pre_lobby_frame_and_why(self) -> None:
        """进入页面之后的中途失败分支（如二层入口/未确认社交池/战斗超时/装备标签缺失）也保留故障帧。"""
        pre_lobby = _solid_frame(77)
        lobby = _solid_frame(222)

        # 1) SocialRecruitTask: 进入招募页后未确认社交点卡池
        social = SocialRecruitTask.SocialRecruitTask()
        state = self._wire_failure_probe(social, pre_lobby, lobby)
        social.config["领取每日免费单抽"] = False
        social.config["切换卡池最大翻页次数"] = 0
        social.enter_page = lambda *a, **kw: True  # type: ignore[method-assign]
        social._is_current_banner_social = lambda: False  # type: ignore[method-assign]
        recorded: list[object] = []
        with mock.patch.object(
            problem_report,
            "note_leaving_step",
            side_effect=lambda _t, fr, *_a, **_kw: recorded.append(fr),
        ):
            self.assertFalse(social.run())
        self.assertTrue(state["back_called"])
        self.assertIs(recorded[-1], pre_lobby)
        self.assertIs(social._failure_frame, pre_lobby)
        self.assertIn("社交", social._why)

        # 2) ArenaTask: 进入方舟成功，进入竞技场大厅失败
        arena = ArenaTask.ArenaTask()
        state = self._wire_failure_probe(arena, pre_lobby, lobby)
        arena.config["领取方舟排名奖励"] = False
        arena_calls = [0]

        def _arena_enter(page_name, *_a, **_kw):
            arena_calls[0] += 1
            return page_name == "ark"

        arena.enter_page = _arena_enter  # type: ignore[method-assign]
        recorded.clear()
        with mock.patch.object(
            problem_report,
            "note_leaving_step",
            side_effect=lambda _t, fr, *_a, **_kw: recorded.append(fr),
        ):
            self.assertFalse(arena.run())
        self.assertTrue(state["back_called"])
        self.assertIs(recorded[-1], pre_lobby)
        self.assertIn("竞技场", arena._why)

        # 3) TribeTowerTask: 进入方舟成功，进入无限之塔选择页失败
        tower = TribeTowerTask.TribeTowerTask()
        state = self._wire_failure_probe(tower, pre_lobby, lobby)
        tower.enter_page = lambda page_name, *_a, **_kw: page_name == "ark"  # type: ignore[method-assign]
        recorded.clear()
        with mock.patch.object(
            problem_report,
            "note_leaving_step",
            side_effect=lambda _t, fr, *_a, **_kw: recorded.append(fr),
        ):
            self.assertFalse(tower.run())
        self.assertTrue(state["back_called"])
        self.assertIs(recorded[-1], pre_lobby)
        self.assertIn("无限之塔", tower._why)

        # 4) InterceptionTask: 战斗等待超时返回 False
        inter = InterceptionTask.InterceptionTask()
        state = self._wire_failure_probe(inter, pre_lobby, lobby)
        inter.config["是否周一手操boss战"] = False
        inter.config["优先快速战斗"] = False
        inter.enter_page = lambda *_a, **_kw: True  # type: ignore[method-assign]
        inter._select_mode_and_enter_boss = lambda: None  # type: ignore[method-assign]
        inter._has_zero_remaining_chances = lambda: False  # type: ignore[method-assign]
        inter.ocr_in_roi = lambda box, match=None, name="": (  # type: ignore[method-assign]
            [_FakeHit("进入战斗")] if name == "interception_battle" else []
        )
        inter.confirm_click_ocr = lambda *a, **kw: True  # type: ignore[method-assign]
        inter._is_button_lit = lambda *_a, **_kw: True  # type: ignore[method-assign]
        inter._wait_battle_finish = lambda *_a, **_kw: False  # type: ignore[method-assign]
        recorded.clear()
        with mock.patch.object(
            problem_report,
            "note_leaving_step",
            side_effect=lambda _t, fr, *_a, **_kw: recorded.append(fr),
        ):
            self.assertFalse(inter.run())
        self.assertTrue(state["back_called"])
        self.assertIs(recorded[-1], pre_lobby)
        self.assertIn("拦截战", inter._why)

        # 5) EquipmentUpgradeTask: 进入物品栏后未找到装备标签页
        equip = EquipmentUpgradeTask.EquipmentUpgradeTask()
        state = self._wire_failure_probe(equip, pre_lobby, lobby)
        equip.enter_page = lambda *_a, **_kw: True  # type: ignore[method-assign]
        equip.confirm_click_ocr = lambda *_a, **_kw: False  # type: ignore[method-assign]
        recorded.clear()
        with mock.patch.object(
            problem_report,
            "note_leaving_step",
            side_effect=lambda _t, fr, *_a, **_kw: recorded.append(fr),
        ):
            self.assertFalse(equip.run())
        self.assertTrue(state["back_called"])
        self.assertIs(recorded[-1], pre_lobby)
        self.assertIn("装备", equip._why)

    def test_problem_report_run_scope_retains_pre_lobby_frame_on_failure(self) -> None:
        """在完整 problem_report.run_scope 下，note_leaving_step 保存的 give_up 帧应为故障原画面而非大厅图。"""
        problem_report.install_log_ring()
        task = MailTask.MailTask()
        pre_lobby = _solid_frame(66)
        lobby = _solid_frame(233)
        self._wire_failure_probe(task, pre_lobby, lobby)
        task.enter_page = lambda *_a, **_kw: False  # type: ignore[method-assign]

        # 阻止 run_scope 结束前直接覆盖，先在 run 返回前的 note_leaving_step 阶段检查 _current["give_up"]
        captured_give_up: list[np.ndarray] = []
        orig_note_leaving = problem_report.note_leaving_step

        def _spy_note_leaving(t, fr, now=None):
            orig_note_leaving(t, fr, now)
            with problem_report._lock:
                if problem_report._current and problem_report._current.get("give_up"):
                    captured_give_up.append(problem_report._current["give_up"]["frame"])

        with mock.patch.object(problem_report, "note_leaving_step", side_effect=_spy_note_leaving):
            ok = task.run()

        self.assertFalse(ok)
        self.assertTrue(captured_give_up)
        self.assertEqual(int(captured_give_up[-1].mean()), 66)

    def test_ensure_in_lobby_failure_sets_why_and_failure_frame(self) -> None:
        task = FriendPointTask.FriendPointTask()
        pre_lobby = _solid_frame(99)
        task.sleep = lambda _s: None  # type: ignore[method-assign]
        task._peek_latest_frame = lambda: pre_lobby  # type: ignore[method-assign]
        task.ensure_in_lobby = lambda: False  # type: ignore[method-assign]

        recorded: list[object] = []
        with mock.patch.object(
            problem_report,
            "note_leaving_step",
            side_effect=lambda _t, fr, *_a, **_kw: recorded.append(fr),
        ):
            self.assertFalse(task.run())

        self.assertIs(recorded[-1], pre_lobby)
        self.assertIs(task._failure_frame, pre_lobby)
        self.assertTrue(bool(task._why.strip()))

    def test_subtasks_populate_live_current_step_telemetry(self) -> None:
        """主要子任务运行期间应持续写入 info_set('当前步骤', ...)。"""
        cases: list[tuple[str, object, list[str]]] = []

        def _collect_steps(task: object) -> list[str]:
            steps: list[str] = []
            orig = task.info_set  # type: ignore[attr-defined]

            def _spy(key, value):
                if key == "当前步骤":
                    steps.append(str(value))
                return orig(key, value)

            task.info_set = _spy  # type: ignore[attr-defined]
            return steps

        def _make_base(task: object) -> list[str]:
            task.sleep = lambda _s: None  # type: ignore[attr-defined]
            task._timed_sleep = lambda _s: None  # type: ignore[attr-defined]
            task.ensure_in_lobby = lambda: True  # type: ignore[attr-defined]
            task.back_to_lobby = lambda: True  # type: ignore[attr-defined]
            task.enter_page = lambda *a, **kw: True  # type: ignore[attr-defined]
            task.confirm_click_feature_or_ocr = lambda *a, **kw: True  # type: ignore[attr-defined]
            task.confirm_click_ocr = lambda *a, **kw: True  # type: ignore[attr-defined]
            task.dismiss_popups_until_clear = lambda *a, **kw: None  # type: ignore[attr-defined]
            task.dismiss_transient_popups = lambda *a, **kw: None  # type: ignore[attr-defined]
            task._peek_latest_frame = lambda: None  # type: ignore[attr-defined]
            task.capture_frame = lambda: None  # type: ignore[attr-defined]
            task.click_box = lambda *_a, **_kw: None  # type: ignore[attr-defined]
            task.click_relative = lambda *_a, **_kw: None  # type: ignore[attr-defined]
            task.find_one = lambda *_a, **_kw: None  # type: ignore[attr-defined]
            return _collect_steps(task)

        mail = MailTask.MailTask()
        mail_steps = _make_base(mail)
        self.assertTrue(mail.run())
        cases.append(("MailTask", mail, mail_steps))
        self.assertIn("进入邮箱", mail_steps)
        self.assertIn("一键领取邮件", mail_steps)

        friend = FriendPointTask.FriendPointTask()
        friend_steps = _make_base(friend)
        self.assertTrue(friend.run())
        cases.append(("FriendPointTask", friend, friend_steps))
        self.assertIn("进入好友列表", friend_steps)
        self.assertIn("一键赠送并收取友情点", friend_steps)

        outpost = OutpostDefenseTask.OutpostDefenseTask()
        outpost_steps = _make_base(outpost)
        outpost.has_ocr = lambda *a, **kw: False  # type: ignore[method-assign]
        outpost.ocr_in_roi = lambda *a, **kw: []  # type: ignore[method-assign]
        outpost.find_feature_in_roi = lambda *a, **kw: None  # type: ignore[method-assign]
        outpost._open_wipe_out_dialog = lambda: False  # type: ignore[method-assign]
        self.assertTrue(outpost.run())
        cases.append(("OutpostDefenseTask", outpost, outpost_steps))
        self.assertIn("进入前哨防御", outpost_steps)
        self.assertIn("执行免费一举歼灭", outpost_steps)

        shop = ShopTask.ShopTask()
        shop_steps = _make_base(shop)
        shop.is_period_done = lambda *a, **kw: False  # type: ignore[method-assign]
        shop.mark_period_done = lambda *a, **kw: None  # type: ignore[method-assign]
        shop._scan_and_buy_current_shelf = lambda: 0  # type: ignore[method-assign]
        shop._try_free_refresh_basic_shop = lambda: True  # type: ignore[method-assign]
        shop._scan_arena_shop = lambda: 0  # type: ignore[method-assign]
        self.assertTrue(shop.run())
        cases.append(("ShopTask", shop, shop_steps))
        self.assertIn("扫描普通商店", shop_steps)
        self.assertIn("免费刷新商店", shop_steps)

        sim = SimulationRoomTask.SimulationRoomTask()
        sim_steps = _make_base(sim)
        sim._has_sim_main_entry_controls = lambda: True  # type: ignore[method-assign]
        sim._dismiss_cmos_or_season_reset = lambda: False  # type: ignore[method-assign]
        sim._find_ocr_hit = lambda *a, **kw: None  # type: ignore[method-assign]
        sim._select_5c = lambda: True  # type: ignore[method-assign]
        sim.has_ocr = lambda box, kw, **kwargs: "快速模拟" in kw or "模拟结束" in kw  # type: ignore[method-assign]
        self.assertTrue(sim.run())
        cases.append(("SimulationRoomTask", sim, sim_steps))
        self.assertIn("进入模拟室", sim_steps)
        self.assertIn("模拟室 5-C 快速模拟", sim_steps)

        arena = ArenaTask.ArenaTask()
        arena_steps = _make_base(arena)
        arena.config["领取方舟排名奖励"] = False
        arena.config["特殊竞技场只领取奖励"] = True
        arena.config["新人竞技场最大免费次数"] = 2
        arena.is_period_done = lambda *a, **kw: False  # type: ignore[method-assign]
        arena.mark_period_done = lambda *a, **kw: None  # type: ignore[method-assign]
        arena._click_entry_race_closed = lambda *a, **kw: (True, False)  # type: ignore[method-assign]
        arena._is_season_closed = lambda: False  # type: ignore[method-assign]
        arena._open_special_reward_modal = lambda: True  # type: ignore[method-assign]
        arena.click_ocr = lambda *a, **kw: False  # type: ignore[method-assign]
        arena._fight_arena_round = lambda *a, **kw: True  # type: ignore[method-assign]
        arena._exit_sub_arena = lambda: None  # type: ignore[method-assign]
        self.assertTrue(arena.run())
        cases.append(("ArenaTask", arena, arena_steps))
        self.assertIn("特殊竞技场收菜", arena_steps)
        self.assertIn("新人竞技场挑战 2/2", arena_steps)

        tower = TribeTowerTask.TribeTowerTask()
        tower_steps = _make_base(tower)
        tower.config["挑战无限之塔"] = False
        tower.config["挑战企业塔"] = True
        tower.config["目标企业塔顺序"] = "朝圣者"
        tower._is_corporate_column_closed = lambda *a, **kw: False  # type: ignore[method-assign]
        tower.click_ocr = lambda *a, **kw: True  # type: ignore[method-assign]
        tower._find_ocr_hit = lambda *a, **kw: None  # type: ignore[method-assign]
        tower._run_tower_battles = lambda *a, **kw: "done"  # type: ignore[method-assign]
        tower._exit_to_tower_select = lambda: None  # type: ignore[method-assign]
        self.assertTrue(tower.run())
        cases.append(("TribeTowerTask", tower, tower_steps))
        self.assertIn("推进企业塔：朝圣者", tower_steps)

        pass_task = PassRewardTask.PassRewardTask()
        pass_steps = _make_base(pass_task)
        pass_task.is_period_done = lambda *a, **kw: False  # type: ignore[method-assign]
        pass_task.mark_period_done = lambda *a, **kw: None  # type: ignore[method-assign]
        pass_task._try_3pass_flow = lambda: 0  # type: ignore[method-assign]
        pass_task._try_2pass_flow = lambda: 0  # type: ignore[method-assign]
        pass_task._is_pass_page = lambda: True  # type: ignore[method-assign]
        pass_task._switch_pass_tab = lambda *a, **kw: True  # type: ignore[method-assign]
        pass_task._close_pass_modal = lambda: None  # type: ignore[method-assign]
        self.assertTrue(pass_task.run())
        cases.append(("PassRewardTask", pass_task, pass_steps))
        self.assertIn("领取通行证积分与奖励", pass_steps)

        inter = InterceptionTask.InterceptionTask()
        inter_steps = _make_base(inter)
        inter.config["每日最大挑战次数"] = 1
        inter._select_mode_and_enter_boss = lambda: None  # type: ignore[method-assign]
        inter._has_zero_remaining_chances = lambda: False  # type: ignore[method-assign]
        inter.has_ocr = lambda *a, **kw: False  # type: ignore[method-assign]
        inter._find_ocr_hit = lambda *a, **kw: None  # type: ignore[method-assign]
        inter._try_click_lit_quick_battle = lambda: (True, True)  # type: ignore[method-assign]
        self.assertTrue(inter.run())
        cases.append(("InterceptionTask", inter, inter_steps))
        self.assertIn("拦截战快速扫荡 1/1", inter_steps)

        # 验证 info_set 护栏：无 info_set 属性的最小桩不会崩溃
        class _MinimalStub:
            pass

        stub = _MinimalStub()
        MailTask.MailTask._set_step(stub, "安全测试")  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
