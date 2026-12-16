"""YES-NK 任务基类，完整对齐 YES-BD2 (ok-script) 的混合识别与闭环状态机工作方式。

识别与执行核心原则（复刻 YES-BD2 实战经验）：
1. 局部 ROI 模板匹配（ok-script COCO 特征 `find_one`）+ 局部 ROI OCR 文字识别（`box_of_screen` + `ocr`）；
2. 关键动作闭环确认（`press_and_confirm` / `press_next` / `enter_page`）：按了必须看到目标画面或进度，
   仅对无害导航动作在原画面未变时安全补按/ESC/固定位兜底，付费/抽卡/战斗按钮严格 `harmless=False` 绝不重复按；
3. 全程帧级看门狗（`FrozenWatch` / `ProgressWait` / `wait_battle_result`）：黑屏与加载提示给予 45 秒宽限，
   真卡死 10 秒触发 `FrozenScreen` 并按步骤归位大厅。
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import math
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Callable, Iterable, Optional, Sequence

import numpy as np

from yes_nk.config import PROJECT_ROOT
from yes_nk.scene.NikkeScene import (
    INTERRUPT_KEYWORDS,
    NikkeROI,
    NikkeScene,
    NormalizedBox,
    SCREEN_REGISTRY,
)
from yes_nk.tasks import (
    failure_reason,
    hang_watch,
    problem_report,
    recovery,
    run_history,
    setup_check,
    task_notifications,
)
from yes_nk.tasks.takeover import PlayerSteppedIn
from yes_nk.utils import (
    click_jitter,
    frame_recorder,
    game_size,
    image_io,
    keep_awake,
    mouse_guard,
    near_miss,
    ocr_reread,
    ocr_size,
    test_run,
    wait_limits,
    wait_tally,
)
from yes_nk.utils.click_guard import ClickLoopError, ClickLoopGuard
from yes_nk.utils.ocr_scale import (
    BAND_HEIGHT_STEP,
    compute_ocr_upscale,
    map_crop_box_to_frame,
    quantize_band_height,
)
from yes_nk.utils.frozen_screen import (
    LOADING_RING_ROI,
    FrozenScreen,
    FrozenWatch,
    ItemClock,
    loading_percent,
    loading_words,
    ring_percent,
)
from yes_nk.utils.press_confirm import CONFIRM_TIMEOUT_SECONDS, POLL_SECONDS, RETRY_AFTER_SECONDS
from yes_nk.utils.press_confirm import PressOutcome
from yes_nk.utils.press_confirm import press_and_confirm as _press_and_confirm
from yes_nk.utils.press_next import Next, NextOutcome
from yes_nk.utils.press_next import press_next as _press_next
from yes_nk.utils.screen_unchanged import screen_changed, small_screen
from yes_nk.utils.stop_exc import reraise_if_stopping
from yes_nk.utils.wait_limits import (
    LOADING_MAX_SECONDS,
    STUCK_SECONDS,
    ProgressWait,
    is_loading_dark,
    is_loading_splash,
    read_loading_sign,
    scene,
)
from yes_nk.utils.window_1080p import evaluate_client_geometry

_logger = logging.getLogger(__name__)
_INFO_FALLBACK_LOCK = threading.RLock()
MOUSE_LOOK_SECONDS = 0.1
MOUSE_HELD_STILL_IGNORE_SECONDS = 20.0
MOUSE_WAIT_NOTICE_SECONDS = 60.0
MOUSE_WAIT_SCHEDULED_MAX_SECONDS = 300.0


_POPUP_OCR_ROI: NormalizedBox = (0.10, 0.02, 0.98, 0.98)


@functools.lru_cache(maxsize=4)
def _coco_feature_names(path: Path, _mtime_ns: int) -> frozenset[str]:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return frozenset(category["name"] for category in data["categories"])

try:
    from ok import BaseTask as _OkBaseTask
    from ok import TriggerTask as _OkTriggerTask
    from ok.task.exceptions import FinishedException, TaskDisabledException

    _HAS_OK_TASK = True
except Exception:  # pragma: no cover - 非 Windows 或无 ok-script 环境下启用可测试基类
    _HAS_OK_TASK = False

    class FinishedException(Exception):  # type: ignore[no-redef]
        pass

    class TaskDisabledException(Exception):  # type: ignore[no-redef]
        pass

    class _OkBaseTask:  # type: ignore[no-redef]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            executor = args[0] if len(args) >= 1 else kwargs.get("executor")
            app = args[1] if len(args) >= 2 else kwargs.get("app")
            self.executor: Any = executor
            self.app: Any = app
            self.name: str = self.__class__.__name__
            self.description: str = ""
            self.default_config: dict[str, Any] = {}
            self.config: dict[str, Any] = {}
            self.config_description: dict[str, Any] = {}
            self.config_type: dict[str, Any] = {}
            self.info: dict[str, Any] = {}
            self.scene: Any = None
            self._enabled: bool = True
            self.paused: bool = False
            self.running: bool = False

        @property
        def enabled(self) -> bool:
            return bool(getattr(self, "_enabled", True))

        def enable(self) -> None:
            self._enabled = True

        def disable(self) -> None:
            self._enabled = False

        def info_set(self, key: Any, value: Any) -> None:
            self.info[str(key)] = value

        def info_clear(self) -> None:
            self.info.clear()

        def info_incr(self, key: Any, inc: int = 1) -> int:
            cur = self.info.get(str(key), 0)
            val = (cur if isinstance(cur, (int, float)) else 0) + inc
            self.info[str(key)] = val
            return int(val)

        def info_add(self, key: Any, count: int = 1) -> int:
            return self.info_incr(key, count)

        def info_add_to_list(self, key: Any, item: Any) -> list[Any]:
            lst = self.info.setdefault(str(key), [])
            if isinstance(lst, list):
                lst.append(item)
            return lst

        def log_info(self, message: str, notify: bool = False) -> None:
            _ = (message, notify)

        def log_warning(self, message: str, notify: bool = False) -> None:
            _ = (message, notify)

        def log_debug(self, message: str) -> None:
            _ = message

        def log_error(self, message: str, exception: Any = None, notify: bool = False) -> None:
            _ = (message, exception, notify)

        def sleep(self, seconds: float) -> None:
            _ = seconds

        def next_frame(self) -> Any:
            return getattr(self, "frame", None)

        def box_of_screen(self, x1: float, y1: float, x2: float, y2: float, name: str = "") -> Any:
            return (x1, y1, x2, y2, name)

        def ocr(self, *args: Any, **kwargs: Any) -> list[Any]:
            _ = (args, kwargs)
            return []

        def find_one(self, feature_name: str, *args: Any, **kwargs: Any) -> Any:
            _ = (feature_name, args, kwargs)
            return None

        def click(self, *args: Any, **kwargs: Any) -> None:
            _ = (args, kwargs)

        def click_box(self, box: Any, *args: Any, **kwargs: Any) -> None:
            _ = (box, args, kwargs)

        def click_relative(self, x: float, y: float, *args: Any, **kwargs: Any) -> None:
            _ = (x, y, args, kwargs)

        def send_key(self, key: str, *args: Any, **kwargs: Any) -> None:
            _ = (key, args, kwargs)

    class _OkTriggerTask(_OkBaseTask):  # type: ignore[no-redef]
        pass


class _StandaloneMethodStub:
    width = 1920
    height = 1080


class _StandaloneInteractionStub:
    def on_run(self) -> None:
        return None

    def send_key(self, *args: Any, **kwargs: Any) -> None:
        _ = (args, kwargs)
        return None


class _StandaloneDeviceManagerStub:
    supported_ratio = None


class _StandaloneExecutorStub:
    """无引擎直连单测时供 ok.BaseTask.__init__ 读取的最小占位执行器。"""

    scene = None
    feature_set = None
    frame = None
    device_manager = _StandaloneDeviceManagerStub()
    paused = False
    method = _StandaloneMethodStub()
    interaction = _StandaloneInteractionStub()

    def __init__(self) -> None:
        self.config: dict[str, Any] = {}

    def enqueue_onetime_task(self, _task: Any) -> None:
        return None

    def remove_onetime_task(self, _task: Any) -> None:
        return None

    def _wake_executor(self) -> None:
        return None

    def reset_scene(self) -> None:
        return None

    def nullable_frame(self) -> None:
        return None


_SAFE_CENTER_DIALOG_FORBIDDEN = (
    "珠宝",
    "钻石",
    "￥",
    "¥",
    "消耗",
    "购买",
    "付费",
    "招募",
    "刷新",
    "放弃",
    "解散",
    "删除",
    "退出游戏",
    "结束游戏",
    "确定要结束",
)


class _SimpleBox:
    """无 ok-script 依赖下的轻量边界框占位对象（兼容 click_box 接口）。"""

    def __init__(self, x: int, y: int, width: int, height: int, confidence: float = 1.0, name: str = "") -> None:
        self.x = int(x)
        self.y = int(y)
        self.width = max(1, int(width))
        self.height = max(1, int(height))
        self.confidence = float(confidence)
        self.name = name

    def relative_with_variance(self, relative_x: float = 0.5, relative_y: float = 0.5) -> tuple[int, int]:
        return (
            int(round(self.x + self.width * relative_x)),
            int(round(self.y + self.height * relative_y)),
        )


def _make_box(x: int, y: int, width: int, height: int, confidence: float, name: str) -> Any:
    try:
        from ok.feature.Box import Box

        return Box(x, y, width, height, confidence=confidence, name=name)
    except Exception:
        return _SimpleBox(x, y, width, height, confidence=confidence, name=name)


_probe_dir_override: Path | None = None


def set_probe_output_dir(path: str | Path | None) -> None:
    """设置探针截图与文本输出目录（传入 None 恢复默认，主要用于单元测试隔离）。"""
    global _probe_dir_override
    _probe_dir_override = Path(path) if path is not None else None


def probe_output_dir() -> Path:
    """返回探针调试产物目录（unittest 下自动隔离到临时目录）。"""
    if _probe_dir_override is not None:
        return _probe_dir_override
    if test_run.active():
        return test_run.scratch() / "screenshots" / "probes"
    return PROJECT_ROOT / "screenshots" / "probes"


def _unwrap_func(fn: Any) -> Any:
    """沿着 functools.__wrapped__ 解包到原始底层方法（兼容录制装饰器）。"""
    current = fn
    for _ in range(8):
        nxt = getattr(current, "__wrapped__", None)
        if nxt is None or nxt is current:
            break
        current = nxt
    return current


def task_info_snapshot(task: Any) -> dict[str, Any]:
    """线程安全地读取任意任务的 info 快照（兼容 object.__new__ 构造的测试桩）。"""
    snapshot = getattr(task, "info_snapshot", None)
    if callable(snapshot):
        try:
            data = snapshot()
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    with _INFO_FALLBACK_LOCK:
        info = getattr(task, "info", None)
        return dict(info) if isinstance(info, dict) else {}


class BaseNikkeTask(_OkBaseTask):
    """所有《胜利女神：新的希望》一次性日常任务的公共闭环父类。"""

    # 子类可根据幂等安全性覆盖：仅幂等无消费任务可设为 True 启用回大厅后整段重试
    frozen_retry: bool = False
    failure_retry: bool | None = None
    recover_home_on_failure: bool = False
    start_from_home: bool = False
    _manages_problem_scope: bool = False
    done_keys: dict[str, str] = {}

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        if cls.__dict__.get("_manages_problem_scope"):
            return
        raw_run = cls.__dict__.get("run")
        if raw_run is None or getattr(raw_run, "_yes_nk_problem_wrapped", False):
            return

        @functools.wraps(raw_run)
        def run_with_problem_report(self: Any, *args: Any, **kwargs: Any) -> Any:
            constructed = "_frozen_watch" in getattr(self, "__dict__", {})
            is_trigger = problem_report.is_trigger(self)
            keep = constructed and not is_trigger
            is_child = getattr(self, "_parent_task", None) is not None
            standalone = keep and not is_child
            wanted_recover = bool(getattr(type(self), "recover_home_on_failure", False))
            is_real_ok = constructed and self._is_real_ok_executor()
            top = standalone

            begun = time.time()
            status_before = task_info_snapshot(self).get("状态") if keep else None
            if keep:
                self._why = ""
                self._done_already_note = ""
            if top:
                self.player_stepped_in = False

            with (
                problem_report.run_scope(self, keep=keep) as scope,
                keep_awake.released_after(top),
                contextlib.ExitStack() as runtime_stack,
            ):
                if standalone:
                    stop_notice = setup_check.accounts_stop(self)
                    if stop_notice:
                        self._why = stop_notice
                        scope.ended = problem_report.SETUP
                        scope.result = False
                        return False

                if constructed and is_real_ok and not is_child:
                    runtime_stack.enter_context(game_size.fixed_for_run(self))

                created_watch = False
                created_clock = False
                if standalone:
                    if getattr(self, "_frozen_watch", None) is None:
                        self._frozen_watch = FrozenWatch()
                        created_watch = True
                    limit = float(getattr(self, "_item_limit_seconds", 0) or 0)
                    if limit > 0 and getattr(self, "_item_clock", None) is None:
                        self._item_clock = ItemClock(limit, getattr(self, "name", ""))
                        created_clock = True
                    hang_watch.start(self)
                    wait_tally.begin()

                try:
                    result = self._execute_guarded_run(
                        raw_run,
                        args,
                        kwargs,
                        standalone=standalone,
                    )
                except TaskDisabledException:
                    if keep:
                        problem_report.note_problem(self, "stop")
                    raise
                except FinishedException:
                    raise
                except FrozenScreen as exc:
                    if not standalone:
                        raise
                    why = str(exc).strip() or getattr(self, "_why", "") or "画面长时间无响应"
                    self._why = why
                    problem_report.note_stuck(self, getattr(self, "_last_step_label", "") or why)
                    reason = failure_reason.ensure(self, begun, status_before)
                    problem_report.note_problem(self, "fail", reason or why)
                    if wanted_recover and constructed:
                        try:
                            recovery.recover_to_home(self)
                        except (TaskDisabledException, FinishedException):
                            raise
                        except Exception as rec_exc:
                            _logger.warning("%s：卡死后回大厅失败：%r", getattr(self, "name", ""), rec_exc)
                    scope.result = False
                    return False
                except Exception as exc:
                    if keep:
                        problem_report.note_problem(self, "error", str(exc))
                    if wanted_recover and constructed and standalone:
                        try:
                            recovery.recover_to_home(self)
                        except (TaskDisabledException, FinishedException):
                            raise
                        except Exception as rec_exc:
                            _logger.warning("%s：异常后回大厅失败：%r", getattr(self, "name", ""), rec_exc)
                    raise
                finally:
                    if standalone:
                        if created_watch:
                            self._frozen_watch = None
                        if created_clock:
                            self._item_clock = None
                        hang_watch.stop(self)
                        tally = wait_tally.end()
                        try:
                            _logger.debug(
                                "%s：%s",
                                getattr(self, "name", ""),
                                wait_tally.summary(tally),
                            )
                        except Exception:
                            pass

                if result is False and standalone:
                    reason = failure_reason.ensure(self, begun, status_before)
                    problem_report.note_problem(
                        self,
                        "fail",
                        reason or getattr(self, "_why", "") or "未完成",
                    )
                    if wanted_recover and constructed:
                        try:
                            recovery.recover_to_home(self)
                        except (TaskDisabledException, FinishedException):
                            raise
                        except Exception as rec_exc:
                            _logger.warning("%s：失败后回大厅失败：%r", getattr(self, "name", ""), rec_exc)

                scope.result = result
                return result

        run_with_problem_report._yes_nk_problem_wrapped = True  # type: ignore[attr-defined]
        setattr(cls, "run", run_with_problem_report)

    def _execute_guarded_run(
        self,
        raw_run: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        *,
        standalone: bool,
    ) -> Any:
        """执行底层 run，并在独立模式下优雅处理 PlayerSteppedIn。"""
        max_step_in_retries = 1 if standalone else 0
        for attempt in range(max_step_in_retries + 1):
            try:
                return raw_run(self, *args, **kwargs)
            except PlayerSteppedIn:
                if not standalone or attempt >= max_step_in_retries:
                    if not standalone:
                        raise
                    self._why = "暂停时玩家操作了游戏，本次任务已停止"
                    self.info_set("状态", f"{getattr(self, 'name', '')}：{self._why}。")
                    self._log_warn(self._why)
                    return False
                home_task = bool(
                    getattr(type(self), "start_from_home", False)
                    or getattr(type(self), "recover_home_on_failure", False)
                )
                if not home_task or not recovery.recover_to_home(self):
                    self._why = "暂停时玩家操作了游戏，未能回到大厅，本次任务已停止"
                    self.info_set("状态", f"{getattr(self, 'name', '')}：{self._why}。")
                    self._log_warn(self._why)
                    return False
                self.log_info(f"{getattr(self, 'name', '')}：暂停时玩家操作了游戏，已回大厅重新开始。")
        return False

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        _used_stub = False
        if _HAS_OK_TASK and not args and "executor" not in kwargs and "app" not in kwargs:
            args = (_StandaloneExecutorStub(), None)
            _used_stub = True
        super().__init__(*args, **kwargs)
        frame_recorder.install()
        if getattr(self, "config", None) is None:
            self.config = {}
        if _used_stub:
            if hasattr(self, "enable"):
                self.enable()
            else:
                self._enabled = True
        if getattr(self, "config", None) is None:
            self.config = {}
        self.nikke_scene: NikkeScene = NikkeScene()
        self.default_config.update(
            {
                "OCR 匹配阈值": 0.78,
                "模板匹配阈值": 0.82,
                "动作后基础等待(秒)": 0.8,
                "返回大厅最大重试次数": 8,
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

        self._info_lock: threading.RLock = threading.RLock()
        self._frozen_watch: FrozenWatch | None = None
        self._item_clock: ItemClock | None = None
        self._parent_task: Any = None
        self._done_already_note: str = ""
        self.player_stepped_in: bool = False
        self._last_watched_frame_id: int | None = None
        self._ocr_reread_suppressed: bool = False
        self._click_jitter_memory: click_jitter.PressMemory | None = None
        self._scene_at_press: Any = None
        self._step_label_value: str = ""
        self._why: str = ""
        self._simulated_clock_offset: float = 0.0
        self._frame_cache_id: int | None = None
        self._frame_ocr_cache: dict[Any, list[Any]] = {}
        self._frame_feature_cache: dict[Any, Any] = {}
        self._popup_ocr_snapshot: tuple[int, float, list[Any] | None] | None = None
        self._frame_cache_enabled: bool | None = None
        is_real_ok = self._is_real_ok_executor()
        self._click_guard: ClickLoopGuard = ClickLoopGuard(enabled=True)
        self._click_guard_enabled: bool = is_real_ok
        self._period_done_enabled: bool = is_real_ok

    def _task_info_lock(self) -> threading.RLock:
        lock = self.__dict__.get("_info_lock")
        return _INFO_FALLBACK_LOCK if lock is None else lock

    def done_already(self, note: str) -> None:
        """标记当前任务在画面上确认今日已完成/活动未开放，由 DailyTask 记为 SKIP。"""
        self._done_already_note = str(note or "")

    @property
    def done_already_note(self) -> str:
        return str(getattr(self, "_done_already_note", "") or "")

    @done_already_note.setter
    def done_already_note(self, value: str) -> None:
        self._done_already_note = str(value or "")

    def log_completion(self, message: str) -> None:
        """发布完成日志与通知；作为 DailyTask 子任务执行时自动抑制单任务弹窗。"""
        task_notifications.log_task_completion(self, message)

    def note_progress(self) -> None:
        """语义别名：通知看门狗与点击哨兵当前步骤已推进。"""
        self.notify_progress()

    @property
    def _last_step_label(self) -> str:
        return self._step_label_value

    @_last_step_label.setter
    def _last_step_label(self, value: str) -> None:
        text = str(value or "")
        self._step_label_value = text
        if text.strip():
            problem_report.note_stage(self, text)

    def info_set(self, key: Any, value: Any) -> Any:  # type: ignore[override]
        """线程安全地写入任务实时状态字段并同步至 problem_report。"""
        with self._task_info_lock():
            base_fn = getattr(super(), "info_set", None)
            res = None
            if callable(base_fn):
                res = base_fn(key, value)
            else:
                info = getattr(self, "info", None)
                if not isinstance(info, dict):
                    self.info = {}
                self.info[str(key)] = value
        problem_report.note_read(self, key, value)
        if str(key) == "当前阶段":
            problem_report.note_stage(self, value)
        return res

    def info_clear(self) -> None:  # type: ignore[override]
        with self._task_info_lock():
            base_fn = getattr(super(), "info_clear", None)
            if callable(base_fn):
                base_fn()
            else:
                info = getattr(self, "info", None)
                if isinstance(info, dict):
                    info.clear()

    def info_incr(self, key: Any, inc: int = 1) -> Any:  # type: ignore[override]
        with self._task_info_lock():
            base_fn = getattr(super(), "info_incr", None)
            if callable(base_fn):
                return base_fn(key, inc)
            info = getattr(self, "info", None)
            if not isinstance(info, dict):
                self.info = {}
            cur = self.info.get(str(key), 0)
            val = (cur if isinstance(cur, (int, float)) else 0) + inc
            self.info[str(key)] = val
            return val

    def info_add(self, key: Any, count: int = 1) -> Any:  # type: ignore[override]
        with self._task_info_lock():
            base_fn = getattr(super(), "info_add", None)
            if callable(base_fn):
                return base_fn(key, count)
            return self.info_incr(key, count)

    def info_add_to_list(self, key: Any, item: Any) -> Any:  # type: ignore[override]
        with self._task_info_lock():
            base_fn = getattr(super(), "info_add_to_list", None)
            if callable(base_fn):
                return base_fn(key, item)
            info = getattr(self, "info", None)
            if not isinstance(info, dict):
                self.info = {}
            lst = self.info.setdefault(str(key), [])
            if isinstance(lst, list):
                lst.append(item)
            return lst

    def info_snapshot(self) -> dict[str, Any]:
        """线程安全地获取当前任务 info 浅拷贝，避免并发迭代异常。"""
        with self._task_info_lock():
            info = getattr(self, "info", None)
            return dict(info) if isinstance(info, dict) else {}

    @property
    def capture_method_name(self) -> str:
        method = getattr(getattr(getattr(self, "executor", None), "device_manager", None), "capture_method", None)
        if method is None:
            return "<none>"
        get_name = getattr(method, "get_name", None)
        return str(get_name()) if callable(get_name) else str(method)

    def _now(self) -> float:
        return time.monotonic() + self._simulated_clock_offset

    def _check_parent_stopped(self) -> None:
        parent = getattr(self, "_parent_task", None)
        if parent is not None and getattr(parent, "enabled", True) is False:
            if hasattr(self, "_enabled"):
                self._enabled = False
            raise TaskDisabledException("父任务已停止")

    def sleep(self, timeout: float) -> Any:  # type: ignore[override]
        """等待指定秒数：统计固定等待、检查父任务停止信号与玩家暂停接管状态。"""
        self._check_parent_stopped()
        try:
            caller_frame = sys._getframe(1)
        except Exception:
            caller_frame = None
        wait_tally.note(timeout, caller_frame)
        super().sleep(timeout)
        self._check_parent_stopped()
        runner = getattr(getattr(self, "executor", None), "current_task", None)
        if runner is None:
            runner = self
        if getattr(runner, "player_stepped_in", False) is True and not getattr(runner, "paused", False):
            runner.player_stepped_in = False
            raise PlayerSteppedIn()
        return True

    def _timed_sleep(self, seconds: float) -> None:
        self._check_parent_stopped()
        secs = max(0.0, float(seconds))
        t0 = time.monotonic()
        self.sleep(secs)
        elapsed = time.monotonic() - t0
        if secs > 0 and elapsed < secs * 0.5:
            self._simulated_clock_offset += max(0.0, secs - elapsed)
        self._check_parent_stopped()

    def _wait_step(self, multiplier: float = 1.0) -> None:
        base = float(self.config.get("动作后基础等待(秒)", 0.8))
        self._timed_sleep(max(0.1, base * multiplier))

    def _log_warn(self, message: str) -> None:
        warn_fn = getattr(self, "log_warning", None)
        if callable(warn_fn):
            warn_fn(message)
        else:
            self.log_info(message)

    def _feed_frozen_watch(self, frame: Any, now: float | None = None) -> None:
        """将当前帧送入 FrozenWatch 与 ItemClock（识别加载画面时自动延后宽限）。"""
        watch = getattr(self, "_frozen_watch", None)
        if watch is not None and frame is not None:
            ts = self._now() if now is None else now
            try:
                watch.look(frame, now=ts)
            except FrozenScreen as exc:
                if is_loading_splash(frame):
                    watch.hold_for_loading("过场加载")
                else:
                    sign = read_loading_sign(frame) or self.detect_loading_sign(frame)
                    if sign:
                        watch.hold_for_loading(sign)
                    else:
                        detail = str(exc).strip()
                        step = self._last_step_label.strip()
                        if step and detail:
                            msg = f"{step}：{detail}"
                        elif detail:
                            msg = detail
                        elif step:
                            msg = f"{step}：画面长时间无响应"
                        else:
                            msg = "画面长时间无响应"
                        self._why = msg
                        problem_report.note_stuck(self, step or detail)
                        raise FrozenScreen(msg) from exc
        item_clock = getattr(self, "_item_clock", None)
        if item_clock is not None:
            item_clock.look()

    def capture_frame(self) -> Any:
        """安全获取当前帧画面并同步驱动看门狗、等待加载检测、弹窗清理与问题取证帧环。"""
        frame = None
        next_frame_fn = getattr(self, "next_frame", None)
        if callable(next_frame_fn):
            try:
                frame = next_frame_fn()
            except (TaskDisabledException, FinishedException, FrozenScreen):
                raise
            except Exception:
                reraise_if_stopping()
                frame = None
        else:
            frame = getattr(self, "frame", None)
        if frame is not None:
            problem_report.note_frame(frame)
            if self._use_frame_cache() and id(frame) != getattr(self, "_frame_cache_id", None):
                self._invalidate_frame_cache(frame)
            if callable(getattr(self, "detect_loading_sign", None)):
                wait_limits.set_loading_reader(self.detect_loading_sign)
            if callable(getattr(self, "handle_common_popups", None)):
                wait_limits.set_popup_closer(lambda: self.handle_common_popups(close_any_x=False))
            watch = getattr(self, "_frozen_watch", None)
            if watch is not None or getattr(self, "_item_clock", None) is not None:
                self._feed_frozen_watch(frame)
                if watch is not None and not getattr(watch, "paused", 0):
                    self._last_watched_frame_id = id(frame)
        return frame

    def capture_frame_or_raise(self, screenshot_name: str | None = None) -> Any:
        """获取实时游戏画面并可选保存探针 PNG；取不到帧时抛 RuntimeError。"""
        frame = self.capture_frame()
        if frame is None:
            raise RuntimeError("未能从《胜利女神：新的希望》截取画面。")
        shape = getattr(frame, "shape", ())
        if len(shape) >= 2:
            self.info_set("截图方式", self.capture_method_name)
            self.info_set("游戏分辨率", f"{int(shape[1])}x{int(shape[0])}")
        if screenshot_name:
            self.save_probe_frame(screenshot_name, frame)
        return frame

    def diagnostic_frame(self) -> Any:
        """暂停卡死看门狗抓一帧现场图（避免触发异常后瞬间丢失定格画面）。"""
        watch = getattr(self, "_frozen_watch", None)
        if watch is None:
            return self.capture_frame()
        watch.paused += 1
        try:
            return self.capture_frame()
        finally:
            watch.paused -= 1

    def save_probe_frame(self, name: str, frame: Any) -> Path:
        """保存探针调试 PNG 到 screenshots/probes/<name>.png（支持中文路径）。"""
        out_dir = probe_output_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"{name}.png"
        if not image_io.write(out_path, frame):
            raise ValueError(f"保存探针截图失败：{out_path}")
        self.info_set("截图文件", str(out_path))
        return out_path

    def ocr_frame(
        self,
        frame: Any = None,
        threshold: float = 0.2,
        screenshot: bool = False,
    ) -> list[Any]:
        """对整帧执行 OCR 并把文本数量/摘要写入任务 info。"""
        target = frame if frame is not None else self.capture_frame_or_raise()
        boxes = self.ocr(frame=target, threshold=threshold, log=True, screenshot=screenshot) or []
        texts = [str(getattr(box, "name", "") or "") for box in boxes if getattr(box, "name", "")]
        self.info_set("OCR 文本数量", len(texts))
        self.info_set("OCR 文本", ", ".join(texts[:30]))
        return list(boxes)

    def write_probe_text(
        self,
        name: str,
        lines: Iterable[str],
        info_label: str = "探针文本文件",
    ) -> Path:
        """导出 UTF-8 探针/输入测试报告到 screenshots/probes/。"""
        out_dir = probe_output_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / name
        out_path.write_text("\n".join(lines), encoding="utf-8")
        self.info_set(info_label, str(out_path))
        return out_path

    def notify_pressed(self, point: tuple | None = None, frame: Any = None) -> None:
        """记录按键时刻画面快照并同步通知 FrozenWatch。"""
        if frame is None:
            frame = self.capture_frame()
        self._scene_at_press = scene(frame)
        if self._frozen_watch is not None:
            self._frozen_watch.pressed(point)

    def notify_progress(self) -> None:
        """通知 FrozenWatch 当前流程已取得有效推进。"""
        guard = getattr(self, "_click_guard", None)
        if guard is not None:
            guard.reset()
        if self._frozen_watch is not None:
            self._frozen_watch.progress()

    def detect_loading_sign(self, frame: Any = None) -> str:
        """检测加载圆环百分比或加载字样。无实帧时不触发 OCR，直接返回空串。"""
        if frame is None:
            return ""
        try:
            ring_boxes = self.ocr(box=self.roi(LOADING_RING_ROI, name="loading_ring")) or []
            pct = ring_percent(ring_boxes)
            if pct:
                return pct
        except (TaskDisabledException, FinishedException, FrozenScreen):
            raise
        except Exception:
            pass

        try:
            height, width = frame.shape[:2]
            text_boxes = self.ocr(box=self.roi((0.15, 0.70, 0.85, 0.98), name="loading_words")) or []
            pct2 = loading_percent(text_boxes, width, height)
            if pct2:
                return pct2
            joined = " ".join(str(getattr(item, "name", "") or "") for item in text_boxes)
            return loading_words(joined)
        except (TaskDisabledException, FinishedException, FrozenScreen):
            raise
        except Exception:
            return ""

    def is_loading_screen(self, frame: Any = None) -> bool:
        """判断当前是否处于过场加载状态（无帧直接返回 False）。"""
        if frame is None:
            frame = self.capture_frame()
        if frame is None:
            return False
        if is_loading_dark(frame) or is_loading_splash(frame):
            return True
        return bool(self.detect_loading_sign(frame))

    def watch_frame(self, frame: Any = None, now: float | None = None) -> Any:
        """喂帧给看门狗并在真卡死时附带可读步骤名抛出 FrozenScreen（与 capture_frame 协同避免重复采样）。"""
        if frame is None:
            frame = self.capture_frame()
        if frame is None:
            return frame
        if now is None and id(frame) == getattr(self, "_last_watched_frame_id", None):
            self._last_watched_frame_id = None
            return frame
        self._last_watched_frame_id = None
        self._feed_frozen_watch(frame, now=now)
        return frame

    def roi(self, box: NormalizedBox, name: str = "") -> Any:
        x1, y1, x2, y2 = box
        return self.box_of_screen(x1, y1, x2, y2, name=name)

    def _is_real_ok_executor(self) -> bool:
        executor = getattr(self, "executor", None)
        if executor is None:
            return False
        mod = str(getattr(type(executor), "__module__", "") or "")
        return mod.startswith("ok.") and callable(getattr(executor, "ocr_lib", None))

    def _use_frame_cache(self) -> bool:
        explicit = getattr(self, "_frame_cache_enabled", None)
        if explicit is not None:
            return bool(explicit)
        return self._is_real_ok_executor()

    def _invalidate_frame_cache(self, frame: Any = None) -> None:
        ocr_cache = getattr(self, "_frame_ocr_cache", None)
        if isinstance(ocr_cache, dict):
            ocr_cache.clear()
        feat_cache = getattr(self, "_frame_feature_cache", None)
        if isinstance(feat_cache, dict):
            feat_cache.clear()
        self._popup_ocr_snapshot = None
        self._frame_cache_id = id(frame) if frame is not None else None

    def _sync_frame_cache_for_frame(self, frame: Any) -> int | None:
        if frame is None:
            self._invalidate_frame_cache(None)
            return None
        fid = id(frame)
        if getattr(self, "_frame_cache_id", None) != fid:
            self._invalidate_frame_cache(frame)
        return fid

    def _record_click_guard(self, label: str) -> None:
        if not getattr(self, "_click_guard_enabled", False):
            return
        guard = getattr(self, "_click_guard", None)
        if guard is None:
            return
        guard.enabled = True
        try:
            guard.record(label)
        except ClickLoopError as exc:
            self._why = str(exc)
            problem_report.note_stuck(self, str(exc))
            raise

    @staticmethod
    def _filter_ocr_hits(
        hits: Sequence[Any],
        match: Optional[str | re.Pattern[str] | Sequence[Any]],
    ) -> list[Any]:
        if match is None:
            return list(hits)
        patterns = [match] if isinstance(match, (str, re.Pattern)) else list(match)
        out: list[Any] = []
        for item in hits:
            text = str(getattr(item, "name", item) or "")
            matched = False
            for pat in patterns:
                if isinstance(pat, re.Pattern):
                    if pat.search(text):
                        matched = True
                        break
                elif str(pat) in text:
                    matched = True
                    break
            if matched:
                out.append(item)
        return out

    @staticmethod
    def _ocr_hits_in_box(hits: Sequence[Any], box: Any) -> list[Any]:
        # ok 已将 OCR 框从裁剪坐标映射回全屏像素坐标。
        x, y, w, h = box.x, box.y, box.width, box.height
        return [
            hit for hit in hits
            if x <= hit.x + hit.width / 2 < x + w and y <= hit.y + hit.height / 2 < y + h
        ]

    def ocr_in_roi(
        self,
        box: NormalizedBox,
        match: Optional[str | re.Pattern[str] | Sequence[str]] = None,
        name: str = "",
    ) -> list[Any]:
        """在 16:9 归一化 ROI 内执行 OCR，缩小扫描范围提升帧率与准确率（真实帧启用同帧区域缓存）。"""
        threshold = float(self.config.get("OCR 匹配阈值", 0.78))
        target_box = self.roi(box, name=name)
        use_cache = self._use_frame_cache()
        frame = self._peek_latest_frame() if use_cache else None
        if frame is not None:
            frame_id = self._sync_frame_cache_for_frame(frame)
            snapshot = self._popup_ocr_snapshot
            if (
                snapshot is not None and snapshot[:2] == (frame_id, threshold)
                and hasattr(target_box, "x")
                and box[0] >= _POPUP_OCR_ROI[0] - 1e-4
                and box[1] >= _POPUP_OCR_ROI[1] - 1e-4
                and box[2] <= _POPUP_OCR_ROI[2] + 1e-4
                and box[3] <= _POPUP_OCR_ROI[3] + 1e-4
            ):
                raw_hits = snapshot[2]
                if raw_hits is None:
                    union_box = self.roi(_POPUP_OCR_ROI, name="common_popup_snapshot")
                    raw_hits = self.ocr(box=union_box, threshold=threshold, frame=frame) or []
                    if self._popup_ocr_snapshot is snapshot:
                        self._popup_ocr_snapshot = (snapshot[0], threshold, raw_hits)
                return self._filter_ocr_hits(self._ocr_hits_in_box(raw_hits, target_box), match)
            box_key = tuple(round(float(v), 4) for v in box)
            cache_key = ("ocr", box_key, round(threshold, 3))
            ocr_cache = self._frame_ocr_cache
            if cache_key in ocr_cache:
                return self._filter_ocr_hits(ocr_cache[cache_key], match)
            raw_hits = self.ocr(box=target_box, threshold=threshold) or []
            ocr_cache[cache_key] = list(raw_hits)
            return self._filter_ocr_hits(raw_hits, match)

        kwargs: dict[str, Any] = {"box": target_box, "threshold": threshold}
        if match is not None:
            # ok 框架 find_boxes_by_name 对 str 要求全等匹配，仅 re.Pattern 走子串搜索；
            # 在真实 ok 执行器（含 ocr_lib）上把 str 转成 re.Pattern，避免“点击任意处进行下一步”“每周快速战斗”漏匹配。
            executor = getattr(self, "executor", None)
            if callable(getattr(executor, "ocr_lib", None)):
                if isinstance(match, str):
                    kwargs["match"] = re.compile(re.escape(match))
                elif isinstance(match, re.Pattern):
                    kwargs["match"] = match
                else:
                    kwargs["match"] = [
                        re.compile(re.escape(p)) if isinstance(p, str) else p
                        for p in match
                    ]
            else:
                kwargs["match"] = match
        return self.ocr(**kwargs) or []

    def ocr_in_roi_upscaled(
        self,
        box: NormalizedBox,
        match: Optional[str | re.Pattern[str] | Sequence[str]] = None,
        name: str = "",
        scale_factor: float | None = None,
        quantize_height: bool = True,
    ) -> list[Any]:
        """对低于 1440p 或细体小字区域按需预放大并量化裁带高度后再执行 OCR，结果映射回整图坐标。"""
        frame = self._peek_latest_frame()
        shape = getattr(frame, "shape", None)
        has_real_ocr = self._is_real_ok_executor() or bool(
            getattr(self, "_force_upscaled_ocr", False)
        )
        if (
            frame is None
            or shape is None
            or len(shape) < 2
            or int(shape[0]) < 200
            or int(shape[1]) < 300
            or not has_real_ocr
        ):
            return self.ocr_in_roi(box, match=match, name=name)

        try:
            import cv2
            import numpy as np
        except Exception:
            return self.ocr_in_roi(box, match=match, name=name)

        fh, fw = int(shape[0]), int(shape[1])
        px1 = max(0, int(round(float(box[0]) * fw)))
        py1 = max(0, int(round(float(box[1]) * fh)))
        px2 = min(fw, int(round(float(box[2]) * fw)))
        py2 = min(fh, int(round(float(box[3]) * fh)))
        cw, ch = px2 - px1, py2 - py1
        if cw < 4 or ch < 4:
            return []

        crop = frame[py1:py2, px1:px2]
        if getattr(crop, "size", 0) <= 0:
            return []

        if quantize_height:
            target_h = quantize_band_height(ch, BAND_HEIGHT_STEP)
            if target_h > ch:
                pad_shape = (target_h, cw) if crop.ndim == 2 else (target_h, cw, crop.shape[2])
                padded = np.zeros(pad_shape, dtype=crop.dtype)
                padded[:ch, :cw] = crop
                crop = padded

        factor = float(scale_factor) if scale_factor is not None else compute_ocr_upscale(cw, ch, fw, fh)
        if factor > 1.0:
            crop = cv2.resize(crop, None, fx=factor, fy=factor, interpolation=cv2.INTER_CUBIC)
        else:
            factor = 1.0

        threshold = float(self.config.get("OCR 匹配阈值", 0.78))
        prev_suppressed = getattr(self, "_ocr_reread_suppressed", False)
        self._ocr_reread_suppressed = True
        try:
            raw_hits = self.ocr(frame=crop, threshold=threshold) or []
        finally:
            self._ocr_reread_suppressed = prev_suppressed
        mapped = [map_crop_box_to_frame(item, px1, py1, factor) for item in raw_hits]
        return self._filter_ocr_hits(mapped, match)

    def check_ocr_keywords(
        self,
        box: NormalizedBox,
        keywords: Sequence[str],
        *,
        min_match: int | None = None,
        check_name: str = "",
        name: str = "",
    ) -> list[Any]:
        """检查局部 ROI 内 OCR 是否集齐关键词；若差 1~2 个自动记录 near-miss 诊断日志。"""
        word_list = [str(k) for k in keywords if str(k)]
        needed = len(word_list) if min_match is None else max(1, int(min_match))
        hits = self.ocr_in_roi(box, name=name)
        joined = " ".join(str(getattr(item, "name", "") or "") for item in hits)
        matched = sum(1 for word in word_list if word in joined)
        if matched >= needed:
            return [h for h in hits if any(w in str(getattr(h, "name", "") or "") for w in word_list)]
        near_miss.note(
            self._log_warn,
            check_name or name or "OCR关键词",
            word_list,
            joined,
            matched,
            needed,
        )
        return []

    def has_ocr(
        self,
        box: NormalizedBox,
        keywords: str | Sequence[str],
        name: str = "",
    ) -> bool:
        patterns = [keywords] if isinstance(keywords, str) else list(keywords)
        return bool(self.ocr_in_roi(box, match=patterns, name=name))

    @staticmethod
    def _build_rotation_angles(angle_step: int, angle_range: int) -> list[float]:
        """生成与 MaaNikke RotatedOCR 一致的 0°/±step/±2step 交替角度序列。"""
        angles: list[float] = [0.0]
        step = int(angle_step)
        rng = int(angle_range)
        if step <= 0 or rng <= 0:
            return angles
        for idx in range(1, rng // step + 1):
            deg = float(idx * step)
            angles.append(+deg)
            angles.append(-deg)
        if rng % step != 0:
            angles.append(float(rng))
            angles.append(float(-rng))
        return angles

    @staticmethod
    def _rotate_and_enhance_crop(
        crop: Any,
        angle: float,
        scale_factor: int = 2,
        sharpen_strength: float = 1.0,
    ) -> Any:
        """按 MaaNikke RotatedOCR 流程对裁剪 ROI 做旋转 + LANCZOS 上采样 + Unsharp Mask 锐化。"""
        import numpy as np
        from PIL import Image, ImageFilter

        mode = "L" if getattr(crop, "ndim", 3) == 2 else "RGB"
        pil = Image.fromarray(crop, mode=mode)
        if angle != 0.0:
            pil = pil.rotate(angle, expand=True, fillcolor=0 if mode == "L" else (0, 0, 0))
        scale = max(1, int(scale_factor))
        if scale > 1:
            resampling = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
            pil = pil.resize((pil.width * scale, pil.height * scale), resampling)
        if sharpen_strength > 0:
            blurred = pil.filter(ImageFilter.GaussianBlur(radius=2))
            orig_arr = np.array(pil, dtype=np.float32)
            blur_arr = np.array(blurred, dtype=np.float32)
            sharpened = orig_arr + float(sharpen_strength) * (orig_arr - blur_arr)
            arr = np.clip(sharpened, 0, 255).astype(np.uint8)
        else:
            arr = np.array(pil)
        if arr.ndim == 2:
            arr = np.stack([arr] * 3, axis=-1)
        return arr

    @staticmethod
    def _map_rotated_box(
        ocr_box: Any,
        angle: float,
        crop_size: tuple[int, int],
        roi_offset: tuple[int, int],
        scale: int,
    ) -> Any:
        """将旋转增强图上的 OCR 命中框逆映射回原始整帧坐标。"""
        crop_w, crop_h = crop_size
        roi_x, roi_y = roi_offset
        scale_val = max(1, int(scale))
        bx = float(getattr(ocr_box, "x", 0.0))
        by = float(getattr(ocr_box, "y", 0.0))
        bw = float(getattr(ocr_box, "width", crop_w * scale_val))
        bh = float(getattr(ocr_box, "height", crop_h * scale_val))
        conf = float(getattr(ocr_box, "confidence", 1.0))
        hit_name = str(getattr(ocr_box, "name", "") or "")

        rx, ry, rw, rh = bx / scale_val, by / scale_val, bw / scale_val, bh / scale_val
        rcx, rcy = rx + rw / 2.0, ry + rh / 2.0
        if angle == 0.0:
            ox = rcx + roi_x - rw / 2.0
            oy = rcy + roi_y - rh / 2.0
            return _make_box(int(round(ox)), int(round(oy)), max(1, int(round(rw))), max(1, int(round(rh))), conf, hit_name)

        rad_abs = math.radians(abs(angle))
        cos_a = abs(math.cos(rad_abs))
        sin_a = abs(math.sin(rad_abs))
        rotated_w = int(crop_h * sin_a + crop_w * cos_a)
        rotated_h = int(crop_h * cos_a + crop_w * sin_a)
        dx = rcx - rotated_w / 2.0
        dy = rcy - rotated_h / 2.0
        rad = math.radians(angle)
        cx_crop = dx * math.cos(rad) - dy * math.sin(rad) + crop_w / 2.0
        cy_crop = dx * math.sin(rad) + dy * math.cos(rad) + crop_h / 2.0
        ox = cx_crop + roi_x - rw / 2.0
        oy = cy_crop + roi_y - rh / 2.0
        return _make_box(int(round(ox)), int(round(oy)), max(1, int(round(rw))), max(1, int(round(rh))), conf, hit_name)

    def rotated_ocr_in_roi(
        self,
        box: NormalizedBox,
        match: Optional[str | re.Pattern[str] | Sequence[str]] = None,
        name: str = "",
        *,
        frame: Any = None,
        angle_step: int = 3,
        angle_range: int = 45,
        scale_factor: int = 2,
        sharpen_strength: float = 1.0,
        threshold: Optional[float] = None,
    ) -> list[Any]:
        """对齐 MaaNikke RotatedOCR：倾斜计数（如活动 0/5 票数）的旋转 + 上采样 + 锐化 OCR，带纯回退。"""
        if frame is None:
            direct_hits = self.ocr_in_roi(box, match=match, name=name)
            if direct_hits:
                return direct_hits

        src_frame = frame if frame is not None else self._peek_latest_frame()
        shape = getattr(src_frame, "shape", None)
        if src_frame is None or shape is None or len(shape) < 2:
            if frame is not None:
                return self.ocr_in_roi(box, match=match, name=name)
            return []

        try:
            import numpy as _np  # noqa: F401
            from PIL import Image as _PILImage  # noqa: F401
        except Exception:
            return self.ocr_in_roi(box, match=match, name=name)

        img_h, img_w = int(shape[0]), int(shape[1])
        x1, y1, x2, y2 = box
        px1 = max(0, int(round(x1 * img_w)))
        py1 = max(0, int(round(y1 * img_h)))
        px2 = min(img_w, int(round(x2 * img_w)))
        py2 = min(img_h, int(round(y2 * img_h)))
        cw, ch = px2 - px1, py2 - py1
        if cw <= 0 or ch <= 0:
            return []

        roi_crop = src_frame[py1:py2, px1:px2]
        th = float(threshold) if threshold is not None else float(self.config.get("OCR 匹配阈值", 0.78))
        scale = max(1, int(scale_factor))
        angles = self._build_rotation_angles(angle_step, angle_range)

        for deg in angles:
            try:
                test_img = self._rotate_and_enhance_crop(
                    roi_crop,
                    angle=deg,
                    scale_factor=scale,
                    sharpen_strength=sharpen_strength,
                )
            except Exception:
                return self.ocr_in_roi(box, match=match, name=name)

            test_h, test_w = int(test_img.shape[0]), int(test_img.shape[1])
            sub_box = _make_box(0, 0, test_w, test_h, 1.0, name or "rotated_ocr")
            kwargs: dict[str, Any] = {"box": sub_box, "threshold": th, "frame": test_img}
            if match is not None:
                kwargs["match"] = match
            try:
                prev_suppressed = getattr(self, "_ocr_reread_suppressed", False)
                self._ocr_reread_suppressed = True
                try:
                    hits = self.ocr(**kwargs) or []
                finally:
                    self._ocr_reread_suppressed = prev_suppressed
            except TypeError:
                return self.ocr_in_roi(box, match=match, name=name)
            if hits:
                return [
                    self._map_rotated_box(
                        hit,
                        angle=deg,
                        crop_size=(cw, ch),
                        roi_offset=(px1, py1),
                        scale=scale,
                    )
                    for hit in hits
                ]
        return []

    def send_foreground_esc(self) -> bool:
        """在实机游戏窗口存在时走瞬时前台 Seize(SendInput) 发送真实 ESC，无头/单测安全返回 False。"""
        executor = getattr(self, "executor", None)
        if executor is None or isinstance(executor, _StandaloneExecutorStub):
            return False
        interaction = getattr(executor, "interaction", None)
        send_esc_fn = getattr(interaction, "send_foreground_esc", None)
        if callable(send_esc_fn):
            try:
                return bool(send_esc_fn())
            except Exception:
                return False
        return False

    def ocr(self, *args: Any, reread: bool = True, **kwargs: Any) -> Any:
        """委托父类执行 OCR：统计读字次数、默认不缩小原帧并按需执行小框二次放大重读。"""
        kwargs.setdefault("target_height", ocr_size.READ_HEIGHT)
        hang_watch.note_ocr()
        boxes = super().ocr(*args, **kwargs)
        if (
            not reread
            or getattr(self, "_ocr_reread_suppressed", False)
            or args
            or ocr_reread.trusted(boxes or [])
        ):
            return boxes
        frame = kwargs.get("frame")
        if frame is None or kwargs.get("box") is not None or not ocr_reread.qualifies(frame):
            return boxes
        name = str(kwargs.get("name") or "")
        cooldown = self.__dict__.setdefault("_ocr_reread_last_empty", {})
        now = time.monotonic()
        if now - cooldown.get(name, -1e9) < ocr_reread.REREAD_COOLDOWN_SECONDS:
            return boxes
        height, width = int(frame.shape[0]), int(frame.shape[1])
        shorter = None
        for attempt in ocr_reread.reread_images(frame):
            retry = dict(kwargs, frame=attempt.image, target_height=0, screenshot=False)
            hang_watch.note_ocr()
            found = ocr_reread.trusted(super().ocr(**retry) or [])
            if found and not ocr_reread.keeps_first_read(boxes or [], found):
                shorter = shorter or (found, attempt)
            elif found:
                cooldown.pop(name, None)
                _logger.info("OCR %s：第一次没读到，加边放大 %g 倍后读到", name, attempt.scale)
                return ocr_reread.map_back(found, attempt, width, height)
        if shorter is not None:
            cooldown.pop(name, None)
            found, attempt = shorter
            return ocr_reread.map_back(found, attempt, width, height)
        cooldown[name] = now
        return boxes

    def find_one(self, feature_name: str, *args: Any, **kwargs: Any) -> Any:
        """委托父类执行模板匹配，并在 `frame_recorder` 开启时自动记录匹配分。"""
        return super().find_one(feature_name, *args, **kwargs)

    def _mouse_button_held(self) -> bool:
        try:
            import win32api

            return any(int(win32api.GetAsyncKeyState(button)) & 0x8000 for button in (0x01, 0x02, 0x04))
        except Exception:
            return False

    def _mouse_button_held_by_player(self) -> bool:
        if not self._mouse_button_held():
            self._mouse_held_ignored = False
            return False
        if mouse_guard.player_still_for() < MOUSE_HELD_STILL_IGNORE_SECONDS:
            return True
        if not getattr(self, "_mouse_held_ignored", False):
            self._mouse_held_ignored = True
            self.log_info(
                f"鼠标按键一直显示按着，但鼠标 {MOUSE_HELD_STILL_IGNORE_SECONDS:.0f} 秒没动过，不再等它放开。"
            )
        return False

    def _wait_player_mouse(self) -> float:
        """若已安装 takeover 鼠标钩子，等待玩家鼠标停稳后再执行点击。"""
        if getattr(self, "player_plays_along", False) or not mouse_guard.hooked():
            return 0.0
        if mouse_guard.mouse_quiet(self._mouse_button_held_by_player()):
            return 0.0
        started = time.monotonic()
        self.info_set("鼠标", "等鼠标停下再按")
        told = False
        try:
            while not mouse_guard.mouse_quiet(self._mouse_button_held_by_player()):
                waited = time.monotonic() - started
                if not told and waited >= MOUSE_WAIT_NOTICE_SECONDS:
                    told = True
                    self.log_info(
                        f"已等待玩家鼠标停下 {waited:.0f} 秒，请松开鼠标以便继续自动操作。",
                        notify=True,
                    )
                if waited >= MOUSE_WAIT_SCHEDULED_MAX_SECONDS:
                    break
                self.sleep(MOUSE_LOOK_SECONDS)
        finally:
            waited = time.monotonic() - started
            mouse_guard.add_waited(waited)
            self.info_set("鼠标", "")
        return waited

    def _frame_dimensions(self) -> tuple[float, float]:
        w = float(getattr(self, "width", 0) or 0)
        h = float(getattr(self, "height", 0) or 0)
        if w > 0 and h > 0:
            return w, h
        method = getattr(getattr(self, "executor", None), "method", None)
        mw = float(getattr(method, "width", 0) or 0)
        mh = float(getattr(method, "height", 0) or 0)
        if mw > 0 and mh > 0:
            return mw, mh
        return 1920.0, 1080.0

    def _apply_jitter_relative(self, x: float, y: float) -> tuple[float, float]:
        if not click_jitter.enabled() or getattr(self, click_jitter.EXACT_ATTR, False):
            return x, y
        try:
            width, height = self._frame_dimensions()
            px = float(int(width * float(x)))
            py = float(int(height * float(y)))
            area = getattr(self, click_jitter.AREA_ATTR, None)
            pixel_area = (
                (area[0] * width, area[1] * height, area[2] * width, area[3] * height)
                if area is not None
                else None
            )
            memory = getattr(self, "_click_jitter_memory", None)
            if memory is None:
                memory = self._click_jitter_memory = click_jitter.PressMemory()
            moved = (
                click_jitter.offset_point(px, py, width, height, pixel_area)
                if memory.offset_allowed(px, py)
                else None
            )
            memory.remember(px, py, moved is not None)
            time.sleep(click_jitter.delay_before())
            if moved is None:
                return x, y
            return (moved[0] + 0.5) / width, (moved[1] + 0.5) / height
        except (TaskDisabledException, FinishedException):
            raise
        except Exception:
            return x, y

    def _apply_jitter_box(self, box: Any) -> Any:
        if not click_jitter.enabled() or getattr(self, click_jitter.EXACT_ATTR, False):
            return box
        try:
            width, height = self._frame_dimensions()
            rel_area = click_jitter.relative_box(box, width, height)
            if rel_area is None:
                return box
            cx = (rel_area[0] + rel_area[2] / 2.0) * width
            cy = (rel_area[1] + rel_area[3] / 2.0) * height
            pixel_area = (
                rel_area[0] * width,
                rel_area[1] * height,
                rel_area[2] * width,
                rel_area[3] * height,
            )
            memory = getattr(self, "_click_jitter_memory", None)
            if memory is None:
                memory = self._click_jitter_memory = click_jitter.PressMemory()
            moved = (
                click_jitter.offset_point(cx, cy, width, height, pixel_area)
                if memory.offset_allowed(cx, cy)
                else None
            )
            memory.remember(cx, cy, moved is not None)
            time.sleep(click_jitter.delay_before())
            if moved is None:
                return box
            return _make_box(
                int(round(moved[0])),
                int(round(moved[1])),
                1,
                1,
                float(getattr(box, "confidence", 1.0)),
                str(getattr(box, "name", "") or ""),
            )
        except (TaskDisabledException, FinishedException):
            raise
        except Exception:
            return box

    def click_box(self, box: Any, *args: Any, **kwargs: Any) -> Any:
        """委托父类执行框点击，等待玩家停手、按需应用拟真抖动、记录点击哨兵并使同帧缓存失效。"""
        self._wait_player_mouse()
        target_box = self._apply_jitter_box(box)
        box_label = getattr(box, "name", "") or f"{getattr(box, 'x', 'x')},{getattr(box, 'y', 'y')}"
        self._record_click_guard(f"{self._last_step_label}:{box_label}")
        self._invalidate_frame_cache(None)
        return super().click_box(target_box, *args, **kwargs)

    def click_relative(self, x: float, y: float, *args: Any, **kwargs: Any) -> Any:
        """委托父类执行相对坐标点击，等待玩家停手、按需应用拟真抖动、记录点击哨兵并使同帧缓存失效。"""
        self._wait_player_mouse()
        jx, jy = self._apply_jitter_relative(float(x), float(y))
        self._record_click_guard(f"{self._last_step_label}:{round(float(x), 2)},{round(float(y), 2)}")
        self._invalidate_frame_cache(None)
        return super().click_relative(jx, jy, *args, **kwargs)

    def send_key(self, key: str, *args: Any, **kwargs: Any) -> Any:
        """发送按键；国服实机 ESC 优先走瞬时前台 Seize(SendInput)，并失效同帧缓存。"""
        self._invalidate_frame_cache(None)
        if str(key).strip().upper() in ("ESC", "ESCAPE") and self.send_foreground_esc():
            return None
        return super().send_key(key, *args, **kwargs)

    def find_feature_in_roi(
        self,
        feature_name: str,
        box: Optional[NormalizedBox] = None,
        threshold: Optional[float] = None,
    ) -> Any:
        """在指定归一化 ROI 中检索 COCO 特征模板（真实帧启用同帧结果缓存）；缺失特征安全降级为 None。"""
        th = threshold if threshold is not None else float(self.config.get("模板匹配阈值", 0.82))
        cache_active = self._use_frame_cache()
        frame_for_cache = self._peek_latest_frame() if cache_active else None
        cache_key: Any = None
        if cache_active and frame_for_cache is not None:
            self._sync_frame_cache_for_frame(frame_for_cache)
            box_key = tuple(round(float(v), 4) for v in box) if box is not None else None
            cache_key = ("feat", str(feature_name), box_key, round(th, 3))
            if cache_key in self._frame_feature_cache:
                return self._frame_feature_cache[cache_key]

        def _store(res: Any) -> Any:
            if cache_key is not None:
                self._frame_feature_cache[cache_key] = res
            return res

        executor = getattr(self, "executor", None)
        feature_set = getattr(executor, "feature_set", None)
        is_unpatched_find_one = _unwrap_func(
            getattr(self.find_one, "__func__", None)
        ) in (
            _unwrap_func(_OkBaseTask.find_one),
            _unwrap_func(BaseNikkeTask.find_one),
        )
        if (
            (
                isinstance(executor, _StandaloneExecutorStub)
                or (feature_set is None and not hasattr(executor, "frame"))
            )
            and feature_set is None
            and is_unpatched_find_one
        ):
            return _store(None)
        feature_dict = getattr(feature_set, "feature_dict", None)
        coco_json = getattr(feature_set, "coco_json", None)
        if (
            isinstance(feature_dict, dict) and feature_name not in feature_dict
            and coco_json and "/" not in feature_name
            and not Path("ok_tasks/assets/coco_annotations.json").is_file()
        ):
            # ok 会为未加载的名称重读 COCO。保留共享和命名空间包的原有查找。
            try:
                path = Path(coco_json)
                if feature_name not in _coco_feature_names(path, path.stat().st_mtime_ns):
                    return _store(None)
            except (OSError, ValueError, TypeError, KeyError):
                pass
        if (
            feature_set is not None
            and getattr(feature_set, "width", 0) > 0
            and callable(getattr(feature_set, "feature_exists", None))
        ):
            if not isinstance(feature_dict, dict) or feature_name not in feature_dict:
                missing_cache = getattr(feature_set, "_yes_nk_missing_features", None)
                if missing_cache is None:
                    missing_cache = set()
                    try:
                        setattr(feature_set, "_yes_nk_missing_features", missing_cache)
                    except Exception:
                        missing_cache = None
                mc_key = (
                    int(getattr(feature_set, "width", 0) or 0),
                    int(getattr(feature_set, "height", 0) or 0),
                    str(feature_name),
                )
                if missing_cache is not None and mc_key in missing_cache:
                    return _store(None)
                try:
                    exists = feature_set.feature_exists(feature_name)
                except Exception:
                    return _store(None)
                if not exists:
                    if missing_cache is not None:
                        missing_cache.add(mc_key)
                    return _store(None)

        kwargs: dict[str, Any] = {"threshold": th}
        if box is not None:
            roi_box = self.roi(box, name=feature_name)
            # 若 FeatureSet 已按实机分辨率缩放过模板，且模板比当前 ROI 检索区域更大，提前安全跳过避免 OpenCV matchTemplate 崩溃
            if feature_set is not None and getattr(feature_set, "width", 0) > 0:
                try:
                    feat = getattr(feature_set, "feature_dict", {}).get(feature_name)
                    mat = getattr(feat, "mat", None)
                    if mat is not None and getattr(mat, "ndim", 0) >= 2:
                        tmpl_h, tmpl_w = int(mat.shape[0]), int(mat.shape[1])
                        roi_w = int(getattr(roi_box, "width", 0) or 0)
                        roi_h = int(getattr(roi_box, "height", 0) or 0)
                        if roi_w > 0 and roi_h > 0 and (tmpl_w > roi_w or tmpl_h > roi_h):
                            self._log_warn(
                                f"模板 {feature_name} ({tmpl_w}x{tmpl_h}) 大于检索区域 ({roi_w}x{roi_h})，已安全跳过"
                            )
                            return _store(None)
                except Exception:
                    pass
            kwargs["box"] = roi_box
        try:
            return _store(self.find_one(feature_name, **kwargs))
        except ValueError as exc:
            if "not found in featureDict" in str(exc):
                return _store(None)
            raise
        except Exception as exc:
            if "matchTemplate" in str(exc) or "size" in str(exc):
                self._log_warn(f"模板 {feature_name} 匹配区域异常，已安全跳过：{exc}")
                return _store(None)
            raise

    def click_ocr(
        self,
        keywords: str | Sequence[str],
        box: NormalizedBox,
        wait_after: float = 1.0,
        name: str = "",
    ) -> bool:
        """在局部 ROI 内按文字匹配并点击首个命中项。"""
        patterns = [keywords] if isinstance(keywords, str) else list(keywords)
        hits = self.ocr_in_roi(box, match=patterns, name=name)
        if not hits:
            return False
        self.notify_pressed()
        self.click_box(hits[0])
        if wait_after > 0:
            self._wait_step(wait_after)
        return True

    def click_feature_or_ocr(
        self,
        feature_name: str,
        ocr_keywords: str | Sequence[str],
        box: NormalizedBox,
        wait_after: float = 1.0,
    ) -> bool:
        """仿 YES-BD2 混合点击：优先匹配 COCO 图标特征，未命中时自动降级为局部 ROI OCR。"""
        feature_hit = self.find_feature_in_roi(feature_name, box=box)
        if feature_hit is not None:
            self.notify_pressed()
            self.click_box(feature_hit)
            if wait_after > 0:
                self._wait_step(wait_after)
            return True
        return self.click_ocr(ocr_keywords, box=box, wait_after=wait_after, name=feature_name)

    def press_and_confirm(
        self,
        label: str,
        press: Callable[[], object],
        confirmed: Callable[[], object],
        *,
        still_before: Callable[[], object] | None = None,
        harmless: bool = True,
        timeout: float | None = None,
        retry_after: float | None = None,
        poll: float | None = None,
        clock: Callable[[], float] | None = None,
    ) -> PressOutcome:
        """闭环按压原语：``harmless=False`` 强制 ``retries=0`` 杜绝误扣消费/重抽。"""
        self._last_step_label = label
        before_thumb = None
        if still_before is None and harmless:
            before_thumb = small_screen(self.capture_frame())
            if before_thumb is not None:
                still_before = lambda: not screen_changed(  # noqa: E731
                    before_thumb, small_screen(self.capture_frame())
                )

        def _wrapped_press() -> object:
            self.notify_pressed()
            return press()

        outcome = _press_and_confirm(
            label,
            _wrapped_press,
            confirmed,
            sleep=self._timed_sleep,
            log=self._log_warn,
            still_before=still_before,
            timeout=CONFIRM_TIMEOUT_SECONDS if timeout is None else timeout,
            retry_after=RETRY_AFTER_SECONDS if retry_after is None else retry_after,
            retries=1 if harmless else 0,
            poll=POLL_SECONDS if poll is None else poll,
            clock=self._now if clock is None else clock,
        )
        if outcome.confirmed:
            self.notify_progress()
        else:
            self._why = f"{label}：未确认完成（{outcome.reason}）"
        return outcome

    def press_next(
        self,
        label: str,
        press: Callable[[], object],
        nexts: Sequence[Next],
        *,
        key: tuple[str, Callable[[], object]] | None = None,
        fixed: Callable[[], object] | None = None,
        harmless: bool = True,
        timeout: float | None = None,
        retry_after: float | None = None,
        poll: float | None = None,
        clock: Callable[[], float] | None = None,
    ) -> NextOutcome:
        """带帧看门狗与有序补救的页面状态转移原语。"""
        self._last_step_label = label

        def _wrapped_press() -> object:
            self.notify_pressed()
            return press()

        wrapped_key = None
        if key is not None:
            key_label, key_fn = key
            wrapped_key = (
                key_label,
                lambda: (self.notify_pressed(), key_fn())[1],
            )

        wrapped_fixed = None
        if fixed is not None:
            wrapped_fixed = lambda: (self.notify_pressed(), fixed())[1]  # noqa: E731

        outcome = _press_next(
            label,
            _wrapped_press,
            nexts,
            capture=lambda: self.watch_frame(self.capture_frame()),
            sleep=self._timed_sleep,
            log=self._log_warn,
            key=wrapped_key,
            fixed=wrapped_fixed,
            harmless=harmless,
            timeout=CONFIRM_TIMEOUT_SECONDS if timeout is None else timeout,
            retry_after=RETRY_AFTER_SECONDS if retry_after is None else retry_after,
            poll=POLL_SECONDS if poll is None else poll,
            clock=self._now if clock is None else clock,
        )
        if outcome.reached:
            self.notify_progress()
        else:
            self._why = f"{label}：没看到目标画面（最后看到：{outcome.screen}）"
        return outcome

    def _peek_common_popup(self) -> bool:
        if self._find_any_popup_close_x() is not None:
            return True
        if self.has_ocr(NikkeROI.POPUP_TOP_RIGHT_CLOSE, ["关闭"], name="popup_close_peek"):
            return True
        if not self._is_known_business_modal() and self.has_ocr(
            NikkeROI.EVENT_PROMO_HEADER_ROI,
            ["剩余时间", "战线突破", "Supplies", "Daily", "Login", "LIFESTYLE", "Special"],
            name="event_promo_peek",
        ):
            return True
        return self.has_ocr(
            NikkeROI.POPUP_BOTTOM_DISMISS,
            ["点击进行下一步", "点击画面继续", "点击继续", "确认", "确定", "重新连接"],
            name="popup_dismiss_peek",
        )

    def enter_page(
        self,
        page_name: str,
        entry_action: Callable[[], object],
        target_check: Callable[[Any], object],
        *,
        label: str = "",
        before_check: Callable[[Any], object] | None = None,
        key: tuple[str, Callable[[], object]] | None = None,
        fixed: Callable[[], object] | None = None,
        harmless: bool = True,
        timeout: float | None = None,
        handle_popups: bool = False,
    ) -> NextOutcome:
        """进入指定游戏页面的统一闭环封装（目标 Next 固定置首）。"""
        step_label = label or f"进入{page_name}"
        self._last_step_label = step_label

        if handle_popups:
            pre_frame = self._peek_latest_frame()
            try:
                import numpy as _np

                has_real_frame = isinstance(pre_frame, _np.ndarray)
            except Exception:
                has_real_frame = False
            if has_real_frame and (
                not self._is_lobby_nav_unobscured(pre_frame) or self._peek_common_popup()
            ):
                self.dismiss_popups_until_clear(max_rounds=3)

        self.notify_pressed()
        first_res = entry_action()
        if first_res is False:
            self._why = f"{step_label}：未找到入口"
            return NextOutcome(False, "未找到入口")

        nexts: list[Next] = [
            Next(page_name, seen=target_check, goal=True),
            Next("加载画面", seen=lambda fr: self.is_loading_screen(fr), loading=True),
        ]
        if handle_popups:
            def _target_visible_on_latest_frame(fr: Any) -> bool:
                fresh = self._peek_latest_frame()
                return bool(target_check(fresh if fresh is not None else fr))

            def _dismiss_entry_popup(fr: Any) -> bool:
                if _target_visible_on_latest_frame(fr):
                    return False
                return self.handle_common_popups(close_any_x=not self._is_known_business_modal())

            nexts.append(
                Next(
                    "弹窗遮挡",
                    seen=lambda fr: not _target_visible_on_latest_frame(fr) and self._peek_common_popup(),
                    then=_dismiss_entry_popup,
                )
            )
        if before_check is not None:
            nexts.append(Next("原界面", seen=before_check, before=True))

        reached_fast = target_check(self.watch_frame(self.capture_frame()))
        if reached_fast:
            self.notify_progress()
            self.nikke_scene.mark(page_name)
            return NextOutcome(True, page_name)

        from collections import Counter
        from yes_nk.utils.press_next import _look

        handled_c: Counter[str] = Counter()
        # 页面切换常伴随 4~8 秒网络与过场动画，默认放宽到 6s（按钮小确认仍用 CONFIRM_TIMEOUT_SECONDS）
        t_out = max(6.0, float(CONFIRM_TIMEOUT_SECONDS)) if timeout is None else timeout
        r_after = RETRY_AFTER_SECONDS
        capture_fn = lambda: self.watch_frame(self.capture_frame())  # noqa: E731
        reached, last = _look(
            step_label,
            nexts,
            capture_fn,
            t_out,
            self._timed_sleep,
            self._log_warn,
            POLL_SECONDS,
            self._now,
            handled_c,
        )
        if reached:
            self.notify_progress()
            self.nikke_scene.mark(page_name)
            return NextOutcome(True, last)

        remedies: list[tuple[str, Callable[[], object]]] = []
        if harmless:
            remedies.append(("补按", entry_action))
            if key is not None:
                remedies.append((f"快捷键 {key[0]}", key[1]))
            if fixed is not None:
                remedies.append(("固定位置", fixed))

        before_names = {item.name for item in nexts if item.before}
        if last == "弹窗遮挡" and before_check is not None:
            fresh = self.watch_frame(self.capture_frame())
            if target_check(fresh):
                self.notify_progress()
                self.nikke_scene.mark(page_name)
                return NextOutcome(True, page_name)
            if before_check(fresh):
                last = "原界面"
        for remedy, act in remedies:
            if last not in before_names:
                break
            if remedy == "补按":
                self._timed_sleep(r_after)
                reached, last = _look(
                    step_label,
                    nexts,
                    capture_fn,
                    t_out,
                    self._timed_sleep,
                    self._log_warn,
                    POLL_SECONDS,
                    self._now,
                    handled_c,
                )
                if reached:
                    self.notify_progress()
                    self.nikke_scene.mark(page_name)
                    return NextOutcome(True, last)
                if last not in before_names:
                    break
            self._log_warn(f"{step_label}：按了没看到{page_name}（还是{last}），改用{remedy}。")
            self.notify_pressed()
            act()
            reached, last = _look(
                step_label,
                nexts,
                capture_fn,
                t_out,
                self._timed_sleep,
                self._log_warn,
                POLL_SECONDS,
                self._now,
                handled_c,
            )
            if reached:
                self.notify_progress()
                self.nikke_scene.mark(page_name)
                return NextOutcome(True, last, remedy)

        self._why = f"{step_label}：没看到{page_name}（最后看到：{last}）"
        return NextOutcome(False, last)

    def confirm_click_ocr(
        self,
        label: str,
        keywords: str | Sequence[str],
        box: NormalizedBox,
        *,
        confirmed: Callable[[], object] | None = None,
        harmless: bool = True,
        wait_after: float = 0.25,
        name: str = "",
    ) -> bool:
        """OCR 点击并做闭环确认（避免无确认反馈的盲点）。"""
        patterns = [keywords] if isinstance(keywords, str) else list(keywords)
        hits = self.ocr_in_roi(box, match=patterns, name=name)
        if not hits:
            return False

        before = small_screen(self.capture_frame()) if confirmed is None else None

        def _do_click() -> None:
            self.click_box(hits[0])
            if wait_after > 0:
                self._wait_step(wait_after)

        if confirmed is not None:
            return bool(
                self.press_and_confirm(
                    label,
                    _do_click,
                    confirmed,
                    harmless=harmless,
                )
            )

        self.notify_pressed()
        _do_click()
        if before is None:
            self.notify_progress()
            return True

        from yes_nk.utils.press_confirm import wait_for

        changed = wait_for(
            lambda: screen_changed(before, small_screen(self.capture_frame())),
            1.5,
            sleep=self._timed_sleep,
            poll=POLL_SECONDS,
            clock=self._now,
        )
        if changed:
            self.notify_progress()
        return True

    def confirm_click_feature_or_ocr(
        self,
        label: str,
        feature_name: str,
        ocr_keywords: str | Sequence[str],
        box: NormalizedBox,
        *,
        confirmed: Callable[[], object] | None = None,
        harmless: bool = True,
        wait_after: float = 0.25,
    ) -> bool:
        """模板/OCR 混合点击的闭环确认版本。"""
        feature_hit = self.find_feature_in_roi(feature_name, box=box)
        if feature_hit is None:
            return self.confirm_click_ocr(
                label,
                ocr_keywords,
                box,
                confirmed=confirmed,
                harmless=harmless,
                wait_after=wait_after,
                name=feature_name,
            )

        def _do_click() -> None:
            self.click_box(feature_hit)
            if wait_after > 0:
                self._wait_step(wait_after)

        if confirmed is not None:
            return bool(
                self.press_and_confirm(
                    label,
                    _do_click,
                    confirmed,
                    harmless=harmless,
                )
            )

        self.notify_pressed()
        _do_click()
        self.notify_progress()
        return True

    def _peek_latest_frame(self) -> Any:
        executor = getattr(self, "executor", None)
        nullable_fn = getattr(executor, "nullable_frame", None)
        if callable(nullable_fn):
            try:
                frame = nullable_fn()
                if frame is not None:
                    return frame
            except Exception:
                pass
        return getattr(self, "frame", None)

    @staticmethod
    def _is_lobby_nav_unobscured(frame: Any) -> bool:
        """弹窗或结算遮罩覆盖大厅时，底部导航条左侧“妮姬/部队”区域被暗化，最高亮度明显低于纯大厅界面。"""
        shape = getattr(frame, "shape", None)
        if shape is None or len(shape) < 2:
            return True
        h, w = int(shape[0]), int(shape[1])
        if h < 100 or w < 100:
            return True
        # 仅检测左侧 [0.36..0.48] 且下移至 [0.966..0.995]，避开居中弹窗/活动遮罩下边缘
        band = frame[int(h * 0.966) : int(h * 0.995), int(w * 0.36) : int(w * 0.48)]
        if getattr(band, "size", 0) <= 0:
            return True
        return int(band.max()) >= 150

    def _find_dark_header_close_x(self, frame: Any = None, threshold: float = 0.80) -> Any:
        """白底灰字模态弹窗（如派遣公告栏）的深色 X 关闭按钮反色匹配。"""
        target_frame = frame if frame is not None else self._peek_latest_frame()
        if target_frame is None:
            return None
        feature_set = getattr(getattr(self, "executor", None), "feature_set", None)
        if feature_set is None:
            return None
        try:
            import cv2

            if callable(getattr(feature_set, "check_size", None)):
                feature_set.check_size(target_frame)
            if callable(getattr(feature_set, "ensure_feature", None)):
                feature_set.ensure_feature("popup_close_x")
            feat = getattr(feature_set, "feature_dict", {}).get("popup_close_x")
            if feat is None or getattr(feat, "mat", None) is None:
                return None
            h, w = target_frame.shape[:2]
            rx1, ry1, rx2, ry2 = NikkeROI.POPUP_TOP_RIGHT_CLOSE
            px1, py1, px2, py2 = int(w * rx1), int(h * ry1), int(w * rx2), int(h * ry2)
            roi = target_frame[py1:py2, px1:px2]
            tmpl = feat.mat
            if roi.shape[0] < tmpl.shape[0] or roi.shape[1] < tmpl.shape[1]:
                return None
            inv_roi = 255 - (cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if roi.ndim == 3 else roi)
            g_tmpl = cv2.cvtColor(tmpl, cv2.COLOR_BGR2GRAY) if tmpl.ndim == 3 else tmpl
            res = cv2.matchTemplate(inv_roi, g_tmpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if float(max_val) < threshold:
                return None
            return _make_box(
                px1 + int(max_loc[0]),
                py1 + int(max_loc[1]),
                int(tmpl.shape[1]),
                int(tmpl.shape[0]),
                float(max_val),
                "popup_close_x",
            )
        except Exception:
            return None

    def _find_modal_white_close_x(self, frame: Any = None, threshold: float = 0.44) -> Any:
        """识别活动/签到弹窗右上角亮色 X 关闭按钮（兼容亮色插画与非纯黑底）。"""
        target_frame = frame if frame is not None else self._peek_latest_frame()
        if target_frame is None:
            return None
        shape = getattr(target_frame, "shape", None)
        if shape is None or len(shape) < 2:
            return None
        try:
            import cv2
            import numpy as np

            h, w = int(shape[0]), int(shape[1])
            rx1, ry1, rx2, ry2 = NikkeROI.MODAL_CLOSE_X_STRIP
            px1, py1 = max(0, int(w * rx1)), max(0, int(h * ry1))
            px2, py2 = min(w, int(w * rx2)), min(h, int(h * ry2))
            roi = target_frame[py1:py2, px1:px2]
            if roi.size <= 0:
                return None
            gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY).astype(np.float32) if roi.ndim == 3 else roi.astype(np.float32)
            scale = w / 1600.0
            best: tuple[float, int, int, int] | None = None
            for base_sz in (19, 23, 27):
                sz = max(13, int(round(base_sz * scale)) | 1)
                if gray.shape[0] < sz or gray.shape[1] < sz:
                    continue
                kern = np.full((sz, sz), -0.45, dtype=np.float32)
                for idx in range(2, sz - 2):
                    for delta in (-1, 0, 1):
                        if 0 <= idx + delta < sz:
                            kern[idx, idx + delta] = 1.0
                        if 0 <= sz - 1 - idx + delta < sz:
                            kern[idx, sz - 1 - idx + delta] = 1.0
                kern -= kern.mean()
                res = cv2.matchTemplate(gray, kern, cv2.TM_CCOEFF_NORMED)
                _, mv, _, ml = cv2.minMaxLoc(res)
                patch = gray[ml[1] : ml[1] + sz, ml[0] : ml[0] + sz]
                diag = [patch[i, i] for i in range(3, sz - 3)] + [
                    patch[i, sz - 1 - i] for i in range(3, sz - 3)
                ]
                if not diag:
                    continue
                d_mean = float(np.mean(diag))
                contrast = d_mean - float(patch.mean())
                if float(mv) >= threshold and contrast >= 28.0 and d_mean >= 175.0:
                    if best is None or float(mv) > best[0]:
                        best = (float(mv), px1 + int(ml[0]), py1 + int(ml[1]), sz)
            if best is None:
                return None
            score, bx, by, sz = best
            return _make_box(bx, by, sz, sz, score, "modal_white_close_x")
        except Exception:
            return None

    def _is_known_business_modal(self) -> bool:
        """识别派遣公告栏/任务/好友/邮箱等业务模态框标题，防止被活动宣传检测误判关闭。"""
        return self.has_ocr(
            NikkeROI.MODAL_TOP_HEADER,
            ["派遣公告栏", "公告栏", "任务", "好友", "邮箱", "前哨", "竞技场信息", "竞技场"],
            name="business_modal_header_guard",
        )

    def _other_claim_all_panel_present(self) -> bool:
        """当前帧的「全部领取」是否归属登录奖励以外的业务弹窗（默认 False，由子类覆盖）。"""
        return False

    def _dismiss_event_promo_popup(self, frame: Any = None) -> bool:
        """关闭登录/限时活动居中弹窗（如 Daily Login / 战线突破 / 5x5 Supplies / Rapi 礼遇）。"""
        target = frame if frame is not None else self._peek_latest_frame()
        if target is not None and self._is_lobby_nav_unobscured(target):
            return False
        if self._is_known_business_modal():
            return False
        if self._other_claim_all_panel_present():
            return False
        has_promo_header = self.has_ocr(
            NikkeROI.EVENT_PROMO_HEADER_ROI,
            ["剩余时间", "战线突破", "Supplies", "Daily", "Login", "LIFESTYLE", "Special", "累计登入", "签到", "感谢大家的支持"],
            name="event_promo_header",
        )
        if not has_promo_header:
            return False
        claim_hits = self.ocr_in_roi(
            (0.42, 0.72, 0.72, 0.98),
            match=["全部领取"],
            name="event_promo_claim_all",
        )
        if claim_hits:
            colorful = self.is_box_colorful(
                claim_hits[0],
                thresh=0.10,
                pad_ratio=(0.20, 0.36),
                frame=target,
            )
            if colorful is not False:
                self.notify_pressed()
                self.click_box(claim_hits[0])
                self._wait_step(0.5)
                self.nikke_scene.record_popup_dismissed()
                return True
        white_x = self._find_modal_white_close_x(target)
        if white_x is not None:
            self.notify_pressed()
            self.click_box(white_x)
            self._wait_step(0.5)
            self.nikke_scene.record_popup_dismissed()
            return True
        if target is not None:
            try:
                is_real = float(target.std()) >= 5.0
            except Exception:
                is_real = False
            if is_real and self.close_popup_by_blank(
                lambda: not self.has_ocr((0.42, 0.72, 0.72, 0.98), ["全部领取"], name="promo_verify_closed"),
                attempts=1,
                wait_timeout=1.2,
            ):
                self.nikke_scene.record_popup_dismissed()
                return True
        return False

    def _find_any_popup_close_x(self, frame: Any = None) -> Any:
        hit = self.find_feature_in_roi("popup_close_x", box=NikkeROI.POPUP_TOP_RIGHT_CLOSE)
        if hit is not None:
            return hit
        return self._find_dark_header_close_x(frame=frame)

    def _dismiss_center_notice_popup(self) -> bool:
        """处理前景居中的安全通知弹窗（如好友收发完成通知），消费/破坏类弹窗一律跳过。"""
        center_hits = self.ocr_in_roi(NikkeROI.POPUP_CENTER_DIALOG, name="popup_center_safety")
        joined = " ".join(str(getattr(item, "name", "") or "") for item in center_hits)
        if any(tok in joined for tok in _SAFE_CENTER_DIALOG_FORBIDDEN):
            return False
        if self.click_ocr(
            ["确认", "确定", "重新连接", "重试", "知道了"],
            NikkeROI.POPUP_CENTER_DIALOG,
            wait_after=0.5,
            name="popup_center_confirm",
        ):
            self.nikke_scene.record_popup_dismissed()
            return True
        return False

    def _dismiss_reward_overlay(self, frame: Any = None) -> bool:
        """关闭无“点击继续”字样的纯“—— 奖励 ——”/指挥官升级领取遮罩界面。"""
        has_reward_header = self.has_ocr(
            NikkeROI.POPUP_REWARD_HEADER, ["奖励"], name="popup_reward_header"
        ) or self.has_ocr(
            NikkeROI.POPUP_CENTER_DIALOG,
            ["点击领取奖励", "指挥官升级", "LEVEL UP"],
            name="popup_reward_center_peek",
        )
        if not has_reward_header:
            return False
        # 若底部仍可见高亮操作按钮（如通行证/任务页/前哨主弹窗本身），绝不误触发空白点
        if self.has_ocr(
            NikkeROI.BOTTOM_ACTION_BAR,
            ["全部领取", "全部派遣", "赠送", "购买", "刷新", "开始", "获得奖励"],
            name="popup_reward_guard",
        ):
            return False
        check_frame = frame if frame is not None else self._peek_latest_frame()
        if check_frame is not None and self._is_lobby_nav_unobscured(check_frame):
            return False
        if self.click_ocr(
            ["点击领取奖励", "点击领取"],
            (0.24, 0.45, 0.76, 0.92),
            wait_after=0.6,
            name="popup_reward_claim_btn",
        ):
            self.nikke_scene.record_popup_dismissed()
            return True
        self.notify_pressed()
        self.click_relative(0.50, 0.88)
        self._wait_step(0.6)
        self.nikke_scene.record_popup_dismissed()
        return True

    def _requires_lobby_body_anchor(self, frame: Any) -> bool:
        """实机真图且已加载 FeatureSet 时，必须额外确认大厅主体图标，避免妮姬/物品栏/弹窗误判为大厅。"""
        if frame is None:
            return False
        try:
            import numpy as np

            is_ndarray = isinstance(frame, np.ndarray)
        except Exception:
            is_ndarray = False
        if not is_ndarray:
            return False
        feature_set = getattr(getattr(self, "executor", None), "feature_set", None)
        return feature_set is not None and getattr(feature_set, "width", 0) > 0

    def _has_lobby_body_anchor(self) -> bool:
        """检测仅在主大厅中央区域出现、不会出现在妮姬/背包/弹窗里的主体锚点。"""
        if (
            self.find_feature_in_roi(
                "lobby_ark_icon",
                box=NikkeROI.LOBBY_RIGHT_SHORTCUTS,
                threshold=0.75,
            )
            is not None
            or self.find_feature_in_roi(
                "lobby_cash_shop_icon",
                box=NikkeROI.LOBBY_LEFT_SHOP_OUTPOST,
                threshold=0.75,
            )
            is not None
            or self.find_feature_in_roi(
                "lobby_shop_icon",
                box=NikkeROI.LOBBY_LEFT_SHOP_OUTPOST,
                threshold=0.75,
            )
            is not None
        ):
            return True
        if self.has_ocr(
            NikkeROI.LOBBY_RIGHT_SHORTCUTS,
            ["方舟", "作战出击"],
            name="lobby_body_anchor",
        ):
            return True
        return self.has_ocr(
            NikkeROI.LOBBY_LEFT_SHOP_OUTPOST,
            ["付费商店", "商店", "前哨基地"],
            name="lobby_body_anchor",
        )

    def in_lobby(self, frame: Any = None) -> bool:
        """通过底部固定菜单栏、遮罩状态与大厅主体锚点判断是否处于干净的游戏大厅。"""
        check_frame = frame if frame is not None else self._peek_latest_frame()
        if check_frame is not None and not self._is_lobby_nav_unobscured(check_frame):
            return False
        if self._find_any_popup_close_x(check_frame) is not None:
            return False
        hits = self.ocr_in_roi(
            NikkeROI.LOBBY_BOTTOM_NAV,
            match=list(NikkeScene.LOBBY_ANCHOR_KEYWORDS),
            name="lobby_nav",
        )
        if 0 < len(hits) < 2:
            matched_text = str(getattr(hits[0], "name", "") or "").strip()
            if len(matched_text) <= 8 and "。" not in matched_text and "，" not in matched_text:
                near_miss.note(
                    self._log_warn,
                    "大厅底部导航",
                    NikkeScene.LOBBY_ANCHOR_KEYWORDS,
                    matched_text,
                    len(hits),
                    2,
                )
        if len(hits) >= 2:
            if self._requires_lobby_body_anchor(check_frame) and not self._has_lobby_body_anchor():
                return False
            self.nikke_scene.mark("lobby")
            return True
        if self.find_feature_in_roi("lobby_ark_icon", box=NikkeROI.LOBBY_RIGHT_SHORTCUTS):
            self.nikke_scene.mark("lobby")
            return True
        return False

    def _dismiss_feibi_flash_sale(self) -> bool:
        """处理 MaaNikke feibifalshsale（菲比快闪礼包弹窗）：点击关闭/关闭画面 -> 确认。"""
        hits = self.ocr_in_roi(
            NikkeROI.FEIBI_FLASH_SALE_AREA,
            match=["同时出现的礼包", "选择一个购买", "SALE"],
            name="feibi_flash_sale",
        )
        if not hits:
            return False
        hit_texts = " ".join(str(getattr(item, "name", "") or "") for item in hits)
        is_feibi = ("同时出现的礼包" in hit_texts) or ("选择一个购买" in hit_texts)
        if not is_feibi:
            if not self.has_ocr(
                NikkeROI.FEIBI_FLASH_SALE_AREA,
                ["点击关闭", "关闭画面"],
                name="feibi_flash_sale_close_peek",
            ):
                return False
        closed = self.click_ocr(
            ["点击关闭", "关闭画面", "关闭"],
            NikkeROI.FEIBI_FLASH_SALE_AREA,
            wait_after=0.5,
            name="feibi_close_btn",
        )
        if closed:
            self.click_ocr(
                ["确认"],
                NikkeROI.POPUP_CENTER_DIALOG,
                wait_after=0.5,
                name="feibi_confirm_close",
            )
            self.nikke_scene.record_popup_dismissed()
            return True
        if is_feibi and self.click_ocr(
            ["确认"],
            NikkeROI.POPUP_CENTER_DIALOG,
            wait_after=0.5,
            name="feibi_confirm_close",
        ):
            self.nikke_scene.record_popup_dismissed()
            return True
        return False

    def _dismiss_pass_recommend_popup(self) -> bool:
        """处理购买PASS推荐/全新角色弹窗（close_passrewards / loginevent_newchare）。"""
        if self.has_ocr(
            NikkeROI.PASS_RECOMMEND_POPUP,
            ["购买PASS", "全新角色"],
            name="pass_recommend_popup",
        ):
            # 实机正在查看通行证弹窗时，标题栏自带“购买PASS”按钮，若同屏存在“奖励/任务”双页签则绝不能误当推荐广告关闭
            tabs_hits = self.ocr_in_roi(
                (0.32, 0.27, 0.68, 0.39),
                match=["奖励", "任务"],
                name="pass_modal_tabs_guard",
            )
            tab_text = " ".join(str(getattr(item, "name", "") or "") for item in tabs_hits)
            if "奖励" in tab_text and "任务" in tab_text:
                return False
            close_x = self._find_any_popup_close_x()
            self.notify_pressed()
            if close_x is not None:
                self.click_box(close_x)
            else:
                self.click_relative(1145.0 / 1280.0, 566.0 / 720.0)
            self._wait_step(0.5)
            self.nikke_scene.record_popup_dismissed()
            return True
        if self.has_ocr(
            NikkeROI.LOGIN_NEW_CHAR_POPUP,
            ["全新角色"],
            name="new_char_promo_popup",
        ):
            close_x = self._find_any_popup_close_x()
            self.notify_pressed()
            if close_x is not None:
                self.click_box(close_x)
            else:
                self.click_relative(1097.0 / 1280.0, 490.5 / 720.0)
            self._wait_step(0.5)
            self.nikke_scene.record_popup_dismissed()
            return True
        return False

    def _dismiss_no_claimable_popup(self) -> bool:
        """处理“没有可领取的奖励”/“没有可领取”提示弹窗（clickclaim_do_none）。"""
        if not self.has_ocr(
            NikkeROI.POPUP_NO_CLAIMABLE_REWARD,
            ["没有可领取的奖励", "没有可领取", "没有可领"],
            name="popup_no_claimable",
        ):
            return False
        if self.click_ocr(
            ["确认", "确定", "关闭"],
            NikkeROI.POPUP_CENTER_DIALOG,
            wait_after=0.5,
            name="popup_no_claimable_ok",
        ):
            self.nikke_scene.record_popup_dismissed()
            return True
        close_x = self._find_any_popup_close_x()
        self.notify_pressed()
        if close_x is not None:
            self.click_box(close_x)
        else:
            self.click_relative(1134.0 / 1280.0, 566.5 / 720.0)
        self._wait_step(0.5)
        self.nikke_scene.record_popup_dismissed()
        return True

    def _dismiss_raid_and_recruit_results(self) -> bool:
        """处理单人突击最终排名与招募结算误停页（soloraid_commonend / recruitpage）。"""
        if self.has_ocr(
            NikkeROI.SOLO_RAID_RESULT,
            ["单人突击最终排名", "最终排名", "RAID RESULT"],
            name="solo_raid_result_check",
        ):
            self.notify_pressed()
            self.click_relative(1093.0 / 1280.0, 353.0 / 720.0)
            self._wait_step(0.5)
            self.nikke_scene.record_popup_dismissed()
            return True
        if self.has_ocr(
            NikkeROI.FULL_CENTER,
            ["RECRUITMENT", "RESULT"],
            name="recruit_result_check",
        ):
            if self.click_ocr(
                ["确认", "取消", "返回"],
                NikkeROI.RECRUIT_RESULT_ACTIONS,
                wait_after=0.5,
                name="recruit_result_dismiss",
            ):
                self.nikke_scene.record_popup_dismissed()
                return True
        return False

    def _is_combat_pause_modal(self) -> bool:
        """检测是否处于战斗暂停界面（顶部“暂停” + 底部“放弃战斗/快速完成/重新挑战”）。"""
        has_pause = self.has_ocr(
            (0.38, 0.03, 0.62, 0.14),
            ["暂停"],
            name="combat_pause_header_check",
        )
        if not has_pause:
            return False
        return self.has_ocr(
            (0.30, 0.87, 0.70, 0.97),
            ["放弃战斗", "快速完成", "重新挑战"],
            name="combat_pause_actions_check",
        )

    def _is_exit_game_dialog(self) -> bool:
        """检测大厅误触 ESC 弹出的“确定要结束游戏吗？”弹窗。"""
        return self.has_ocr(
            NikkeROI.POPUP_CENTER_DIALOG,
            ["确定要结束游戏吗", "确定要结束", "结束游戏"],
            name="exit_game_dialog_check",
        )

    def _is_in_active_combat(self, frame: Any = None) -> bool:
        """检测是否正处于战斗画面或战斗暂停弹窗。"""
        _ = frame
        if self._is_combat_pause_modal():
            return True
        if self.find_feature_in_roi("fighting_flag", box=(0.0, 0.0, 0.10, 0.10)) is not None:
            return True
        return self.has_ocr(
            (0.0, 0.0, 0.12, 0.12),
            ["AUTO"],
            name="combat_auto_peek",
        )

    def _try_abort_combat(self) -> bool:
        """在战斗卡死/超时恢复大厅时，通过“暂停 -> 放弃战斗 -> 确认”安全脱离战斗。"""
        if not self._is_combat_pause_modal():
            self.send_key("ESC")
            self.notify_pressed()
            self._timed_sleep(0.6)
        if not self._is_combat_pause_modal():
            return False
        if not self.click_ocr(
            ["放弃战斗"],
            (0.30, 0.87, 0.54, 0.97),
            wait_after=0.6,
            name="combat_pause_give_up",
        ):
            return False
        self.click_ocr(
            ["确认", "确定"],
            (0.28, 0.50, 0.72, 0.75),
            wait_after=1.2,
            name="combat_give_up_confirm",
        )
        self.notify_progress()
        return True

    def handle_common_popups(self, *, close_any_x: bool = True) -> bool:
        """清理国服高频登录公告、每日签到、通知确认、奖励结算、PASS推荐与菲比快闪礼包弹窗。"""
        frame = self._peek_latest_frame() if self._use_frame_cache() else None
        if isinstance(frame, np.ndarray) and frame.ndim == 3 and min(frame.shape[:2]) > 0 and frame.shape[2] >= 3:
            self._sync_frame_cache_for_frame(frame)
            threshold = float(self.config.get("OCR 匹配阈值", 0.78))
            self._popup_ocr_snapshot = (id(frame), threshold, None)
        try:
            return self._handle_common_popups(close_any_x=close_any_x)
        finally:
            self._popup_ocr_snapshot = None

    def _handle_common_popups(self, *, close_any_x: bool) -> bool:
        if self._is_exit_game_dialog():
            if not self.click_ocr(
                ["取消"],
                NikkeROI.POPUP_CENTER_DIALOG,
                wait_after=0.4,
                name="exit_game_cancel",
            ):
                close_x = self._find_any_popup_close_x()
                if close_x is not None:
                    self.notify_pressed()
                    self.click_box(close_x)
                    self._wait_step(0.4)
            self.nikke_scene.record_popup_dismissed()
            return True

        # 战斗暂停弹窗点右上角 X 会直接恢复战斗导致死循环，禁止当作普通弹窗关闭
        if self._is_combat_pause_modal():
            return False

        if self.click_feature_or_ocr(
            "popup_dont_show_today",
            ["今日不再显示", "今天不再显示"],
            NikkeROI.POPUP_CENTER_DIALOG,
            wait_after=0.3,
        ):
            self.log_info("已勾选弹窗“今日不再显示”")

        if self._dismiss_feibi_flash_sale():
            return True

        if self._dismiss_pass_recommend_popup():
            return True

        if self._dismiss_no_claimable_popup():
            return True

        if self._dismiss_raid_and_recruit_results():
            return True

        if self._dismiss_event_promo_popup():
            return True

        if self._dismiss_center_notice_popup():
            return True

        if close_any_x:
            close_x = self._find_any_popup_close_x()
            if close_x is not None:
                self.notify_pressed()
                self.click_box(close_x)
                self._wait_step(0.5)
                self.nikke_scene.record_popup_dismissed()
                return True

            if self.click_ocr(
                ["关闭", "点击关闭画面"],
                NikkeROI.POPUP_TOP_RIGHT_CLOSE,
                wait_after=0.5,
                name="popup_close_x",
            ):
                self.nikke_scene.record_popup_dismissed()
                return True

        if self.click_ocr(
            [
                "点击任意处进行下一步",
                "点击进行下一步",
                "点击画面继续",
                "点击继续",
                "确认",
                "确定",
                "重新连接",
                "点击空白处",
                "点击任意处",
            ],
            NikkeROI.POPUP_BOTTOM_DISMISS,
            wait_after=0.5,
            name="popup_dismiss",
        ):
            self.nikke_scene.record_popup_dismissed()
            return True

        if self._dismiss_reward_overlay():
            return True

        return False

    def dismiss_popups_until_clear(self, max_rounds: int = 2, *, close_any_x: bool = True) -> int:
        """有界循环清理连续弹窗；实帧画面无变化时提前结束避免死循环。"""
        closed = 0
        for _ in range(max(1, int(max_rounds))):
            before = small_screen(self.capture_frame())
            if not self.handle_common_popups(close_any_x=close_any_x):
                break
            closed += 1
            after = small_screen(self.capture_frame())
            if before is not None and after is not None and not screen_changed(before, after):
                break
        return closed

    def dismiss_transient_popups(self, max_rounds: int = 2) -> int:
        """仅清理领奖/提示/广告类瞬态遮罩，不误点所在业务弹窗（如前哨防御/派遣/任务）的右上角 X。"""
        return self.dismiss_popups_until_clear(max_rounds=max_rounds, close_any_x=False)

    def is_box_colorful(
        self,
        box: Any,
        thresh: float = 0.10,
        pad_ratio: tuple[float, float] = (0.0, 0.0),
        frame: Any = None,
    ) -> bool | None:
        """基于 Hasler-Süsstrunk RGB 对立色度统计判断控件区域是否高亮彩色；无实帧返回 None。"""
        target = frame if frame is not None else self._peek_latest_frame()
        try:
            import numpy as np
        except Exception:
            return None
        if not isinstance(target, np.ndarray) or target.ndim < 3:
            return None
        fh, fw = int(target.shape[0]), int(target.shape[1])
        if fh < 200 or fw < 300 or float(target.std()) < 5.0:
            return None

        if isinstance(box, (tuple, list)) and len(box) >= 4:
            x1 = float(box[0]) * fw
            y1 = float(box[1]) * fh
            x2 = float(box[2]) * fw
            y2 = float(box[3]) * fh
        else:
            bx = getattr(box, "x", None)
            by = getattr(box, "y", None)
            bw = getattr(box, "width", None)
            bh = getattr(box, "height", None)
            if not all(isinstance(v, (int, float)) for v in (bx, by, bw, bh)):
                return None
            x1, y1 = float(bx), float(by)
            x2, y2 = float(bx) + float(bw), float(by) + float(bh)

        rw, rh = max(1.0, x2 - x1), max(1.0, y2 - y1)
        pad_x = rw * float(pad_ratio[0])
        pad_y = rh * float(pad_ratio[1])
        px1 = max(0, int(round(x1 - pad_x)))
        py1 = max(0, int(round(y1 - pad_y)))
        px2 = min(fw, int(round(x2 + pad_x)))
        py2 = min(fh, int(round(y2 + pad_y)))
        if px2 <= px1 + 2 or py2 <= py1 + 2:
            return None

        roi = target[py1:py2, px1:px2, :3].astype(np.float32)
        b_ch, g_ch, r_ch = roi[:, :, 0], roi[:, :, 1], roi[:, :, 2]
        rg = r_ch - g_ch
        yb = 0.5 * (r_ch + g_ch) - b_ch
        std_root = math.sqrt(float(rg.std()) ** 2 + float(yb.std()) ** 2)
        mean_root = math.sqrt(float(rg.mean()) ** 2 + float(yb.mean()) ** 2)
        colorfulness = (std_root + 0.3 * mean_root) / 255.0
        return colorfulness > float(thresh)

    def race_until(
        self,
        predicates: dict[str, Callable[[], Any]],
        *,
        timeout: float = 10.0,
        reclick_fn: Callable[[], Any] | None = None,
        reclick_at: float = 5.0,
        poll_interval: float = 0.15,
    ) -> tuple[str | None, Any]:
        """零 settle 瞬态信号赛跑：按谓词字典顺序检测，任一首帧命中立即返回 `(key, value)`。"""
        start = self._now()
        deadline = start + max(0.05, float(timeout))
        reclicked = False
        interval = max(0.05, float(poll_interval))
        while True:
            self.watch_frame(self.capture_frame())
            for key, fn in predicates.items():
                val = fn()
                if val:
                    self.notify_progress()
                    return key, val
            elapsed = self._now() - start
            if reclick_fn is not None and not reclicked and elapsed >= float(reclick_at):
                reclick_fn()
                reclicked = True
            if self._now() >= deadline:
                return None, None
            self._timed_sleep(interval)

    def close_popup_by_blank(
        self,
        verify: Callable[[], bool],
        *,
        x: float = 0.78,
        y: float = 0.50,
        attempts: int = 2,
        wait_timeout: float = 2.0,
    ) -> bool:
        """点击模态面板外空白遮罩区域关闭皮肤易变的弹窗，并轮询 verify() 确认关闭。"""
        tries = max(1, int(attempts))
        for _ in range(tries):
            self.notify_pressed()
            self.click_relative(float(x), float(y))
            self._wait_step(0.5)
            deadline = self._now() + max(0.2, float(wait_timeout))
            while True:
                if verify():
                    self.notify_progress()
                    return True
                if self._now() >= deadline:
                    break
                self._timed_sleep(0.25)
                self.watch_frame(self.capture_frame())
        return False

    def match_screen(self, name: str, spec: dict[str, Any] | None = None) -> bool:
        """按声明式规范判定当前帧是否处于目标界面（features 与 / any_features 或 / keywords / absent 消歧）。"""
        entry = spec if spec is not None else SCREEN_REGISTRY.get(name)
        if not entry:
            return False

        for absent_feat in entry.get("absent") or ():
            if self.find_feature_in_roi(str(absent_feat)) is not None:
                return False

        features = entry.get("features") or ()
        if features:
            for feat in features:
                if self.find_feature_in_roi(str(feat)) is None:
                    return False

        any_features = entry.get("any_features") or ()
        if any_features:
            if not any(self.find_feature_in_roi(str(feat)) is not None for feat in any_features):
                return False

        keywords = entry.get("keywords") or ()
        if keywords:
            ocr_box = entry.get("ocr_box") or NikkeROI.FULL_CENTER
            if not self.has_ocr(ocr_box, list(keywords), name=f"screen_{name}"):
                return False

        return bool(features or any_features or keywords)

    def current_screen(self) -> str | None:
        """按 priority 降序（同级保持注册序）识别当前屏幕界面名，未命中返回 None。"""
        ordered = sorted(
            SCREEN_REGISTRY.items(),
            key=lambda item: -int(item[1].get("priority", 0)),
        )
        for name, spec in ordered:
            if self.match_screen(name, spec=spec):
                return name
        return None

    def wait_screen(
        self,
        name: str,
        timeout: float = 10.0,
        min_frames: int | None = None,
    ) -> bool:
        """轮询等待进入指定已注册界面，支持连续 N 帧命中防动画抖动。"""
        spec = SCREEN_REGISTRY.get(name)
        if spec is None:
            return False
        required = max(1, int(min_frames if min_frames is not None else spec.get("min_frames", 1)))
        streak = 0
        deadline = self._now() + max(0.1, float(timeout))
        while True:
            if self.match_screen(name, spec=spec):
                streak += 1
                if streak >= required:
                    self.notify_progress()
                    return True
            else:
                streak = 0
            if self._now() >= deadline:
                return False
            self._timed_sleep(0.25)
            self.watch_frame(self.capture_frame())

    def is_period_done(self, key: str, period: str = "day") -> bool:
        """判断子流程在当前游戏周期（day/week/month，北京时间 05:00 边界）内是否已完成。"""
        if not getattr(self, "_period_done_enabled", False):
            return False
        if getattr(getattr(self, "executor", None), "debug", False):
            return False
        return run_history.default_store().done_in_period(f"period:{key}", period=period)

    def mark_period_done(self, key: str, period: str = "day") -> None:
        """记录子流程在本游戏周期已完成；debug 或非实机占位执行器下不落盘。"""
        _ = period
        if not getattr(self, "_period_done_enabled", False):
            return
        if getattr(getattr(self, "executor", None), "debug", False):
            return
        run_history.default_store().record(f"period:{key}", ok=True)

    def clear_period_done_all(self) -> int:
        """清空本任务所有周期完成标记，返回清除条数。"""
        store = run_history.default_store()
        cleared = 0
        for key in getattr(self, "done_keys", {}) or {}:
            if store.clear_key(f"period:{key}"):
                cleared += 1
        return cleared

    def wait_battle_result(
        self,
        label: str,
        *,
        max_battle_seconds: float = 180.0,
        poll_interval: float = 0.5,
        settle_time: float = 0.0,
        check_interrupts: bool = True,
        auto_enable_battle: bool = False,
        check_defeat: bool = False,
        result_keywords: Sequence[str] = (
            "点击画面继续",
            "点击继续",
            "下一关",
            "再次挑战",
            "确认",
            "返回",
        ),
        defeat_keywords: Sequence[str] = ("战斗失败", "失败", "DEFEAT", "FAILED"),
    ) -> tuple[bool, bool]:
        """闭环等待战斗结束并点击结算按钮，支持中断哨兵快速失败、结算稳定复核与一次性自动开战。"""
        self._last_step_label = label
        waiter = ProgressWait(
            self._now(),
            stuck=STUCK_SECONDS,
            cap=max(STUCK_SECONDS, float(max_battle_seconds)),
            popups=False,
        )
        interval = max(0.1, float(poll_interval))
        auto_checked = False
        while True:
            frame = self.watch_frame(self.capture_frame())
            defeat_hits = (
                self.ocr_in_roi(
                    NikkeROI.BATTLE_RESULT_AREA,
                    match=list(defeat_keywords),
                    name="battle_defeat_check",
                )
                if check_defeat
                else []
            )
            result_hits = self.ocr_in_roi(
                NikkeROI.BATTLE_RESULT_AREA,
                match=list(result_keywords),
                name="battle_result_check",
            )
            if result_hits:
                target_hit = result_hits[0]
                if settle_time > 0:
                    self._timed_sleep(float(settle_time))
                    self.watch_frame(self.capture_frame())
                    re_hits = self.ocr_in_roi(
                        NikkeROI.BATTLE_RESULT_AREA,
                        match=list(result_keywords),
                        name="battle_result_check",
                    )
                    if re_hits:
                        target_hit = re_hits[0]
                self.notify_pressed()
                self.click_box(target_hit)
                self._timed_sleep(0.5)
                self.notify_progress()
                return True, bool(defeat_hits)
            if defeat_hits:
                if settle_time > 0:
                    self._timed_sleep(float(settle_time))
                    self.watch_frame(self.capture_frame())
                self.notify_progress()
                return True, True

            if check_interrupts and self.has_ocr(
                NikkeROI.POPUP_CENTER_DIALOG,
                INTERRUPT_KEYWORDS,
                name="battle_interrupt_check",
            ):
                self._why = f"{label}：检测到断线/维护/登录异常弹窗"
                self.log_error(self._why)
                return False, False

            if auto_enable_battle and not auto_checked:
                auto_roi = (0.01, 0.02, 0.14, 0.12)
                if self.find_feature_in_roi("fighting_flag") is not None or (
                    self.is_box_colorful(auto_roi, thresh=0.10, frame=frame) is False
                ):
                    auto_checked = True
                    if self.is_box_colorful(auto_roi, thresh=0.10, frame=frame) is False:
                        self.notify_pressed()
                        self.click_relative((auto_roi[0] + auto_roi[2]) / 2.0, (auto_roi[1] + auto_roi[3]) / 2.0)
                        self._timed_sleep(0.4)

            loading = self.is_loading_screen(frame)
            if waiter.over(frame, self._now(), loading=loading):
                self._why = f"{label}：等待战斗结算超时"
                return False, bool(defeat_hits)
            self._timed_sleep(interval)

    def ensure_in_lobby(self) -> bool:
        """确保游戏稳定停留在国服主大厅界面，等待加载、清理弹窗并逐级返回。"""
        self._last_step_label = "返回游戏大厅"
        max_attempts = int(self.config.get("返回大厅最大重试次数", 8))
        loading_deadline = self._now() + LOADING_MAX_SECONDS

        for attempt in range(max_attempts):
            if self.in_lobby():
                self.notify_progress()
                return True

            frame = self.watch_frame(self.capture_frame())
            while (
                frame is not None
                and self.is_loading_screen(frame)
                and self._now() < loading_deadline
            ):
                self._timed_sleep(0.8)
                if self.in_lobby():
                    self.notify_progress()
                    return True
                frame = self.watch_frame(self.capture_frame())

            if self.handle_common_popups():
                continue

            if self._is_in_active_combat(frame):
                self._try_abort_combat()
                continue

            before = small_screen(frame)
            clicked = self.click_feature_or_ocr(
                "nav_home_btn",
                ["大厅", "主界面"],
                NikkeROI.TOP_LEFT_BACK,
                wait_after=0.6,
            )
            if not clicked:
                clicked = self.click_feature_or_ocr(
                    "nav_back_btn",
                    ["返回", "关闭"],
                    NikkeROI.TOP_LEFT_BACK,
                    wait_after=0.6,
                )
            if not clicked:
                clicked = self.click_ocr(
                    ["返回", "关闭"],
                    NikkeROI.BACK_HOME_BOTTOM_LEFT,
                    wait_after=0.6,
                    name="back_bottom_left",
                )
            if not clicked:
                if self.in_lobby():
                    self.notify_progress()
                    return True
                clicked = self.click_ocr(
                    ["大厅"],
                    NikkeROI.LOBBY_HOME_NAV_OCR,
                    wait_after=0.6,
                    name="lobby_home_nav",
                )
            if clicked:
                if self.in_lobby():
                    self.notify_progress()
                    return True
                if before is not None:
                    after = small_screen(self.capture_frame())
                    if after is not None and not screen_changed(before, after):
                        cur_frame = self.watch_frame(self.capture_frame())
                        if self.in_lobby(cur_frame):
                            self.notify_progress()
                            return True
                        if self._is_in_active_combat(cur_frame):
                            self._try_abort_combat()
                            continue
                        self.send_key("ESC")
                        self.notify_pressed()
                        self._timed_sleep(0.4)
                continue

            cur_frame = self.watch_frame(self.capture_frame())
            if self.in_lobby(cur_frame):
                self.notify_progress()
                return True
            if self._is_in_active_combat(cur_frame):
                self._try_abort_combat()
                continue

            self.log_info(f"第 {attempt + 1}/{max_attempts} 次尝试回到大厅...")
            problem_report.note_leaving_step(self, cur_frame if cur_frame is not None else frame)
            self.send_key("ESC")
            if self.in_lobby():
                self.notify_progress()
                return True
            self.click_relative(0.50, 0.90)
            self.notify_pressed()
            self._wait_step(0.6)

        if self.in_lobby():
            self.notify_progress()
            return True
        self._why = "未能返回游戏大厅"
        return False

    def back_to_lobby(self) -> bool:
        """语义别名：子任务结束后统一归位至大厅。"""
        return self.ensure_in_lobby()

    def verify_window_1080p_compatibility(
        self, client_width: int, client_height: int, dpi_scale_percent: int = 100
    ) -> bool:
        """在任务启动前记录 1080P/16:9 客户区校验结论。"""
        report = evaluate_client_geometry(client_width, client_height, dpi_scale_percent)
        if report.is_valid:
            self.log_info(f"窗口校验通过: {report.recommendation}")
            return True
        self.log_error(f"窗口校验异常: {report.recommendation}")
        return False

    def run_steps_with_recovery(self, steps: Iterable[tuple[str, Any]]) -> bool:
        """顺序执行子步骤并在卡死或异常时发送 ESC 并安全归位大厅。"""
        try:
            for step_name, fn in steps:
                self._last_step_label = step_name
                self.log_info(f"[{self.name}] 执行步骤: {step_name}")
                fn()
            return True
        except (TaskDisabledException, FinishedException):
            raise
        except FrozenScreen as exc:
            why = str(exc) or self._why or "画面卡死"
            self._why = why
            problem_report.note_stuck(self, why)
            self.log_error(f"[{self.name}] {why}")
            try:
                self.send_key("ESC")
            except Exception:
                pass
            self.back_to_lobby()
            return False
        except Exception as exc:
            self._why = str(exc) or type(exc).__name__
            problem_report.note_give_up(self, self._peek_latest_frame())
            self.log_error(f"[{self.name}] 执行失败: {exc}", exception=exc)
            self.back_to_lobby()
            return False


class BaseNikkeTriggerTask(_OkTriggerTask):
    """后台触发守护任务基类（用于断线重连与突发弹窗拦截）。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        _used_stub = False
        if _HAS_OK_TASK and not args and "executor" not in kwargs and "app" not in kwargs:
            args = (_StandaloneExecutorStub(), None)
            _used_stub = True
        super().__init__(*args, **kwargs)
        frame_recorder.install()
        if getattr(self, "config", None) is None:
            self.config = {}
        if _used_stub:
            if hasattr(self, "enable"):
                self.enable()
            else:
                self._enabled = True
        if getattr(self, "config", None) is None:
            self.config = {}
        if not hasattr(self, "config_description") or self.config_description is None:
            self.config_description = {}
        if not hasattr(self, "config_type") or self.config_type is None:
            self.config_type = {}
        if not hasattr(self, "info") or self.info is None:
            self.info = {}
        self._info_lock: threading.RLock = threading.RLock()
        self.nikke_scene: NikkeScene = NikkeScene()
        self.default_config.update({"OCR 匹配阈值": 0.78})
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def _is_real_ok_executor(self) -> bool:
        executor = getattr(self, "executor", None)
        if executor is None:
            return False
        mod = str(getattr(type(executor), "__module__", "") or "")
        return mod.startswith("ok.") and callable(getattr(executor, "ocr_lib", None))

    def info_snapshot(self) -> dict[str, Any]:
        with getattr(self, "_info_lock", _INFO_FALLBACK_LOCK):
            info = getattr(self, "info", None)
            return dict(info) if isinstance(info, dict) else {}

    def ocr(self, *args: Any, **kwargs: Any) -> Any:
        """委托父类执行 OCR，并在 `frame_recorder` 开启时记录守护巡检读数。"""
        return super().ocr(*args, **kwargs)

    def find_one(self, feature_name: str, *args: Any, **kwargs: Any) -> Any:
        """委托父类执行模板匹配，并在 `frame_recorder` 开启时记录守护巡检。"""
        return super().find_one(feature_name, *args, **kwargs)

    def click_box(self, box: Any, *args: Any, **kwargs: Any) -> Any:
        """委托父类执行框点击，并在 `frame_recorder` 开启时记录守护点击。"""
        return super().click_box(box, *args, **kwargs)
