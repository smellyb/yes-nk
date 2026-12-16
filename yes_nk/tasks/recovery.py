"""任务失败/卡死后安全退回游戏大厅的封装模块（对齐 YES-BD2 tasks/recovery.py）。

封装 ``BaseNikkeTask.ensure_in_lobby()`` 并提供：
1. ``home_now(task)``：快速判断当前是否已处于大厅；
2. ``recover_to_home(task, attempts=None)``：在 ``FrozenWatch.paused`` 保护下执行回大厅，
   离开非大厅页面前定格现场到 ``problem_report.note_leaving_step`` 与 ``run_report.save_picture``，
   并在 ``task._recovery_why`` 记录恢复失败原因。
"""

from __future__ import annotations

import logging
from typing import Any

from yes_nk.tasks import problem_report, run_report
from yes_nk.utils.stop_exc import reraise_if_stopping

logger = logging.getLogger(__name__)


def _capture_recovery_frame(task: Any) -> Any:
    peek = getattr(task, "_peek_latest_frame", None)
    if callable(peek):
        try:
            frame = peek()
            if frame is not None:
                return frame
        except Exception:
            reraise_if_stopping()
    capture = getattr(task, "capture_frame", None)
    if callable(capture):
        try:
            return capture()
        except Exception:
            reraise_if_stopping()
    return None


def home_now(task: Any) -> bool:
    """快速判断当前是否处于 NIKKE 主大厅。"""
    in_lobby_fn = getattr(task, "in_lobby", None)
    if not callable(in_lobby_fn):
        return False
    try:
        return bool(in_lobby_fn())
    except Exception:
        reraise_if_stopping()
        return False


def _attempt_lobby_recovery(task: Any, attempts: int | None) -> bool:
    ensure_fn = getattr(task, "ensure_in_lobby", None)
    if not callable(ensure_fn):
        return False

    cfg = getattr(task, "config", None)
    restore_needed = False
    had_key = False
    prev_val: Any = None
    if attempts is not None and isinstance(cfg, dict):
        try:
            attempt_count = max(1, int(attempts))
        except (TypeError, ValueError):
            attempt_count = None
        if attempt_count is not None:
            had_key = "返回大厅最大重试次数" in cfg
            prev_val = cfg.get("返回大厅最大重试次数")
            cfg["返回大厅最大重试次数"] = attempt_count
            restore_needed = True
    try:
        return bool(ensure_fn())
    finally:
        if restore_needed and isinstance(cfg, dict):
            if had_key:
                cfg["返回大厅最大重试次数"] = prev_val
            else:
                cfg.pop("返回大厅最大重试次数", None)


def recover_to_home(task: Any, attempts: int | None = None) -> bool:
    """在 FrozenWatch.paused 保护下尝试返回大厅，并在失败/离开前保留现场。"""
    if home_now(task):
        task._recovery_why = ""
        return True

    frame = _capture_recovery_frame(task)
    if frame is not None:
        try:
            run_report.save_picture(frame, "recovery")
        except Exception:
            pass
        try:
            problem_report.note_leaving_step(task, frame)
        except Exception:
            pass

    watch = getattr(task, "_frozen_watch", None)
    if watch is not None:
        watch.paused += 1

    home = False
    try:
        home = _attempt_lobby_recovery(task, attempts)
        if home:
            task._recovery_why = ""
        else:
            task._recovery_why = str(getattr(task, "_why", "") or "未能返回游戏大厅")
        return home
    except Exception as exc:
        reraise_if_stopping()
        task._recovery_why = str(exc) or getattr(task, "_why", "") or "未能返回游戏大厅"
        logger.warning(f"recover_to_home failed: {exc}")
        return False
    finally:
        if watch is not None:
            watch.paused = max(0, watch.paused - 1)
            watch.pressed()
            if home:
                watch.fired = False
                watch.loading_hold = False


__all__ = ["home_now", "recover_to_home"]
