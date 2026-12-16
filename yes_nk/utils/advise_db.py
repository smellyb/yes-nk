"""妮姬单人咨询问答库与 4 级容错匹配引擎（纯 stdlib，兼容国服/国际服措辞差异）。"""

from __future__ import annotations

from difflib import SequenceMatcher
import json
from pathlib import Path
import re
import sys
import threading
from typing import Any, Sequence

_NICKNAME_PLACEHOLDER = "{AccountData.NickName}"
_COLON_VARIANTS = ("：", ":")

_store_lock = threading.RLock()
_default_db: AdviseAnswerDB | None = None


def normalize_text(text: str) -> str:
    """去除全部标点符号、空白与下划线并统一小写，用于跨 OCR 噪声比对。"""
    return re.sub(r"[\W_]+", "", str(text or "")).casefold()


def matches_nickname_placeholder(candidate: str, template: str) -> bool:
    """匹配含 `{AccountData.NickName}` 玩家昵称占位符的咨询选项文本。"""
    if not candidate or _NICKNAME_PLACEHOLDER not in (template or ""):
        return False
    prefix, suffix = template.split(_NICKNAME_PLACEHOLDER, 1)
    pattern = re.escape(prefix.strip()) + r"(?P<nickname>.{1,40}?)" + re.escape(suffix.strip())
    match = re.fullmatch(pattern, candidate.strip(), flags=re.DOTALL)
    if match is not None and bool(match.group("nickname").strip()):
        return True

    norm_prefix = normalize_text(prefix)
    norm_suffix = normalize_text(suffix)
    if len(norm_prefix) + len(norm_suffix) < 4:
        return False
    norm_cand = normalize_text(candidate)
    norm_pat = re.escape(norm_prefix) + r"(?P<nickname>.{1,40}?)" + re.escape(norm_suffix)
    norm_match = re.fullmatch(norm_pat, norm_cand)
    return norm_match is not None and bool(norm_match.group("nickname").strip())


def _resolve_default_db_path() -> Path:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidates.append(Path(meipass) / "assets" / "data" / "advise_answers_zh.json")
        candidates.append(Path(sys.executable).resolve().parent / "assets" / "data" / "advise_answers_zh.json")
    candidates.append(Path(__file__).resolve().parent.parent.parent / "assets" / "data" / "advise_answers_zh.json")
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[-1]


def _text_similarity(option: str, expected: str) -> float:
    if not option or not expected:
        return 0.0
    if _NICKNAME_PLACEHOLDER in expected:
        return 1.0 if matches_nickname_placeholder(option, expected) else 0.0
    norm_opt = normalize_text(option)
    norm_exp = normalize_text(expected)
    if not norm_opt or not norm_exp:
        return 0.0
    if norm_opt == norm_exp:
        return 1.0
    return SequenceMatcher(None, norm_opt, norm_exp).ratio()


def _matches_exact_or_nick(option: str, expected_raw: str, expected_norm: str) -> bool:
    if _NICKNAME_PLACEHOLDER in expected_raw:
        return matches_nickname_placeholder(option, expected_raw)
    opt_norm = normalize_text(option)
    return bool(opt_norm and expected_norm and opt_norm == expected_norm)


class AdviseAnswerDB:
    """加载并查询简体中文妮姬咨询问答库，支持 4 级容错匹配。"""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path) if path is not None else _resolve_default_db_path()
        self._loaded = False
        self._lock = threading.RLock()
        self._raw_characters: dict[str, list[dict[str, Any]]] = {}
        self._by_norm: dict[str, list[dict[str, Any]]] = {}
        self._all_entries: list[dict[str, Any]] = []

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            self._loaded = True
            if not self.path.exists():
                return
            try:
                payload = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            chars = payload.get("characters") if isinstance(payload, dict) else None
            if not isinstance(chars, dict):
                return
            self._raw_characters = {}
            self._by_norm = {}
            self._all_entries = []
            for char_name, pairs in chars.items():
                if not isinstance(char_name, str) or not isinstance(pairs, list):
                    continue
                compiled_pairs: list[dict[str, Any]] = []
                for pair in pairs:
                    if not isinstance(pair, dict):
                        continue
                    goods = [str(g) for g in (pair.get("good") or []) if str(g).strip()]
                    bads = [str(b) for b in (pair.get("bad") or []) if str(b).strip()]
                    if not goods and not bads:
                        continue
                    entry = {
                        "good": tuple(goods),
                        "bad": tuple(bads),
                        "good_norm": tuple(normalize_text(g) for g in goods),
                        "bad_norm": tuple(normalize_text(b) for b in bads),
                    }
                    compiled_pairs.append(entry)
                    self._all_entries.append(entry)
                if compiled_pairs:
                    self._raw_characters[char_name] = compiled_pairs
                    norm_key = normalize_text(char_name)
                    if norm_key:
                        self._by_norm.setdefault(norm_key, []).extend(compiled_pairs)

    @property
    def character_count(self) -> int:
        self._ensure_loaded()
        return len(self._raw_characters)

    def lookup_character(self, character: str) -> list[dict[str, Any]]:
        """按角色名查找对话问答条目，支持去标点精确命中与无副标题子串匹配。"""
        self._ensure_loaded()
        key = normalize_text(character)
        if not key:
            return []
        if key in self._by_norm:
            return self._by_norm[key]

        # 处理国服/国际服译名带或不带副标题的情况（如 "拉毗：小红帽" vs "拉毗小红帽" / "拉毗"）
        base_raw = str(character or "")
        for sep in _COLON_VARIANTS:
            if sep in base_raw:
                base_raw = base_raw.split(sep, 1)[0]
                break
        base_key = normalize_text(base_raw)
        if base_key and base_key in self._by_norm:
            return self._by_norm[base_key]

        matched: list[dict[str, Any]] = []
        for norm_name, entries in self._by_norm.items():
            if len(key) >= 2 and (key in norm_name or norm_name in key):
                matched.extend(entries)
        if not matched and len(base_key) >= 2:
            for norm_name, entries in self._by_norm.items():
                if base_key in norm_name or norm_name in base_key:
                    matched.extend(entries)
        return matched

    def choose_best_option(
        self,
        character: str,
        options: Sequence[str],
    ) -> tuple[int | None, str]:
        """在给定选项列表中按 4 级容错策略选择最佳选项，返回 (索引, 匹配原因)。"""
        opt_list = [str(o or "").strip() for o in options]
        if len(opt_list) < 2 or not any(opt_list):
            return None, "insufficient_options"

        entries = self.lookup_character(character)
        if not entries:
            return None, "no_match"

        # Tier 1: 同行精准双命中（同一问答对的 good 和 bad 同时命中不同选项）
        for entry in entries:
            good_idx: int | None = None
            bad_idx: int | None = None
            for i, opt in enumerate(opt_list):
                if good_idx is None and any(
                    _matches_exact_or_nick(opt, g, gn)
                    for g, gn in zip(entry["good"], entry["good_norm"])
                ):
                    good_idx = i
                if bad_idx is None and any(
                    _matches_exact_or_nick(opt, b, bn)
                    for b, bn in zip(entry["bad"], entry["bad_norm"])
                ):
                    bad_idx = i
            if good_idx is not None and bad_idx is not None and good_idx != bad_idx:
                return good_idx, "exact_pair"

        # Tier 2: 错项排除法（识别出 bad 项且仅剩 1 个非 bad 选项）
        bad_indices: set[int] = set()
        for i, opt in enumerate(opt_list):
            if any(
                _matches_exact_or_nick(opt, b, bn)
                for entry in entries
                for b, bn in zip(entry["bad"], entry["bad_norm"])
            ):
                bad_indices.add(i)
        if bad_indices and len(opt_list) - len(bad_indices) == 1:
            remaining = next(i for i in range(len(opt_list)) if i not in bad_indices)
            return remaining, "bad_elimination"

        # Tier 3: 正向精确或昵称占位符命中
        for i, opt in enumerate(opt_list):
            if any(
                _matches_exact_or_nick(opt, g, gn)
                for entry in entries
                for g, gn in zip(entry["good"], entry["good_norm"])
            ):
                return i, "exact_good"

        # Tier 4: 模糊相似度打分 (score = max_good_sim - 0.5 * max_bad_sim)
        scores: list[tuple[float, int]] = []
        all_goods = [g for entry in entries for g in entry["good"]]
        all_bads = [b for entry in entries for b in entry["bad"]]
        for i, opt in enumerate(opt_list):
            max_good = max((_text_similarity(opt, g) for g in all_goods), default=0.0)
            max_bad = max((_text_similarity(opt, b) for b in all_bads), default=0.0)
            score = max_good - 0.5 * max_bad
            scores.append((score, i))
        scores.sort(key=lambda item: item[0], reverse=True)
        best_score, best_idx = scores[0]
        second_score = scores[1][0] if len(scores) > 1 else -1.0
        if best_score >= 0.45 and (best_score - second_score) >= 0.08:
            return best_idx, "fuzzy"

        return None, "no_match"


def default_advise_db() -> AdviseAnswerDB:
    """返回进程级共享的 AdviseAnswerDB 单例。"""
    global _default_db
    with _store_lock:
        if _default_db is None:
            _default_db = AdviseAnswerDB()
        return _default_db
