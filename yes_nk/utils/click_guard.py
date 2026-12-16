"""点击死循环哨兵：检测连续重复点击同一目标或在两目标间来回乒乓点击。"""

from __future__ import annotations

from collections import deque

from yes_nk.utils.frozen_screen import FrozenScreen


class ClickLoopError(FrozenScreen):
    """连续重复点击或双目标乒乓点击触发的自愈中断异常（继承 FrozenScreen 以便 DailyTask 自动回大厅重试）。"""


class ClickLoopGuard:
    """追踪最近点击序列，防止未知弹窗/错位界面导致无限无效点击。"""

    def __init__(
        self,
        window: int = 15,
        max_same: int = 12,
        max_pair: int = 6,
        enabled: bool = True,
    ) -> None:
        self.window = max(2, int(window))
        self.max_same = max(2, int(max_same))
        self.max_pair = max(2, int(max_pair))
        self.enabled = bool(enabled)
        self._history: deque[str] = deque(maxlen=self.window)

    def reset(self) -> None:
        """画面产生有效推进或切换页面时清空点击历史。"""
        self._history.clear()

    def record(self, key: str) -> None:
        """记录一次点击标识；若触发单点或双点乒乓死循环上限则清空并抛出 ClickLoopError。"""
        if not self.enabled:
            return
        label = str(key or "").strip()
        if not label:
            return
        self._history.append(label)
        counts: dict[str, int] = {}
        for item in self._history:
            counts[item] = counts.get(item, 0) + 1
        ranked = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
        if ranked and ranked[0][1] >= self.max_same:
            top_key = ranked[0][0]
            self.reset()
            raise ClickLoopError(f"连续重复点击同一目标达到上限: {top_key}")
        if len(ranked) >= 2 and ranked[0][1] >= self.max_pair and ranked[1][1] >= self.max_pair:
            k1, k2 = ranked[0][0], ranked[1][0]
            self.reset()
            raise ClickLoopError(f"在两个目标间往返点击死循环: {k1} <-> {k2}")
