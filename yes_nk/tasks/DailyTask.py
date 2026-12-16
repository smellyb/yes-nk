"""全量日常一条龙总控任务（完整承接 Shinarin/MaaNikke 全部 22 条流水线）。

对齐 YES-BD2 DailyBatchTask 闭环编排：
- 支持全量运行（all）与仅运行今日/本周未完成项（incomplete），含 `scheduler` 失败退避与 `weekly_ticks` 周常勾选同步；
- 开跑前执行 `setup_check.accounts_stop` 与 `setup_check.look` 自检；
- 实时写入 `info_set` 进度（状态 / 任务进度 / 当前子任务 / 当前步骤 / 已完成 / 失败 / 跳过）；
- 立即向运行中子任务传播父级停止信号，并支持 `_done_already_note` 记为 `SKIP` 避免污染 `DONE`/`run_history`；
- 为每条子流水线挂载 `FrozenWatch` + `ItemClock` + `task_notifications.suppress_task_completion_notifications`，
  遇闪退最多自动重启续跑 `CRASH_RESTARTS_MAX` 次，支持 `失败后继续` 与批后关闭游戏 / 自动关机（分身禁用）/ 关闭分身；
- 实时写入 `run_report` 进度并在结束时持久化 `run_reports.json`、`run_log.json` 与 `run_history`。
"""

from __future__ import annotations

import contextlib
import subprocess
import sys
import threading
import time
from typing import Any

from yes_nk.config import load_user_overrides
from yes_nk.tasks import (
    failure_reason,
    problem_report,
    recovery,
    run_history,
    run_report,
    scheduler,
    setup_check,
    task_notifications,
    weekly_ticks,
)
from yes_nk.tasks.AdviseGiftTask import AdviseGiftTask
from yes_nk.tasks.ArenaTask import ArenaTask
from yes_nk.tasks.AutoLoginTask import AutoLoginTask
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask, task_info_snapshot
from yes_nk.tasks.CashShopFreeTask import CashShopFreeTask
from yes_nk.tasks.DailyMissionTask import DailyMissionTask
from yes_nk.tasks.DispatchTask import DispatchTask
from yes_nk.tasks.EquipmentUpgradeTask import EquipmentUpgradeTask
from yes_nk.tasks.EventStoryTask import EventStoryTask
from yes_nk.tasks.FriendPointTask import FriendPointTask
from yes_nk.tasks.InterceptionTask import InterceptionTask
from yes_nk.tasks.LiberationTask import LiberationTask
from yes_nk.tasks.LoopRoomAndSyncTask import LoopRoomAndSyncTask
from yes_nk.tasks.MailTask import MailTask
from yes_nk.tasks.OutpostDefenseTask import OutpostDefenseTask
from yes_nk.tasks.PassRewardTask import PassRewardTask
from yes_nk.tasks.RaidAndCoopTasks import (
    CoopOperationTask,
    SoloRaidTask,
    UnionRaidTask,
)
from yes_nk.tasks.ShopTask import ShopTask
from yes_nk.tasks.SimulationRoomTask import SimulationRoomTask
from yes_nk.tasks.SocialRecruitTask import SocialRecruitTask
from yes_nk.tasks.TribeTowerTask import TribeTowerTask
from yes_nk.utils import (
    desktop_clone,
    game_process,
    game_size,
    keep_awake,
    near_miss,
    scheduled_start,
    test_run,
    wait_limits,
)
from yes_nk.utils.frozen_screen import FrozenScreen, FrozenWatch, ItemClock
from yes_nk.utils.stop_exc import reraise_if_stopping

try:
    from ok.task.exceptions import FinishedException, TaskDisabledException
except Exception:  # pragma: no cover

    class FinishedException(Exception):  # type: ignore[no-redef]
        pass

    class TaskDisabledException(Exception):  # type: ignore[no-redef]
        pass


RUN_MODE_ALL = "all"
RUN_MODE_INCOMPLETE = "incomplete"
_VALID_RUN_MODES = frozenset({RUN_MODE_ALL, RUN_MODE_INCOMPLETE})
REQUESTED_RUN_MODE_VALIDITY_SECONDS = 600.0

CRASH_RESTARTS_MAX = 2
CRASH_RESTART_WAIT_SECONDS = 10.0
SHUTDOWN_COUNTDOWN_SECONDS = 60
CLOSE_CLONE_DELAY_SECONDS = 2.0

CONTINUE_ON_FAILURE_KEY = "失败后继续"
CLOSE_GAME_KEY = "完成日常后关闭游戏"
AUTO_SHUTDOWN_KEY = "完成日常后自动关机"
CLOSE_CLONE_KEY = "完成日常后关闭分身"
CLOSE_CLONE_HOW_KEY = "关闭分身方式"
CLOSE_CLONE_DIRECT = "直接关闭"
CLOSE_CLONE_MOVE = "搬回桌面"

CLONE_NO_SHUTDOWN_NOTE = "桌面分身里不会自动关机（关机会关掉整台电脑），已跳过自动关机"

ITEM_LIMIT_MINUTES = 45
ITEM_LIMIT_MINUTES_BY_KEY: dict[str, int] = {
    "模拟室每日快速通关": 60,
    "大型活动刷取与签到": 90,
    "无限之塔（企业塔每日推进）": 60,
}

WEEKLY_PIPELINE_KEYS: frozenset[str] = frozenset(
    {
        "无限之塔（企业塔每日推进）",
        "协同作战自动匹配",
        "单人突击每日快速战斗",
        "联盟突袭 (Beta)",
        "大型活动刷取与签到",
    }
)


def item_limit_seconds(config_key: str) -> float:
    """单项日常子任务的主动运行时间上限（秒），防止持续变帧的隐性死循环。"""
    return 60.0 * float(ITEM_LIMIT_MINUTES_BY_KEY.get(config_key, ITEM_LIMIT_MINUTES))


def _schedule_system_shutdown(seconds: int = SHUTDOWN_COUNTDOWN_SECONDS) -> bool:
    """计划 Windows 倒计时关机（单测环境下由 real_pc_guard 或 mock 保护）。"""
    if sys.platform != "win32":
        return False
    proc = subprocess.run(
        ["shutdown.exe", "/s", "/t", str(max(0, int(seconds)))],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return proc.returncode == 0


# (配置开关名, 所属分类, 默认是否启用, 任务类)
ALL_PIPELINE_SPECS: list[tuple[str, str, bool, type[BaseNikkeTask]]] = [
    ("启动登录与签到奖励", "启动与奖励", True, AutoLoginTask),
    ("邮箱一键领取", "启动与奖励", True, MailTask),
    ("好友友情点互赠", "日常养成", True, FriendPointTask),
    ("前哨基地收菜与一举歼灭", "日常养成", True, OutpostDefenseTask),
    ("公告栏派遣收取与重派", "日常养成", True, DispatchTask),
    ("付费商店免费礼包领取", "商店相关", True, CashShopFreeTask),
    ("道具商店每日采购", "商店相关", True, ShopTask),
    ("社交点招募（日常 1 抽）", "日常养成", True, SocialRecruitTask),
    ("妮姬咨询与好感送礼", "日常养成", True, AdviseGiftTask),
    ("装备升级（日常 1 次）", "日常养成", False, EquipmentUpgradeTask),
    ("同步器与循环室升级", "日常养成", False, LoopRoomAndSyncTask),
    ("更生馆每日进度领取", "日常养成", False, LiberationTask),
    ("拦截战挑战与快速扫荡", "副本挑战", True, InterceptionTask),
    ("模拟室每日快速通关", "副本挑战", True, SimulationRoomTask),
    ("竞技场（新人 + 特殊 + 冠军）", "副本挑战", True, ArenaTask),
    ("无限之塔（企业塔每日推进）", "副本挑战", False, TribeTowerTask),
    ("协同作战自动匹配", "联盟与活动", False, CoopOperationTask),
    ("单人突击每日快速战斗", "联盟与活动", False, SoloRaidTask),
    ("联盟突袭 (Beta)", "联盟与活动", False, UnionRaidTask),
    ("大型活动刷取与签到", "联盟与活动", False, EventStoryTask),
    ("每日任务与活跃奖励领取", "启动与奖励", True, DailyMissionTask),
    ("通行证 (PASS) 奖励领取", "启动与奖励", True, PassRewardTask),
]


class DailyTask(BaseNikkeTask):
    """按用户勾选顺序依次调度国服《胜利女神：新的希望》全部 22 条 MaaNikke 转换流水线。"""

    _manages_problem_scope: bool = True

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = "全量日常一条龙"
        self.description = (
            "一键串联执行从 Shinarin/MaaNikke 完整转换的 22 条国服自动化流水线："
            "启动签到、邮箱、好友、前哨基地、派遣、付费免费礼包、道具商店、社交招募、"
            "咨询送礼、装备升级、更生馆、拦截战、模拟室、竞技场、无限之塔、协同/单突/盟突、大型活动、每日任务与 PASS。"
        )
        for key, _category, default_enabled, _cls in ALL_PIPELINE_SPECS:
            self.default_config[key] = default_enabled

        self.default_config.update(
            {
                CONTINUE_ON_FAILURE_KEY: True,
                CLOSE_GAME_KEY: False,
                AUTO_SHUTDOWN_KEY: False,
                CLOSE_CLONE_KEY: False,
                CLOSE_CLONE_HOW_KEY: CLOSE_CLONE_DIRECT,
            }
        )

        overrides = load_user_overrides()
        saved_toggles = overrides.get("daily_toggles", {})
        for k, v in self.default_config.items():
            if isinstance(saved_toggles, dict) and k in saved_toggles:
                self.config.setdefault(k, bool(saved_toggles[k]))
            else:
                self.config.setdefault(k, v)

        self._init_args = args
        self._init_kwargs = kwargs
        self._requested_run_mode: tuple[str, float, bool] | None = None
        self.current_subtask_name: str = ""
        self._active_subtask: BaseNikkeTask | None = None
        self._persist_history: bool = True
        self._saw_game_running: bool = False
        self._crash_restarts: int = 0
        self._scheduled_run: bool = False
        self._end_clone_after_run: bool = False
        self._completed_items: list[str] = []
        self._failed_items: list[str] = []
        self._skipped_items: list[str] = []

    def disable(self) -> None:
        """停止总控任务时立即同步关闭当前活动子任务，防止子任务滞留在 sleep/轮询 中。"""
        base_disable = getattr(super(), "disable", None)
        if callable(base_disable):
            base_disable()
        elif hasattr(self, "_enabled"):
            self._enabled = False
        self._propagate_stop_to_active()

    def _propagate_stop_to_active(self) -> None:
        active = getattr(self, "_active_subtask", None)
        if active is None:
            return
        if hasattr(active, "_enabled"):
            active._enabled = False
        disable_fn = getattr(active, "disable", None)
        if callable(disable_fn) and getattr(active, "enabled", True):
            try:
                disable_fn()
            except Exception:
                pass

    def request_run_mode(self, mode: str, *, by_player: bool = False) -> None:
        """为下一次运行指定模式（all=全部已勾选, incomplete=仅跑今日/本周未完成）。"""
        if mode in _VALID_RUN_MODES:
            self._requested_run_mode = (mode, time.monotonic(), bool(by_player))
        else:
            self._requested_run_mode = None

    def _consume_run_mode_detail(self) -> tuple[str, bool]:
        req = self._requested_run_mode
        self._requested_run_mode = None
        if req is None:
            return RUN_MODE_ALL, False
        mode, requested_at, by_player = req
        if time.monotonic() - requested_at > REQUESTED_RUN_MODE_VALIDITY_SECONDS:
            return RUN_MODE_ALL, False
        return mode, by_player

    def _consume_run_mode(self) -> str:
        mode, _by_player = self._consume_run_mode_detail()
        return mode

    def _is_stopped(self) -> bool:
        stopped = getattr(self, "enabled", True) is False
        if stopped:
            self._propagate_stop_to_active()
        return stopped

    def _update_progress_info(
        self,
        *,
        status: str | None = None,
        current_subtask: str | None = None,
        step: str | None = None,
        done_count: int | None = None,
        total_count: int | None = None,
    ) -> None:
        if status is not None:
            self.info_set("状态", status)
        if current_subtask is not None:
            self.info_set("当前子任务", current_subtask)
        if step is not None:
            self.info_set("当前步骤", step)
        if done_count is not None and total_count is not None:
            self.info_set("任务进度", f"{done_count}/{total_count}")
        self.info_set("已完成", "、".join(self._completed_items) if self._completed_items else "-")
        self.info_set("失败", "、".join(self._failed_items) if self._failed_items else "-")
        self.info_set("跳过", "、".join(self._skipped_items) if self._skipped_items else "-")

    def _load_subtask_saved_config(
        self,
        task_cls: type[BaseNikkeTask],
        *,
        config_dir: Any = None,
    ) -> dict[str, Any]:
        """从 configs/<TaskClassName>.json 与运行中独立任务实例加载已保存的详细参数。"""
        if config_dir is None and (not self._is_real_ok_executor() or test_run.active()):
            return {}
        try:
            from yes_nk.gui.task_config_store import load_task_config

            live_standalone = None
            if config_dir is None:
                try:
                    import ok

                    tm = getattr(getattr(ok, "og", None), "task_manager", None)
                    for candidate in getattr(tm, "onetime_tasks", ()) or ():
                        if isinstance(candidate, task_cls):
                            live_standalone = candidate
                            break
                except Exception:
                    live_standalone = None
            loaded = load_task_config(
                task_cls,
                live_task=live_standalone,
                config_dir=config_dir,
            )
            return dict(loaded) if isinstance(loaded, dict) else {}
        except Exception:
            return {}

    def _build_subtask(
        self,
        task_cls: type[BaseNikkeTask],
        *,
        config_dir: Any = None,
    ) -> BaseNikkeTask:
        subtask = task_cls(*self._init_args, **self._init_kwargs)
        # ok.task.BaseTask.__init__ 默认 _enabled=False；子任务由 DailyTask 在内存直接调度，
        # 不调用 enable()（避免重复入队 TaskExecutor），但需置为 True 避免被误判为“手动停止”。
        if hasattr(subtask, "_enabled"):
            subtask._enabled = True
        for shared_key in (
            "OCR 匹配阈值",
            "模板匹配阈值",
            "动作后基础等待(秒)",
            "返回大厅最大重试次数",
        ):
            if shared_key in self.config:
                subtask.config[shared_key] = self.config[shared_key]
        saved = self._load_subtask_saved_config(task_cls, config_dir=config_dir)
        for key, value in saved.items():
            if key in subtask.default_config:
                subtask.config[key] = value
        return subtask

    def _safe_back_to_lobby(self, config_key: str, phase: str) -> None:
        try:
            self.back_to_lobby()
        except (TaskDisabledException, FinishedException):
            raise
        except Exception as rec_exc:
            reraise_if_stopping()
            self.log_error(f"子任务 {config_key} {phase}回大厅兜底失败: {rec_exc}")

    def _recover_after_failure(self, subtask: BaseNikkeTask, config_key: str, phase: str) -> None:
        """在故障帧留档之后尝试通过 recovery.recover_to_home 返回大厅，失败则回退 _safe_back_to_lobby。"""
        try:
            if recovery.recover_to_home(subtask):
                return
        except (TaskDisabledException, FinishedException):
            raise
        except Exception as exc:
            reraise_if_stopping()
            self.log_error(f"子任务 {config_key} {phase}恢复大厅异常: {exc}")
        self._safe_back_to_lobby(config_key, phase)

    def _recover_from_freeze(self, subtask: BaseNikkeTask, recover_lobby: bool) -> None:
        try:
            subtask.send_key("ESC")
        except (TaskDisabledException, FinishedException):
            raise
        except Exception:
            reraise_if_stopping()
        if recover_lobby:
            try:
                if not recovery.recover_to_home(subtask):
                    self.back_to_lobby()
            except (TaskDisabledException, FinishedException):
                raise
            except Exception:
                reraise_if_stopping()

    def _game_crashed(self) -> bool:
        if not self._saw_game_running:
            return False
        try:
            return game_process.game_running() is False
        except Exception:
            return False

    def _restart_after_crash(self) -> bool:
        """检测到运行中途游戏闪退时尝试拉起游戏并执行 AutoLoginTask（最多 CRASH_RESTARTS_MAX 次）。"""
        if self._crash_restarts >= CRASH_RESTARTS_MAX or self._is_stopped():
            return False
        self._crash_restarts += 1
        self.log_warning(
            f"检测到游戏已退出（闪退），第 {self._crash_restarts}/{CRASH_RESTARTS_MAX} 次尝试重启游戏并继续日常..."
        )
        self._update_progress_info(
            status=f"游戏闪退，正在第 {self._crash_restarts} 次自动重启恢复",
            step="重启游戏恢复",
        )
        try:
            executor = getattr(self, "executor", None)
            start_ctrl = getattr(getattr(executor, "app", None), "start_controller", None)
            if start_ctrl is not None and callable(getattr(start_ctrl, "start_device", None)):
                if not start_ctrl.start_device():
                    return False
            login_sub = self._build_subtask(AutoLoginTask)
            login_sub._parent_task = self
            with task_notifications.suppress_task_completion_notifications(login_sub):
                ok = bool(login_sub.run())
            if ok and game_process.game_running() is not False:
                self._saw_game_running = True
                return True
            return ok
        except (TaskDisabledException, FinishedException):
            raise
        except Exception as exc:
            reraise_if_stopping()
            self.log_error(f"闪退后自动重启失败：{exc}")
            return False

    @staticmethod
    def _get_done_already_note(subtask: BaseNikkeTask) -> str:
        note = getattr(subtask, "_done_already_note", "") or getattr(subtask, "done_already_note", "")
        return str(note or "").strip()

    def _record_skip(self, config_key: str, reason: str, summary: dict[str, str]) -> None:
        summary[config_key] = "skipped"
        if config_key not in self._skipped_items:
            self._skipped_items.append(config_key)
        run_report.row_ended(config_key, run_report.SKIP, reason)

    def _run_one_pipeline(
        self,
        config_key: str,
        default_enabled: bool,
        task_cls: type[BaseNikkeTask],
        mode: str,
        summary: dict[str, str],
        *,
        recover_lobby_on_error: bool,
        by_player: bool = False,
        scheduled_tasks: set[str] | None = None,
        scheduled_item_settings: dict[str, Any] | None = None,
    ) -> tuple[bool, bool, bool]:
        """执行单条子流水线（含 FrozenWatch/ItemClock/通知抑制与幂等重试），返回 (stopped, failed, errored)。"""
        if self._is_stopped():
            return True, False, False

        if scheduled_tasks is not None:
            if config_key not in scheduled_tasks:
                self.log_info(f"跳过非本轮指定子任务：{config_key}")
                self._record_skip(config_key, "未包含在本次定时清单", summary)
                return False, False, False
        elif not self.config.get(config_key, default_enabled):
            self.log_info(f"跳过未启用子任务：{config_key}")
            self._record_skip(config_key, "未启用", summary)
            return False, False, False

        is_weekly = config_key in WEEKLY_PIPELINE_KEYS
        if mode == RUN_MODE_INCOMPLETE:
            hist = run_history.default_store()
            already_done = hist.done_this_week(config_key) if is_weekly else hist.done_today(config_key)
            if already_done:
                reason = "本周已完成" if is_weekly else "今日已完成"
                self.log_info(f"跳过{reason}子任务：{config_key}")
                self._record_skip(config_key, reason, summary)
                return False, False, False

            sched = scheduler.default_store()
            if not by_player and not sched.is_due(config_key):
                mins = max(1, round(sched.backoff_remaining_minutes(config_key)))
                if sched.last_run_ok(config_key) is False:
                    reason = f"上次失败，约 {mins} 分钟后再试"
                else:
                    reason = f"未到下次执行时间（约 {mins} 分钟后）"
                self.log_info(f"按调度账本跳过子任务 {config_key}：{reason}")
                self._record_skip(config_key, reason, summary)
                return False, False, False

        frozen_retry = bool(getattr(task_cls, "frozen_retry", False))
        failure_retry_attr = getattr(task_cls, "failure_retry", None)
        failure_retry = frozen_retry if failure_retry_attr is None else bool(failure_retry_attr)
        max_attempts = 2 if (frozen_retry or failure_retry) else 1

        self.current_subtask_name = config_key
        run_report.row_started(config_key)
        t0 = time.monotonic()
        wall_started = time.time()

        try:
            last_why = "未完成"
            subtask: BaseNikkeTask | None = None
            for attempt in range(1, max_attempts + 1):
                if self._is_stopped():
                    summary[config_key] = "stopped"
                    run_report.row_ended(config_key, run_report.SKIP, "手动停止")
                    return True, False, False

                subtask = self._build_subtask(task_cls)
                subtask._parent_task = self
                if hasattr(subtask, "_enabled"):
                    subtask._enabled = not self._is_stopped()
                if scheduled_item_settings:
                    for opt_k, opt_v in scheduled_item_settings.items():
                        subtask.config[opt_k] = opt_v
                if getattr(subtask, "_frozen_watch", None) is None:
                    subtask._frozen_watch = FrozenWatch()
                subtask._item_clock = ItemClock(item_limit_seconds(config_key), config_key)
                self._active_subtask = subtask

                child_begun = time.time()
                status_before = task_info_snapshot(subtask).get("状态")
                try:
                    with task_notifications.suppress_task_completion_notifications(subtask):
                        child_ok = subtask.run()
                except (TaskDisabledException, FinishedException):
                    summary[config_key] = "stopped"
                    run_report.row_ended(config_key, run_report.SKIP, "手动停止")
                    return True, False, False
                except FrozenScreen as exc:
                    why = str(exc).strip() or getattr(subtask, "_why", "") or "画面长时间无响应"
                    last_why = why
                    problem_report.note_stuck(
                        subtask,
                        getattr(subtask, "_last_step_label", "") or why,
                    )
                    self.log_error(f"子任务 {config_key} 第 {attempt} 次触发卡死看门狗：{why}")
                    if self._game_crashed() and self._restart_after_crash():
                        continue
                    if attempt == max_attempts or not frozen_retry:
                        problem_report.note_problem(subtask, "fail", why)
                    self._recover_from_freeze(subtask, recover_lobby_on_error)
                    if attempt == 1 and frozen_retry and not self._is_stopped():
                        self.log_info(f"子任务 {config_key} 为幂等任务，回到大厅后自动重试第 2 次")
                        continue
                    dur = max(0.0, time.monotonic() - t0)
                    summary[config_key] = "incomplete"
                    self._failed_items.append(config_key)
                    run_report.row_ended(config_key, run_report.FAIL, why)
                    if self._persist_history:
                        run_history.default_store().record(
                            config_key, ok=False, note=why, duration=dur
                        )
                        scheduler.default_store().delay_after_run(config_key, ok=False)
                    return False, True, False
                except Exception as exc:
                    reraise_if_stopping()
                    dur = max(0.0, time.monotonic() - t0)
                    problem_report.note_give_up(subtask, subtask._peek_latest_frame())
                    problem_report.note_problem(subtask, "error", str(exc))
                    self.log_error(f"子任务 {config_key} 异常中断: {exc}", exception=exc)
                    summary[config_key] = "error"
                    self._failed_items.append(config_key)
                    run_report.row_ended(config_key, run_report.FAIL, str(exc))
                    if self._persist_history:
                        run_history.default_store().record(
                            config_key, ok=False, note=str(exc), duration=dur
                        )
                        scheduler.default_store().delay_after_run(config_key, ok=False)
                    if recover_lobby_on_error:
                        self._recover_after_failure(subtask, config_key, "异常后")
                    return False, True, True
                finally:
                    subtask._frozen_watch = None
                    subtask._item_clock = None
                    subtask._parent_task = None
                    if self._active_subtask is subtask:
                        self._active_subtask = None

                if self._is_stopped() or getattr(subtask, "enabled", True) is False:
                    summary[config_key] = "stopped"
                    run_report.row_ended(config_key, run_report.SKIP, "手动停止")
                    return True, False, False

                if child_ok:
                    done_already = self._get_done_already_note(subtask)
                    if done_already:
                        self.log_info(f"子任务 {config_key} 已跳过：{done_already}")
                        summary[config_key] = "ok"
                        if config_key not in self._skipped_items:
                            self._skipped_items.append(config_key)
                        run_report.row_ended(config_key, run_report.SKIP, done_already)
                        return False, False, False

                    dur = max(0.0, time.monotonic() - t0)
                    summary[config_key] = "ok"
                    self._completed_items.append(config_key)
                    run_report.row_ended(config_key, run_report.DONE, "")
                    if self._persist_history:
                        run_history.default_store().record(config_key, ok=True, duration=dur)
                        scheduler.default_store().delay_after_run(config_key, ok=True)
                        if is_weekly:
                            weekly_ticks.mark_done(
                                self.config,
                                config_key,
                                started=wall_started,
                            )
                    return False, False, False

                # child_ok is False: 先提炼失败原因并定格现场，再决定闪退恢复/重试/回大厅
                raw_why = str(getattr(subtask, "_why", "") or "").strip()
                if not raw_why:
                    extracted = failure_reason.reason_for(
                        subtask, child_begun, str(status_before or "")
                    )
                    raw_why = "" if extracted == failure_reason.NO_REASON else extracted
                last_why = raw_why or "未完成"
                problem_report.note_give_up(subtask, subtask._peek_latest_frame())

                if self._game_crashed() and self._restart_after_crash():
                    continue

                if attempt == 1 and failure_retry and not self._is_stopped():
                    self.log_info(
                        f"子任务 {config_key} 第 1 次未成功（{last_why}），回大厅后重试第 2 次"
                    )
                    if recover_lobby_on_error:
                        self._recover_after_failure(subtask, config_key, "重试前")
                    continue

            if subtask is not None:
                problem_report.note_problem(subtask, "fail", last_why)
                if recover_lobby_on_error:
                    self._recover_after_failure(subtask, config_key, "失败后")
            dur = max(0.0, time.monotonic() - t0)
            summary[config_key] = "incomplete"
            self._failed_items.append(config_key)
            run_report.row_ended(config_key, run_report.FAIL, last_why)
            if self._persist_history:
                run_history.default_store().record(
                    config_key, ok=False, note=last_why, duration=dur
                )
                scheduler.default_store().delay_after_run(config_key, ok=False)
            return False, True, False
        finally:
            self._active_subtask = None
            self.current_subtask_name = ""

    def _scheduled_option(self, attr: str) -> bool:
        if not self._scheduled_run:
            return False
        try:
            return bool(getattr(scheduled_start.load(), attr, False))
        except Exception:
            return False

    def _run_post_actions(self, *, clean: bool, stopped: bool) -> None:
        if stopped or not clean:
            return

        close_game_wanted = bool(self.config.get(CLOSE_GAME_KEY, False)) or self._scheduled_option(
            "close_game"
        )
        if close_game_wanted:
            try:
                if self._is_real_ok_executor():
                    game_size.give_back_now(self)
                closed = game_process.close_game()
                if closed:
                    self.log_info("今日日常全部完成，已关闭游戏。")
                    run_report.set_notice("今日日常全部完成，已关闭游戏")
                else:
                    self.log_warning("日常完成，但未能自动关闭游戏。")
            except Exception as exc:
                self.log_error(f"日常完成后关闭游戏失败：{exc}")

        shutdown_wanted = bool(self.config.get(AUTO_SHUTDOWN_KEY, False)) or self._scheduled_option(
            "shutdown"
        )
        if shutdown_wanted:
            if desktop_clone.in_clone():
                self.log_info(CLONE_NO_SHUTDOWN_NOTE)
                run_report.set_notice(CLONE_NO_SHUTDOWN_NOTE)
            else:
                try:
                    scheduled = _schedule_system_shutdown(SHUTDOWN_COUNTDOWN_SECONDS)
                    if scheduled:
                        msg = f"今日日常已全部完成，{SHUTDOWN_COUNTDOWN_SECONDS} 秒后自动关机（取消请执行 shutdown /a）。"
                        self.info_set("状态", msg)
                        self.log_info(msg, notify=True)
                    else:
                        self.log_error("系统拒绝了自动关机计划，本次关机未执行。")
                except (OSError, subprocess.SubprocessError) as exc:
                    self.log_error(f"自动关机调用失败：{exc}")

        close_clone_wanted = bool(self.config.get(CLOSE_CLONE_KEY, False))
        if close_clone_wanted and desktop_clone.in_clone():
            self._end_clone_after_run = True
            run_report.set_notice("日常全部完成，即将关闭桌面分身")

    def _close_clone_if_planned(self) -> None:
        if not self._end_clone_after_run:
            return
        self._end_clone_after_run = False
        how = (
            desktop_clone.END_MOVE_TO_DESKTOP
            if self.config.get(CLOSE_CLONE_HOW_KEY) == CLOSE_CLONE_MOVE
            else desktop_clone.END_JUST_CLOSE
        )

        def _do_close() -> None:
            time.sleep(CLOSE_CLONE_DELAY_SECONDS)
            try:
                desktop_clone.end_from_inside(how)
            except Exception as exc:
                self.log_error(f"关闭桌面分身失败：{exc}")

        threading.Thread(target=_do_close, name="yes-nk-close-clone", daemon=True).start()

    def run(self) -> dict[str, str]:
        mode, by_player = self._consume_run_mode_detail()
        self._scheduled_run = bool(scheduled_start.take_run_pending())
        raw_sched_tasks = scheduled_start.take_run_tasks()
        scheduled_tasks: set[str] | None = set(raw_sched_tasks) if raw_sched_tasks is not None else None
        scheduled_settings = scheduled_start.take_run_settings() or {}

        self._completed_items = []
        self._failed_items = []
        self._skipped_items = []
        self._crash_restarts = 0
        self._end_clone_after_run = False
        self._saw_game_running = bool(
            self._is_real_ok_executor() and game_process.game_running() is True
        )

        self.log_info(f"========== 开始执行 YES-NK 全量日常一条龙（模式: {mode}） ==========")
        near_miss.reset()
        batch_t0 = time.monotonic()
        summary: dict[str, str] = {}
        rows = [(key, key) for key, _cat, _def, _cls in ALL_PIPELINE_SPECS]
        run_report.begin(self.name, mode, rows)
        if self._scheduled_run:
            run_report.mark("scheduled", True)

        stopped = False
        has_failure = False
        has_error = False
        setup_aborted = False

        with problem_report.run_scope(self) as scope:
            wait_limits.set_loading_reader(self.detect_loading_sign)
            wait_limits.set_popup_closer(self.handle_common_popups)
            try:
                with (
                    keep_awake.released_after(True),
                    contextlib.ExitStack() as runtime_stack,
                ):
                    if self._is_real_ok_executor():
                        runtime_stack.enter_context(game_size.fixed_for_run(self))

                    # 1. 开跑前检查（账号清单完整性 + 环境/维护检查）
                    acc_stop = setup_check.accounts_stop(self)
                    if acc_stop:
                        setup_aborted = True
                        run_report.set_notice(acc_stop)
                        self._update_progress_info(
                            status=f"开跑前检查未通过：{acc_stop}",
                            current_subtask="-",
                            step="开跑前检查",
                            done_count=0,
                            total_count=0,
                        )
                        return summary

                    look_stop = setup_check.look(self)
                    if look_stop:
                        setup_aborted = True
                        run_report.set_notice(look_stop)
                        self._update_progress_info(
                            status=f"开跑前检查中止：{look_stop}",
                            current_subtask="-",
                            step="开跑前检查",
                            done_count=0,
                            total_count=0,
                        )
                        return summary

                    # 2. 周常勾选同步（仅常规非定时覆盖清单时）
                    if scheduled_tasks is None and self._persist_history:
                        weekly_pairs = [
                            (key, key)
                            for key, _cat, _def, _cls in ALL_PIPELINE_SPECS
                            if key in WEEKLY_PIPELINE_KEYS
                        ]
                        try:
                            weekly_ticks.sync(
                                self.config,
                                weekly_pairs,
                                run_history.default_store().last_run,
                            )
                        except Exception:
                            pass

                    total_planned = sum(
                        1
                        for key, _cat, default_en, _cls in ALL_PIPELINE_SPECS
                        if (
                            (scheduled_tasks is not None and key in scheduled_tasks)
                            or (scheduled_tasks is None and self.config.get(key, default_en))
                        )
                    )
                    processed_planned = 0
                    continue_on_failure = bool(self.config.get(CONTINUE_ON_FAILURE_KEY, True))
                    self._update_progress_info(
                        status="运行中",
                        current_subtask=ALL_PIPELINE_SPECS[0][0],
                        step="准备执行日常流水线",
                        done_count=0,
                        total_count=total_planned,
                    )

                    first_key, _first_cat, first_default, first_cls = ALL_PIPELINE_SPECS[0]
                    first_planned = (
                        (scheduled_tasks is not None and first_key in scheduled_tasks)
                        or (scheduled_tasks is None and self.config.get(first_key, first_default))
                    )
                    s0, f0, e0 = self._run_one_pipeline(
                        first_key,
                        first_default,
                        first_cls,
                        mode,
                        summary,
                        recover_lobby_on_error=False,
                        by_player=by_player,
                        scheduled_tasks=scheduled_tasks,
                        scheduled_item_settings=scheduled_settings.get(first_key),
                    )
                    stopped = stopped or s0
                    has_failure = has_failure or f0
                    has_error = has_error or e0
                    if first_planned:
                        processed_planned += 1
                    self._update_progress_info(
                        status="已停止" if stopped else "运行中",
                        current_subtask=first_key,
                        step="完成登录与签到阶段",
                        done_count=processed_planned,
                        total_count=total_planned,
                    )

                    if not stopped and (not has_failure or continue_on_failure):
                        if not self.ensure_in_lobby():
                            self.log_error("初始化未能确认大厅界面，请检查游戏是否已完成登录且保持 16:9 画面。")
                            problem_report.note_problem(self, "fail", "初始化未能确认大厅界面")
                            summary["init"] = "failed"
                            has_failure = True
                            self._update_progress_info(
                                status="失败：初始化未能确认大厅界面",
                                current_subtask="-",
                                step="确认大厅失败",
                                done_count=processed_planned,
                                total_count=total_planned,
                            )
                            return summary

                        for config_key, _category, default_enabled, task_cls in ALL_PIPELINE_SPECS[1:]:
                            is_planned = (
                                (scheduled_tasks is not None and config_key in scheduled_tasks)
                                or (scheduled_tasks is None and self.config.get(config_key, default_enabled))
                            )
                            if is_planned:
                                self._update_progress_info(
                                    status=f"正在执行：{config_key}",
                                    current_subtask=config_key,
                                    step=f"执行 {config_key}",
                                    done_count=processed_planned,
                                    total_count=total_planned,
                                )
                            s, f, e = self._run_one_pipeline(
                                config_key,
                                default_enabled,
                                task_cls,
                                mode,
                                summary,
                                recover_lobby_on_error=True,
                                by_player=by_player,
                                scheduled_tasks=scheduled_tasks,
                                scheduled_item_settings=scheduled_settings.get(config_key),
                            )
                            stopped = stopped or s
                            has_failure = has_failure or f
                            has_error = has_error or e
                            if is_planned:
                                processed_planned += 1
                            self._update_progress_info(
                                status="已停止" if stopped else "运行中",
                                current_subtask=config_key,
                                step=f"{config_key} 已结束",
                                done_count=processed_planned,
                                total_count=total_planned,
                            )
                            if stopped:
                                break
                            if (f or e) and not continue_on_failure:
                                self.log_info(f"配置为遇失败即停止，已在「{config_key}」后结束本轮批处理。")
                                break

                    if not stopped:
                        clean = not (has_failure or has_error) and summary.get("init") != "failed"
                        self._run_post_actions(clean=clean, stopped=stopped)
            finally:
                wait_limits.set_loading_reader(None)
                wait_limits.set_popup_closer(None)
                self._active_subtask = None
                self.current_subtask_name = ""
                if setup_aborted:
                    ended = run_report.ENDED_SETUP
                elif stopped or self._is_stopped():
                    ended = run_report.ENDED_STOPPED
                elif summary.get("init") == "failed":
                    ended = run_report.ENDED_FAILED
                elif has_error and not any(v == "ok" for v in summary.values()):
                    ended = run_report.ENDED_ERROR
                elif has_failure:
                    ended = run_report.ENDED_FAILED
                else:
                    ended = run_report.ENDED_DONE

                final_status = {
                    run_report.ENDED_DONE: "全部完成",
                    run_report.ENDED_FAILED: "部分项目失败",
                    run_report.ENDED_ERROR: "异常中断",
                    run_report.ENDED_STOPPED: "手动停止",
                    run_report.ENDED_SETUP: "开跑前检查未通过",
                }.get(ended, "已结束")
                self._update_progress_info(
                    status=final_status,
                    current_subtask="-",
                    step=final_status,
                )

                run_report.finish(ended)
                scope.ended = problem_report.SETUP if setup_aborted else ended
                scope.result = not (has_failure or has_error or stopped or setup_aborted)
                scope.report = run_report.latest()
                if (
                    self._persist_history
                    and not stopped
                    and not setup_aborted
                    and summary.get("init") != "failed"
                ):
                    run_history.default_store().record(
                        self.name,
                        ok=not has_failure,
                        duration=max(0.0, time.monotonic() - batch_t0),
                    )
                self._close_clone_if_planned()

        self.log_info(f"========== 全量日常一条龙结束：{summary} ==========", notify=True)
        return summary
