"""定时器与异步 UI 回调安全封装：拦截已销毁 QObject 的 RuntimeError 并避免日志刷屏。"""

from __future__ import annotations

from collections.abc import Callable
import functools
import logging
from typing import Any

logger = logging.getLogger(__name__)


def guarded(
    name: str,
    func: Callable[..., Any],
    on_gone: Callable[[], None] | None = None,
) -> Callable[..., Any]:
    """包装回调 ``func``，首次异常记录日志但不向 Qt 事件循环抛出；``RuntimeError`` 时调用 ``on_gone``。"""
    failed = {"logged": False}

    @functools.wraps(func)
    def run(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except RuntimeError as exc:
            if on_gone is not None:
                on_gone()
                return None
            _log_once(failed, name, exc)
        except Exception as exc:
            _log_once(failed, name, exc)
        return None

    return run


def _log_once(failed: dict[str, bool], name: str, exc: Exception) -> None:
    if not failed["logged"]:
        failed["logged"] = True
        logger.error("%s failed: %s", name, exc, exc_info=exc)
