"""运行期电源防休眠管理（对齐 YES-BD2 src/utils/keep_awake.py）。

- 本地运行中：保持系统与显示器常亮（DISPLAY）；
- 已暂停或空闲：归还系统电源策略（NONE）；
- 桌面分身运行中：仅阻止系统睡眠，允许玩家显示器息屏（SYSTEM）。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import ctypes
import logging

try:
    from ok import Logger

    logger = Logger.get_logger(__name__)
except Exception:  # pragma: no cover
    logger = logging.getLogger(__name__)

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

NONE = "none"
SYSTEM = "system"
DISPLAY = "display"

FLAGS = {
    NONE: ES_CONTINUOUS,
    SYSTEM: ES_CONTINUOUS | ES_SYSTEM_REQUIRED,
    DISPLAY: ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED,
}

_held = NONE


def level_for(running_here: bool, paused: bool, running_in_clone: bool) -> str:
    """根据当前运行与暂停状态计算目标防休眠级别。"""
    if running_here and not paused:
        return DISPLAY
    if running_in_clone:
        return SYSTEM
    return NONE


def _set_thread_state(flags: int) -> bool:
    try:
        kernel32 = ctypes.windll.kernel32
    except AttributeError:
        return False
    try:
        kernel32.SetThreadExecutionState(ctypes.c_uint(flags))
    except Exception as exc:
        logger.warning(f"keep awake: SetThreadExecutionState failed: {exc}")
        return False
    return True


def apply(level: str) -> bool:
    """在主窗口线程应用目标防休眠级别，仅状态变化时系统调用并返回 True。"""
    global _held
    if level == _held or level not in FLAGS:
        return False
    if not _set_thread_state(FLAGS[level]):
        return False
    logger.info(f"keep awake: {_held} -> {level}")
    _held = level
    return True


def held() -> str:
    return _held


def release_this_thread() -> None:
    """在任务线程退出时显式归还线程级常亮请求。"""
    _set_thread_state(ES_CONTINUOUS)


@contextmanager
def released_after(active: bool) -> Iterator[None]:
    """确保任务线程无论正常结束或异常中止都能归还电源请求。"""
    try:
        yield
    finally:
        if active:
            release_this_thread()
