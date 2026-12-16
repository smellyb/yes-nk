"""Persisted next-run scheduler (ALAS/NKAS 式调度内核).

每个受调度任务在 ``configs/task_schedule.json`` 中持久化一个"下次运行时间"
（``next_run``），对应 ALAS/NKAS 中每个任务的 ``Scheduler.NextRun``：

- 任务成功后按策略推迟：日常任务推迟到下一次游戏日刷新（UTC+8 04:00），
  周常任务推迟到下周一 04:00；配置了成功间隔的任务取锚点与间隔中更近者。
- 任务失败后按失败间隔退避（默认 30 分钟；前 2 次失败快速重试 5 分钟），
  不推进锚点，避免立即死循环重跑。没有定时器会自动拉起任务，退避到期后的
  重试发生在用户下一次点「执行剩余」时。
- 账本随配置文件落盘，重启脚本后原样读回；未到期的任务即视为"不必执行"。
- ``mark_due_now`` 对应 ALAS 的 ``task_call``：把某任务的 next_run 拉回当前
  时刻，强制其在下一次调度检查时被执行。

调度门禁只作用于"执行剩余"模式；用户手动点击任务视为强制立即执行。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import threading
import time

from yes_nk.compat.safe_json import read_json_file, write_text_atomic
from yes_nk.utils import accounts
from yes_nk.utils.game_day import (
    DAILY_REFRESH_HOUR,
    GAME_TZ,
    next_daily_reset_ts,
    next_weekly_reset_ts,
)

logger = logging.getLogger(__name__)

STORE_VERSION = 1
DEFAULT_FILE = ("configs", "task_schedule.json")
DEFAULT_PATH = Path(__file__).resolve().parents[2] / "configs" / "task_schedule.json"

# 任务失败后的默认退避分钟数。
DEFAULT_FAILURE_INTERVAL_MINUTES = 30.0
# The first failures in a row are retried soon; only a task that keeps
# failing waits the full interval.
QUICK_RETRY_MINUTES = 5.0
QUICK_RETRY_FAILURES = 2


def _to_game(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=GAME_TZ)


def next_daily_anchor_ts(now: float | None = None) -> float:
    """Return the next game-day refresh (04:00 UTC+8) strictly after ``now``."""
    return next_daily_reset_ts(now)


def next_weekly_anchor_ts(now: float | None = None) -> float:
    """Return the next Monday 04:00 UTC+8 strictly after ``now``."""
    return next_weekly_reset_ts(now)


@dataclass(frozen=True)
class SchedulePolicy:
    """How a task's next_run is postponed after a run."""

    anchor: str | None = "daily"
    success_interval_minutes: float = 0.0
    failure_interval_minutes: float = DEFAULT_FAILURE_INTERVAL_MINUTES


# 受调度任务注册表，键为任务显示名（与 run_history / DailyTask config_key 同名）。
# 日常类锚定 04:00（UTC+8），周常锚定周一 04:00。
TASK_POLICIES: dict[str, SchedulePolicy] = {
    "启动登录与签到奖励": SchedulePolicy("daily"),
    "邮箱一键领取": SchedulePolicy("daily"),
    "好友友情点互赠": SchedulePolicy("daily"),
    "前哨基地收菜与一举歼灭": SchedulePolicy("daily"),
    "公告栏派遣收取与重派": SchedulePolicy("daily"),
    "付费商店免费礼包领取": SchedulePolicy("daily"),
    "道具商店每日采购": SchedulePolicy("daily"),
    "社交点招募（日常 1 抽）": SchedulePolicy("daily"),
    "妮姬咨询与好感送礼": SchedulePolicy("daily"),
    "装备升级（日常 1 次）": SchedulePolicy("daily"),
    "同步器与循环室升级": SchedulePolicy("daily"),
    "更生馆每日进度领取": SchedulePolicy("daily"),
    "拦截战挑战与快速扫荡": SchedulePolicy("daily"),
    "模拟室每日快速通关": SchedulePolicy("daily"),
    "竞技场（新人 + 特殊 + 冠军）": SchedulePolicy("daily"),
    "每日任务与活跃奖励领取": SchedulePolicy("daily"),
    "通行证 (PASS) 奖励领取": SchedulePolicy("daily"),
    "无限之塔（企业塔每日推进）": SchedulePolicy("weekly"),
    "协同作战自动匹配": SchedulePolicy("weekly"),
    "单人突击每日快速战斗": SchedulePolicy("weekly"),
    "联盟突袭 (Beta)": SchedulePolicy("weekly"),
    "大型活动刷取与签到": SchedulePolicy("weekly"),
}


def policy_for(task_name: str) -> SchedulePolicy | None:
    return TASK_POLICIES.get(str(task_name))


def _success_next_run(policy: SchedulePolicy, moment: float) -> float | None:
    """When a task that succeeded at ``moment`` is due again under ``policy``."""
    candidates: list[float] = []
    if policy.anchor == "daily":
        candidates.append(next_daily_anchor_ts(moment))
    elif policy.anchor == "weekly":
        candidates.append(next_weekly_anchor_ts(moment))
    if policy.success_interval_minutes > 0:
        candidates.append(moment + policy.success_interval_minutes * 60.0)
    return min(candidates) if candidates else None


class TaskScheduleStore:
    """JSON-backed ``task name -> next_run`` ledger surviving restarts."""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else DEFAULT_PATH
        # 执行器线程与主线程可能并发读写账本；写侧互斥。
        self._lock = threading.Lock()
        self._records: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        try:
            data = read_json_file(self.path)
        except Exception:
            data = None
        if not isinstance(data, dict):
            if data is not None:
                logger.warning(f"schedule file is not a dict, reset: {self.path}")
            self._records = {}
            return
        records = data.get("tasks")
        if data.get("version") != STORE_VERSION or not isinstance(records, dict):
            self._records = {}
            return
        self._records = {
            str(name): record
            for name, record in records.items()
            if isinstance(record, dict) and isinstance(record.get("next_run"), (int, float))
        }

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(
                self.path,
                json.dumps(
                    {"version": STORE_VERSION, "tasks": self._records},
                    ensure_ascii=False,
                    indent=1,
                ),
            )
        except Exception as exc:  # never let scheduling metadata break tasks
            logger.error(f"save schedule failed: {exc}")

    def next_run(self, task_name: str) -> float | None:
        record = self._records.get(str(task_name))
        if record is None:
            return None
        value = record.get("next_run")
        if not isinstance(value, (int, float)):
            return None
        value = float(value)
        # A success saved under an older, longer policy must not keep the
        # task waiting past today's policy.
        policy = policy_for(task_name)
        updated = record.get("updated")
        if record.get("ok") and policy is not None and isinstance(updated, (int, float)):
            again = _success_next_run(policy, float(updated))
            if again is not None:
                value = min(value, again)
        return value

    def last_run_ok(self, task_name: str) -> bool | None:
        record = self._records.get(str(task_name))
        if record is None:
            return None
        return bool(record.get("ok"))

    def is_due(self, task_name: str, now: float | None = None) -> bool:
        """No record or an expired next_run means the task is due."""
        next_run = self.next_run(task_name)
        if next_run is None:
            return True
        return next_run <= (time.time() if now is None else now)

    def backoff_remaining_minutes(self, task_name: str, now: float | None = None) -> float:
        """Minutes until the task becomes due; 0 when it is due right now."""
        next_run = self.next_run(task_name)
        if next_run is None:
            return 0.0
        remaining = next_run - (time.time() if now is None else now)
        return max(0.0, remaining / 60.0)

    def delay_after_run(
        self,
        task_name: str,
        ok: bool,
        now: float | None = None,
        policy: SchedulePolicy | None = None,
    ) -> float | None:
        """Postpone the task per ALAS ``task_delay`` semantics and persist it."""
        resolved = policy if policy is not None else policy_for(task_name)
        if resolved is None:
            return None
        moment = time.time() if now is None else now

        candidates: list[float] = []
        failures = 0
        if ok:
            again = _success_next_run(resolved, moment)
            if again is not None:
                candidates.append(again)
        else:
            with self._lock:
                previous = dict(self._records.get(str(task_name), {}))
                earlier = previous.get("failures", 1)
                if previous.get("ok", True) or not isinstance(earlier, int):
                    earlier = 0 if previous.get("ok", True) else 1
                failures = earlier + 1
            minutes = (
                min(QUICK_RETRY_MINUTES, resolved.failure_interval_minutes)
                if failures <= QUICK_RETRY_FAILURES
                else resolved.failure_interval_minutes
            )
            candidates.append(moment + minutes * 60.0)

        if not candidates:
            return None
        next_run = min(candidates)
        with self._lock:
            self._records[str(task_name)] = {
                "next_run": next_run,
                "ok": bool(ok),
                "updated": moment,
                "failures": 0 if ok else failures,
            }
            self._save()
        return next_run

    def mark_due_now(self, task_name: str, now: float | None = None) -> float:
        """Force the task due at ``now`` (ALAS ``task_call`` equivalent)."""
        moment = time.time() if now is None else now
        with self._lock:
            record = self._records.setdefault(str(task_name), {})
            record["next_run"] = moment
            record["updated"] = moment
            self._save()
        return moment


_default_store: TaskScheduleStore | None = None
_default_store_own = True  # False while a test put its own store in


def default_store() -> TaskScheduleStore:
    """The current game account's store: switching accounts hands out the
    other account's file from the next call on."""
    global _default_store
    wanted = accounts.scoped(DEFAULT_PATH)
    if _default_store is None or (
        _default_store_own and Path(_default_store.path) != Path(wanted)
    ):
        _default_store = TaskScheduleStore(wanted)
    return _default_store


def set_default_store(store: TaskScheduleStore | None) -> None:
    """Override the process-wide store (tests); None restores lazy creation."""
    global _default_store, _default_store_own
    _default_store = store
    _default_store_own = store is None


__all__ = [
    "DEFAULT_FAILURE_INTERVAL_MINUTES",
    "DEFAULT_FILE",
    "DEFAULT_PATH",
    "QUICK_RETRY_FAILURES",
    "QUICK_RETRY_MINUTES",
    "STORE_VERSION",
    "SchedulePolicy",
    "TASK_POLICIES",
    "TaskScheduleStore",
    "default_store",
    "next_daily_anchor_ts",
    "next_weekly_anchor_ts",
    "policy_for",
    "set_default_store",
]
