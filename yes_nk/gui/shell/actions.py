"""任务启停与暂停控制（对齐 YES-BD2 shell/actions.py）。"""

from __future__ import annotations

from collections.abc import Callable, Iterable
import logging
from typing import Any

from yes_nk.gui.shell import data

logger = logging.getLogger(__name__)

_started_callbacks: list[Callable[[], None]] = []


def on_started(callback: Callable[[], None]) -> None:
    """注册任务启动或继续后的 UI 回调。"""
    if callback not in _started_callbacks:
        _started_callbacks.append(callback)


def remove_started(callback: Callable[[], None]) -> None:
    """移除已注册的启动回调（窗口关闭时清理）。"""
    try:
        _started_callbacks.remove(callback)
    except ValueError:
        pass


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


def toggle_pause(task: Any = None, source: str = "ui") -> tuple[bool, str]:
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
            if hasattr(clone_flow, "log_remote_press"):
                try:
                    clone_flow.log_remote_press(cmd, source)
                except Exception:
                    pass
            return True, (
                "已向桌面分身发送继续指令" if cmd == "resume" else "已向桌面分身发送暂停指令"
            )

    return False, "当前没有运行中的任务"


def stop(task: Any = None, source: str = "ui") -> tuple[bool, str]:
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
            if hasattr(clone_flow, "log_remote_press"):
                try:
                    clone_flow.log_remote_press("stop", source)
                except Exception:
                    pass
            return True, "已向桌面分身发送停止指令"

    return False, "当前没有运行中的任务"


def start_daily_with_options(
    mode: str = "incomplete",
    selected_keys: Iterable[str] | None = None,
    close_game: bool = False,
    continue_on_failure: bool = True,
    in_clone: bool = False,
) -> tuple[bool, str]:
    """按 RunConfirm 浮窗选项启动一键日常（兼容本机与桌面分身）。

    - ``mode``: ``"all"`` 全部重跑 / ``"incomplete"`` 仅跑今日未完成；
    - ``selected_keys``: 本次临时勾选运行的任务键集合（None 保留现有勾选）；
    - ``close_game`` / ``continue_on_failure``: 运行收尾行为，记录在任务对象上；
    - ``in_clone``: 为 True 时投递到桌面分身执行。
    """
    daily = data.daily_task()
    if daily is None:
        return False, "未连接到 ok-script 任务引擎"

    run_mode = "all" if str(mode or "").strip().lower() == "all" else "incomplete"

    toggles: dict[str, bool] | None = None
    if selected_keys is not None:
        selected = {str(key) for key in selected_keys if str(key)}
        cfg = getattr(daily, "config", None)
        if isinstance(cfg, dict):
            toggles = {
                str(key): (str(key) in selected)
                for key, value in cfg.items()
                if isinstance(value, bool)
            }
        if not toggles:
            toggles = {key: True for key in selected}
        else:
            for key in selected:
                toggles.setdefault(key, True)

    # 记录本次临时的收尾选项（任务实现若支持可直接读取）。
    for attr, value in (
        ("close_game", bool(close_game)),
        ("close_game_after_run", bool(close_game)),
        ("continue_on_failure", bool(continue_on_failure)),
    ):
        try:
            setattr(daily, attr, value)
        except Exception:
            pass

    if in_clone:
        from yes_nk.gui.shell import clone_flow

        return clone_flow.open_clone_for_task(data.DAILY_TASK_NAME, run_mode=run_mode)

    return start(daily, run_mode=run_mode, toggles=toggles)


def start_daily(
    mode: str = "incomplete",
    selected_keys: Iterable[str] | None = None,
    close_game: bool = False,
    continue_on_failure: bool = True,
    in_clone: bool = False,
) -> tuple[bool, str]:
    """``start_daily_with_options`` 的简短兼容别名。"""
    return start_daily_with_options(
        mode,
        selected_keys=selected_keys,
        close_game=close_game,
        continue_on_failure=continue_on_failure,
        in_clone=in_clone,
    )
