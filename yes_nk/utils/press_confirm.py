"""按后确认原语（对齐 YES-BD2 src/utils/press_confirm.py）。

核心流程：
1. 执行 press() 并立即轮询 confirmed()（保证至少查看 1 次，即使 timeout=0）；
2. 若未确认且 still_before() 仍为原画面，等待 retry_after 后先复看一次再安全补按（仅 retries>0）；
3. 消费/抽卡/战斗等不可重入动作必须传入 retries=0，杜绝重复扣费。
"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import Callable, TypeVar

RETRY_AFTER_SECONDS = 1.5
CONFIRM_TIMEOUT_SECONDS = 3.0
POLL_SECONDS = 0.25
SLOW_PC_GRACE_SECONDS = 5.0

T = TypeVar("T")


def wait_for(
    check: Callable[[], T],
    timeout: float,
    *,
    sleep: Callable[[float], object],
    poll: float = POLL_SECONDS,
    clock: Callable[[], float] = monotonic,
) -> T | None:
    """在 ``timeout`` 秒内等待 ``check()`` 首次返回真值，否则返回 None。"""
    end_at = clock() + max(0.0, float(timeout))
    while True:
        result = check()
        if result:
            return result
        if clock() >= end_at:
            return None
        sleep(poll)


@dataclass(frozen=True)
class PressOutcome:
    confirmed: bool
    presses: int
    # confirmed | confirmed-after-retry | late | moved-on | not-confirmed
    reason: str

    def __bool__(self) -> bool:
        return self.confirmed


def press_and_confirm(
    label: str,
    press: Callable[[], object],
    confirmed: Callable[[], object],
    *,
    sleep: Callable[[float], object],
    log: Callable[[str], object],
    still_before: Callable[[], object] | None = None,
    timeout: float = CONFIRM_TIMEOUT_SECONDS,
    retry_after: float = RETRY_AFTER_SECONDS,
    retries: int = 1,
    poll: float = POLL_SECONDS,
    clock: Callable[[], float] = monotonic,
) -> PressOutcome:
    """点击并等待屏幕确认；仅当仍停留在原画面且允许重试时才安全补按一次。"""
    presses = 0
    for attempt in range(max(0, retries) + 1):
        if attempt:
            if still_before is None:
                break
            log(f"{label}：按了没看到结果，{retry_after:g}秒后补按一次。")
            sleep(retry_after)
            if confirmed():
                return PressOutcome(True, presses, "late")
            if not still_before():
                log(f"{label}：画面已经不是按之前的样子，不再补按（未确认）。")
                return PressOutcome(False, presses, "moved-on")
        press()
        presses += 1
        if wait_for(confirmed, timeout, sleep=sleep, poll=poll, clock=clock):
            reason = "confirmed" if presses == 1 else "confirmed-after-retry"
            return PressOutcome(True, presses, reason)
    log(f"{label}：按了{presses}次都没看到结果（未确认）。")
    return PressOutcome(False, presses, "not-confirmed")
