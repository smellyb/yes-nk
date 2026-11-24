"""通用 Next 转移与按序补救状态机（对齐 YES-BD2 src/utils/press_next.py）。

按序应对每次页面跳转点击后的多种可能画面：
1. 命中目标页 (`goal=True`) -> 立即返回成功；
2. 遇到遮挡弹窗 (`then` 非空) -> 自动处理并刷新计时重看；
3. 遇到加载画面 (`loading=True`) -> 延后等待上限至 LOADING_MAX_SECONDS；
4. 仍停留在原画面 (`before=True`) 且 `harmless=True` -> 依次尝试「补按 -> 快捷键 -> 固定位置」；
5. 危险操作 (`harmless=False`) 绝不补按。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from time import monotonic
from typing import Any, Callable, Sequence

from yes_nk.utils.press_confirm import (
    CONFIRM_TIMEOUT_SECONDS,
    POLL_SECONDS,
    RETRY_AFTER_SECONDS,
)
from yes_nk.utils.wait_limits import LOADING_MAX_SECONDS

HANDLE_LIMIT = 2
NOTHING_LISTED = "认不出的画面"


@dataclass(frozen=True)
class Next:
    """点击后可能出现的下一个画面规则。"""

    name: str
    seen: Callable[[Any], object]
    goal: bool = False
    then: Callable[[Any], object] | None = None
    before: bool = False
    loading: bool = False


@dataclass(frozen=True)
class NextOutcome:
    reached: bool
    screen: str
    remedy: str = ""

    def __bool__(self) -> bool:
        return self.reached


def per_frame(read: Callable[[Any], object]) -> Callable[[Any], object]:
    """同一帧内多条 Next 规则共享同一次识别结果，避免重复 OCR/模板匹配。"""
    last: dict[str, object] = {}

    def cached(frame: Any) -> object:
        if frame is None or last.get("frame") is not frame:
            last["frame"] = frame
            last["value"] = read(frame)
        return last["value"]

    return cached


def press_next(
    label: str,
    press: Callable[[], object],
    nexts: Sequence[Next],
    *,
    capture: Callable[[], Any],
    sleep: Callable[[float], object],
    log: Callable[[str], object],
    key: tuple[str, Callable[[], object]] | None = None,
    fixed: Callable[[], object] | None = None,
    harmless: bool = True,
    timeout: float = CONFIRM_TIMEOUT_SECONDS,
    retry_after: float = RETRY_AFTER_SECONDS,
    poll: float = POLL_SECONDS,
    clock: Callable[[], float] = monotonic,
) -> NextOutcome:
    """执行一次按压并跟随 Next 规则完成状态确认与按序补救。"""
    if not any(item.goal for item in nexts):
        raise ValueError(f"{label}: no goal screen listed")
    handled: Counter[str] = Counter()

    def look() -> tuple[bool, str]:
        return _look(label, nexts, capture, timeout, sleep, log, poll, clock, handled)

    press()
    reached, last = look()
    if reached:
        return NextOutcome(True, last)

    remedies: list[tuple[str, Callable[[], object]]] = []
    if harmless:
        remedies.append(("补按", press))
        if key is not None:
            remedies.append((f"快捷键 {key[0]}", key[1]))
        if fixed is not None:
            remedies.append(("固定位置", fixed))

    goals = "、".join(item.name for item in nexts if item.goal)
    before = {item.name for item in nexts if item.before}
    for remedy, act in remedies:
        if last not in before:
            break
        if remedy == "补按":
            sleep(retry_after)
            reached, last = look()
            if reached:
                return NextOutcome(True, last)
            if last not in before:
                break
        log(f"{label}：按了没看到{goals}（还是{last}），改用{remedy}。")
        act()
        reached, last = look()
        if reached:
            return NextOutcome(True, last, remedy)

    log(f"{label}：没看到{goals}，最后看到的是{last}。")
    return NextOutcome(False, last)


def _look(
    label: str,
    nexts: Sequence[Next],
    capture: Callable[[], Any],
    timeout: float,
    sleep: Callable[[float], object],
    log: Callable[[str], object],
    poll: float,
    clock: Callable[[], float],
    handled: Counter[str],
) -> tuple[bool, str]:
    started = clock()
    end_at = started + max(0.0, float(timeout))
    loading_cap: float | None = None
    last = NOTHING_LISTED
    while True:
        frame = capture()
        seen = next((item for item in nexts if item.seen(frame)), None)
        if seen is not None:
            last = seen.name
            if seen.goal:
                return True, last
            if seen.then is not None and handled[seen.name] < HANDLE_LIMIT:
                handled[seen.name] += 1
                log(f"{label}：看到{seen.name}，先处理再看。")
                seen.then(frame)
                end_at = max(end_at, clock() + max(0.0, float(timeout)))
                continue
            if seen.loading:
                if loading_cap is None:
                    loading_cap = clock() + LOADING_MAX_SECONDS
                end_at = max(end_at, min(loading_cap, clock() + max(0.0, float(timeout))))
        if clock() >= end_at:
            return False, last
        sleep(poll)
