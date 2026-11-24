"""任务启停与暂停控制（对齐 YES-BD2 shell/actions.py）。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from yes_nk.gui.shell import data

_started_callbacks: list[Callable[[], None]] = []


def on_started(callback: Callable[[], None]) -> None:
    """注册任务启动或继续后的 UI 回调。"""
    if callback not in _started_callbacks:
        _started_callbacks.append(callback)


def clear_started_callbacks() -> None:
    _started_callbacks.clear()


def _notify_started() -> None:
    for cb in list(_started_callbacks):
        try:
            cb()
        except Exception:
            pass


def start(
    task: Any = None,
    run_mode: str | None = None,
    toggles: dict[str, bool] | None = None,
) -> tuple[bool, str]:
    """启动或继续任务；若分身已打开且空闲则自动投递至分身。"""
    from yes_nk.gui.shell import clone_flow

    target = task if task is not None else data.daily_task()
    if target is None:
        return False, "未连接到 ok-script 任务引擎"

    if getattr(target, "enabled", False) and getattr(target, "paused", False):
        target.unpause()
        _notify_started()
        return True, "已继续运行"

    if data.busy():
        running_name = getattr(data.current_task(), "name", "") or "其他任务"
        return False, f"「{running_name}」正在运行，请先停止"

    if clone_flow.busy_in_clone():
        return False, "工具正在桌面分身里跑，要在这里跑请先按停止"

    if toggles is not None:
        data.sync_toggles_to_daily_task(toggles)

    if clone_flow.hand_to_clone(target, run_mode=run_mode):
        _notify_started()
        return True, "已交给桌面分身运行，进度将实时同步到这里"

    if run_mode and hasattr(target, "request_run_mode"):
        target.request_run_mode(run_mode)

    try:
        og_obj = data.og()
        app = getattr(og_obj, "app", None)
        start_ctrl = getattr(app, "start_controller", None)
        if start_ctrl is not None and hasattr(start_ctrl, "start"):
            start_ctrl.start(target)
        elif hasattr(target, "enable"):
            target.enable()
        else:
            return False, "ok-script 启动控制器不可用"
    except Exception as exc:
        return False, f"启动失败：{exc}"

    _notify_started()
    return True, f"已启动「{getattr(target, 'name', target)}」"


def toggle_pause(task: Any = None) -> tuple[bool, str]:
    """暂停或继续当前本地任务（若本地空闲且分身运行中则远程控制分身）。"""
    from yes_nk.gui.shell import clone_flow

    current = task if task is not None else (data.current_task() if data.busy() else None)
    if current is not None:
        if getattr(current, "paused", False):
            current.unpause()
            return True, "已继续运行"
        current.pause()
        return True, "已暂停运行"

    if task is None:
        remote = clone_flow.remote_task()
        if remote is not None:
            cmd = "resume" if remote.paused else "pause"
            clone_flow.remote_control(cmd)
            return True, (
                "已向桌面分身发送继续指令" if cmd == "resume" else "已向桌面分身发送暂停指令"
            )

    return False, "当前没有运行中的任务"


def stop(task: Any = None) -> tuple[bool, str]:
    """停止当前本地任务（若本地空闲且分身运行中则远程停止分身任务）。"""
    from yes_nk.gui.shell import clone_flow

    current = task if task is not None else (data.current_task() if data.busy() else None)
    if current is not None:
        if hasattr(current, "disable"):
            current.disable()
        if hasattr(current, "unpause"):
            current.unpause()
        return True, "已发送停止指令"

    if task is None:
        remote = clone_flow.remote_task()
        if remote is not None:
            clone_flow.remote_control("stop")
            return True, "已向桌面分身发送停止指令"

    return False, "当前没有运行中的任务"
