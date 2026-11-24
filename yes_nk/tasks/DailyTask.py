"""全量日常一条龙总控任务（完整承接 Shinarin/MaaNikke 全部 22 条流水线）。

对齐 YES-BD2 DailyBatchTask 闭环编排：
- 支持全量运行（all）与仅运行今日未完成项（incomplete）；
- 为每条子流水线挂载 FrozenWatch 死屏看门狗，遇卡死自动 ESC 回大厅，可幂等任务自动重试 1 次；
- 配置 wait_limits 加载检测与弹窗清理回调，结束时通过 keep_awake 归还电源策略；
- 实时写入 run_report 内存进度并在结束时持久化 run_reports.json 与当日流水与 run_history。
"""

from __future__ import annotations

import time
from typing import Any

from yes_nk.config import load_user_overrides
from yes_nk.tasks import run_history, run_report
from yes_nk.tasks.AdviseGiftTask import AdviseGiftTask
from yes_nk.tasks.ArenaTask import ArenaTask
from yes_nk.tasks.AutoLoginTask import AutoLoginTask
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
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
from yes_nk.utils import keep_awake, wait_limits
from yes_nk.utils.frozen_screen import FrozenScreen, FrozenWatch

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

        overrides = load_user_overrides()
        saved_toggles = overrides.get("daily_toggles", {})
        for k, v in self.default_config.items():
            if isinstance(saved_toggles, dict) and k in saved_toggles:
                self.config.setdefault(k, bool(saved_toggles[k]))
            else:
                self.config.setdefault(k, v)

        self._init_args = args
        self._init_kwargs = kwargs
        self._requested_run_mode: tuple[str, float] | None = None
        self.current_subtask_name: str = ""
        self._persist_history: bool = True

    def request_run_mode(self, mode: str) -> None:
        """为下一次运行指定模式（all=全部已勾选, incomplete=仅跑今日未完成）。"""
        if mode in _VALID_RUN_MODES:
            self._requested_run_mode = (mode, time.monotonic())
        else:
            self._requested_run_mode = None

    def _consume_run_mode(self) -> str:
        req = self._requested_run_mode
        self._requested_run_mode = None
        if req is None:
            return RUN_MODE_ALL
        mode, requested_at = req
        if time.monotonic() - requested_at > REQUESTED_RUN_MODE_VALIDITY_SECONDS:
            return RUN_MODE_ALL
        return mode

    def _is_stopped(self) -> bool:
        return getattr(self, "enabled", True) is False

    def _build_subtask(self, task_cls: type[BaseNikkeTask]) -> BaseNikkeTask:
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
        return subtask

    def _safe_back_to_lobby(self, config_key: str, phase: str) -> None:
        try:
            self.back_to_lobby()
        except (TaskDisabledException, FinishedException):
            raise
        except Exception as rec_exc:
            self.log_error(f"子任务 {config_key} {phase}回大厅兜底失败: {rec_exc}")

    def _recover_from_freeze(self, subtask: BaseNikkeTask, recover_lobby: bool) -> None:
        try:
            subtask.send_key("ESC")
        except Exception:
            pass
        if recover_lobby:
            try:
                self.back_to_lobby()
            except Exception:
                pass

    def _run_one_pipeline(
        self,
        config_key: str,
        default_enabled: bool,
        task_cls: type[BaseNikkeTask],
        mode: str,
        summary: dict[str, str],
        *,
        recover_lobby_on_error: bool,
    ) -> tuple[bool, bool, bool]:
        """执行单条子流水线（含 FrozenWatch 监控与幂等自动重试），返回 (stopped, failed, errored)。"""
        if self._is_stopped():
            return True, False, False

        if not self.config.get(config_key, default_enabled):
            summary[config_key] = "skipped"
            self.log_info(f"跳过未启用子任务：{config_key}")
            run_report.row_ended(config_key, run_report.SKIP, "未启用")
            return False, False, False

        if mode == RUN_MODE_INCOMPLETE and run_history.default_store().done_today(config_key):
            summary[config_key] = "skipped"
            self.log_info(f"跳过今日已完成子任务：{config_key}")
            run_report.row_ended(config_key, run_report.SKIP, "今日已完成")
            return False, False, False

        frozen_retry = bool(getattr(task_cls, "frozen_retry", False))
        failure_retry_attr = getattr(task_cls, "failure_retry", None)
        failure_retry = frozen_retry if failure_retry_attr is None else bool(failure_retry_attr)
        max_attempts = 2 if (frozen_retry or failure_retry) else 1

        self.current_subtask_name = config_key
        run_report.row_started(config_key)
        t0 = time.monotonic()

        try:
            last_why = "未完成"
            for attempt in range(1, max_attempts + 1):
                if self._is_stopped():
                    summary[config_key] = "stopped"
                    run_report.row_ended(config_key, run_report.SKIP, "手动停止")
                    return True, False, False

                subtask = self._build_subtask(task_cls)
                if getattr(subtask, "_frozen_watch", None) is None:
                    subtask._frozen_watch = FrozenWatch()

                try:
                    ok = subtask.run()
                except (TaskDisabledException, FinishedException):
                    summary[config_key] = "stopped"
                    run_report.row_ended(config_key, run_report.SKIP, "手动停止")
                    return True, False, False
                except FrozenScreen as exc:
                    why = str(exc).strip() or getattr(subtask, "_why", "") or "画面长时间无响应"
                    last_why = why
                    self.log_error(f"子任务 {config_key} 第 {attempt} 次触发卡死看门狗：{why}")
                    self._recover_from_freeze(subtask, recover_lobby_on_error)
                    if attempt == 1 and frozen_retry and not self._is_stopped():
                        self.log_info(f"子任务 {config_key} 为幂等任务，回到大厅后自动重试第 2 次")
                        continue
                    dur = max(0.0, time.monotonic() - t0)
                    summary[config_key] = "incomplete"
                    run_report.row_ended(config_key, run_report.FAIL, why)
                    if self._persist_history:
                        run_history.default_store().record(
                            config_key, ok=False, note=why, duration=dur
                        )
                    return False, True, False
                except Exception as exc:
                    dur = max(0.0, time.monotonic() - t0)
                    self.log_error(f"子任务 {config_key} 异常中断: {exc}", exception=exc)
                    summary[config_key] = "error"
                    run_report.row_ended(config_key, run_report.FAIL, str(exc))
                    if self._persist_history:
                        run_history.default_store().record(
                            config_key, ok=False, note=str(exc), duration=dur
                        )
                    if recover_lobby_on_error:
                        self._safe_back_to_lobby(config_key, "异常后")
                    return False, True, True
                finally:
                    subtask._frozen_watch = None

                if self._is_stopped() or getattr(subtask, "enabled", True) is False:
                    summary[config_key] = "stopped"
                    run_report.row_ended(config_key, run_report.SKIP, "手动停止")
                    return True, False, False

                if ok:
                    dur = max(0.0, time.monotonic() - t0)
                    summary[config_key] = "ok"
                    run_report.row_ended(config_key, run_report.DONE, "")
                    if self._persist_history:
                        run_history.default_store().record(config_key, ok=True, duration=dur)
                    return False, False, False

                last_why = getattr(subtask, "_why", "") or "未完成"
                if attempt == 1 and failure_retry and not self._is_stopped():
                    self.log_info(
                        f"子任务 {config_key} 第 1 次未成功（{last_why}），回大厅后重试第 2 次"
                    )
                    if recover_lobby_on_error:
                        self._safe_back_to_lobby(config_key, "重试前")
                    continue

            dur = max(0.0, time.monotonic() - t0)
            summary[config_key] = "incomplete"
            run_report.row_ended(config_key, run_report.FAIL, last_why)
            if self._persist_history:
                run_history.default_store().record(
                    config_key, ok=False, note=last_why, duration=dur
                )
            return False, True, False
        finally:
            self.current_subtask_name = ""

    def run(self) -> dict[str, str]:
        mode = self._consume_run_mode()
        self.log_info(f"========== 开始执行 YES-NK 全量日常一条龙（模式: {mode}） ==========")
        batch_t0 = time.monotonic()
        summary: dict[str, str] = {}
        rows = [(key, key) for key, _cat, _def, _cls in ALL_PIPELINE_SPECS]
        run_report.begin(self.name, mode, rows)

        stopped = False
        has_failure = False
        has_error = False

        wait_limits.set_loading_reader(self.detect_loading_sign)
        wait_limits.set_popup_closer(self.handle_common_popups)
        try:
            with keep_awake.released_after(True):
                first_key, _first_cat, first_default, first_cls = ALL_PIPELINE_SPECS[0]
                s0, f0, e0 = self._run_one_pipeline(
                    first_key,
                    first_default,
                    first_cls,
                    mode,
                    summary,
                    recover_lobby_on_error=False,
                )
                stopped = stopped or s0
                has_failure = has_failure or f0
                has_error = has_error or e0

                if not stopped:
                    if not self.ensure_in_lobby():
                        self.log_error("初始化未能确认大厅界面，请检查游戏是否已完成登录且保持 16:9 画面。")
                        summary["init"] = "failed"
                        has_failure = True
                        return summary

                    for config_key, _category, default_enabled, task_cls in ALL_PIPELINE_SPECS[1:]:
                        s, f, e = self._run_one_pipeline(
                            config_key,
                            default_enabled,
                            task_cls,
                            mode,
                            summary,
                            recover_lobby_on_error=True,
                        )
                        stopped = stopped or s
                        has_failure = has_failure or f
                        has_error = has_error or e
                        if stopped:
                            break
        finally:
            wait_limits.set_loading_reader(None)
            wait_limits.set_popup_closer(None)
            self.current_subtask_name = ""
            if stopped or self._is_stopped():
                ended = run_report.ENDED_STOPPED
            elif summary.get("init") == "failed":
                ended = run_report.ENDED_FAILED
            elif has_error and not any(v == "ok" for v in summary.values()):
                ended = run_report.ENDED_ERROR
            elif has_failure:
                ended = run_report.ENDED_FAILED
            else:
                ended = run_report.ENDED_DONE

            run_report.finish(ended)
            if self._persist_history and not stopped and summary.get("init") != "failed":
                run_history.default_store().record(
                    self.name,
                    ok=not has_failure,
                    duration=max(0.0, time.monotonic() - batch_t0),
                )

        self.log_info(f"========== 全量日常一条龙结束：{summary} ==========", notify=True)
        return summary
