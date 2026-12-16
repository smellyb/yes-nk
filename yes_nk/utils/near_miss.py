"""记录差一点对上的 OCR 关键词检查（对齐 YES-BD2 utils/near_miss.py）。

当某项页面判定要求 N 个关键词但实际读到了 1..N-1 个（且差 <= NEAR_MISS_MAX_SHORT 个）时，
每次运行按 (检查名, 缺失词集合) 去重打印一次“差一点对上：...”，便于快速定位文案/阈值偏移。
"""

from __future__ import annotations

from typing import Callable, Iterable

NEAR_MISS_LABEL = "差一点对上"
NEAR_MISS_MAX_SHORT = 2
_TEXT_LIMIT = 160

_seen: set[tuple[str, tuple[str, ...]]] = set()


def is_near(matched: int, needed: int) -> bool:
    """至少命中 1 个，但距离所需数量差 1..NEAR_MISS_MAX_SHORT 个。"""
    return 0 < matched < needed and (needed - matched) <= NEAR_MISS_MAX_SHORT


def note(
    log: Callable[[str], object] | None,
    name: str,
    words: Iterable[str],
    text: str,
    matched: int,
    needed: int,
    found: Callable[[str, str], bool] | None = None,
) -> bool:
    """按 (name, missing) 去重记录一次 near miss；记录成功返回 True。"""
    if log is None or not is_near(matched, needed):
        return False
    full = str(text or "")
    matcher = found or (lambda word, read: word in read)
    word_list = [str(w) for w in words]
    missing = [word for word in word_list if not matcher(word, full)]
    key = (str(name), tuple(missing))
    if key in _seen:
        return False
    _seen.add(key)
    snippet = " ".join(full.split())[:_TEXT_LIMIT]
    try:
        log(
            f"{NEAR_MISS_LABEL}：{name} 读到 {matched}/{needed}，"
            f"缺「{'」「'.join(missing) or '-'}」；画面读到：{snippet or '-'}"
        )
    except Exception:
        return False
    return True


def reset() -> None:
    """清空本次运行的去重记录。"""
    _seen.clear()
