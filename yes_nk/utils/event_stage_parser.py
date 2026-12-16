"""活动关卡编号结构化解析与纵向重叠分片 OCR 工具（移植自 ok-nikke 序列共识识别）。"""

from __future__ import annotations

import re
from typing import Any, Callable, Sequence

from yes_nk.utils.ocr_scale import BAND_HEIGHT_STEP, map_crop_box_to_frame, quantize_band_height

ALLOWED_IDS: tuple[str, ...] = tuple(f"1-{i:02d}" for i in range(1, 17))

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_NOISE_WORDS = ("PART", "STORY", "EVENT", "STAGE", "CLEAR", "HARD", "NORMAL")
_COMBAT_POWER_F_RE = re.compile(r"\d[\d,]*\s*F\b", re.IGNORECASE)
_SEP_STAGE_RE = re.compile(r"^\s*(\d{1,2})\s*-\s*(\d{1,2})\s*$")
_CONFUSABLES_TRANS = str.maketrans(
    {
        "O": "0",
        "o": "0",
        "Q": "0",
        "I": "1",
        "l": "1",
        "|": "1",
        "!": "1",
        "i": "1",
        "B": "8",
        "=": "-",
        "~": "-",
        "_": "-",
        ".": "-",
        "—": "-",
        "–": "-",
    }
)


def normalize_stage_code(code: str, allowed_ids: Sequence[str] = ALLOWED_IDS) -> str | None:
    """将 `'1-6'` / `'1-06'` 等关卡字符串归一化为标准 `'1-XX'` 格式；越界返回 None。"""
    if not code:
        return None
    m = _SEP_STAGE_RE.match(str(code).strip().translate(_CONFUSABLES_TRANS))
    if not m:
        return None
    canon = f"{int(m.group(1))}-{int(m.group(2)):02d}"
    return canon if canon in set(allowed_ids) else None


def stage_id_candidates(raw_text: str, allowed_ids: Sequence[str] = ALLOWED_IDS) -> list[str]:
    """根据结构与易混字符规则提取活动关卡候选编号，前置过滤中文/战力F/计数斜杠等噪声。"""
    raw = str(raw_text or "").strip()
    if not raw:
        return []
    if _CJK_RE.search(raw):
        return []
    if "/" in raw:
        return []
    upper = raw.upper()
    if any(tok in upper for tok in _NOISE_WORDS):
        return []
    if _COMBAT_POWER_F_RE.search(upper):
        return []

    translated = raw.translate(_CONFUSABLES_TRANS)
    if sum(1 for ch in translated if ch.isdigit()) >= 4:
        return []

    allowed_set = set(allowed_ids)
    m_sep = _SEP_STAGE_RE.match(translated)
    if m_sep:
        canon = f"{int(m_sep.group(1))}-{int(m_sep.group(2)):02d}"
        return [canon] if canon in allowed_set else []

    if any(not (ch.isdigit() or ch.isspace() or ch == "-") for ch in translated):
        return []

    digits = "".join(ch for ch in translated if ch.isdigit())
    if len(digits) == 3 and digits[0] == "1":
        canon = f"1-{int(digits[1:]):02d}"
        return [canon] if canon in allowed_set else []

    if len(digits) == 2:
        cands: list[str] = []
        full = f"1-{int(digits):02d}"
        if full in allowed_set:
            cands.append(full)
        if digits[0] == "1":
            dropped = f"1-0{digits[1]}"
            if dropped in allowed_set and dropped not in cands:
                cands.append(dropped)
        return cands

    return []


def _hit_box_iou(a: Any, b: Any) -> float:
    ax1 = float(getattr(a, "x", 0.0) or 0.0)
    ay1 = float(getattr(a, "y", 0.0) or 0.0)
    aw = max(1.0, float(getattr(a, "width", 1.0) or 1.0))
    ah = max(1.0, float(getattr(a, "height", 1.0) or 1.0))
    bx1 = float(getattr(b, "x", 0.0) or 0.0)
    by1 = float(getattr(b, "y", 0.0) or 0.0)
    bw = max(1.0, float(getattr(b, "width", 1.0) or 1.0))
    bh = max(1.0, float(getattr(b, "height", 1.0) or 1.0))
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax1 + aw, bx1 + bw), min(ay1 + ah, by1 + bh)
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    inter = (ix2 - ix1) * (iy2 - iy1)
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0.0 else 0.0


def ocr_tiles(
    frame: Any,
    roi: tuple[float, float, float, float],
    ocr_fn: Callable[[Any], Sequence[Any]],
    *,
    tile_overlap_ratio: float = 0.20,
    band_step: int = BAND_HEIGHT_STEP,
    target_tile_height: int = 160,
) -> list[Any]:
    """将长列表 ROI 按纵向重叠切片并量化为 32px 倍数高度执行 OCR，最后还原整图坐标并去重。"""
    if frame is None or not hasattr(frame, "shape") or len(frame.shape) < 2:
        return []
    try:
        import numpy as np
    except Exception:
        return []

    fh, fw = int(frame.shape[0]), int(frame.shape[1])
    px1 = max(0, int(round(float(roi[0]) * fw)))
    py1 = max(0, int(round(float(roi[1]) * fh)))
    px2 = min(fw, int(round(float(roi[2]) * fw)))
    py2 = min(fh, int(round(float(roi[3]) * fh)))
    cw, ch = px2 - px1, py2 - py1
    if cw < 8 or ch < 8:
        return []

    crop = frame[py1:py2, px1:px2]
    step_h = max(1, int(band_step or BAND_HEIGHT_STEP))
    tile_h = min(ch, max(step_h, int(target_tile_height)))
    stride = max(step_h // 2, int(round(tile_h * max(0.2, 1.0 - float(tile_overlap_ratio)))))

    raw_mapped: list[Any] = []
    ty = 0
    while ty < ch:
        y_end = min(ch, ty + tile_h)
        slice_h = y_end - ty
        tile = crop[ty:y_end, 0:cw]
        q_h = quantize_band_height(slice_h, step_h)
        if q_h > slice_h:
            pad_shape = (q_h, cw) if tile.ndim == 2 else (q_h, cw, tile.shape[2])
            padded = np.zeros(pad_shape, dtype=tile.dtype)
            padded[:slice_h, :cw] = tile
            tile = padded
        for item in ocr_fn(tile) or ():
            mapped = map_crop_box_to_frame(item, px1, py1 + ty, 1.0)
            raw_mapped.append(mapped)
        if y_end >= ch:
            break
        ty += stride

    deduped: list[Any] = []
    for cand in raw_mapped:
        c_cy = float(getattr(cand, "y", 0.0) or 0.0) + float(getattr(cand, "height", 1.0) or 1.0) / 2.0
        c_cx = float(getattr(cand, "x", 0.0) or 0.0) + float(getattr(cand, "width", 1.0) or 1.0) / 2.0
        c_txt = str(getattr(cand, "name", cand) or "").strip()
        replaced = False
        for idx, prev in enumerate(deduped):
            p_cy = float(getattr(prev, "y", 0.0) or 0.0) + float(getattr(prev, "height", 1.0) or 1.0) / 2.0
            p_cx = float(getattr(prev, "x", 0.0) or 0.0) + float(getattr(prev, "width", 1.0) or 1.0) / 2.0
            p_txt = str(getattr(prev, "name", prev) or "").strip()
            same_pos = abs(c_cy - p_cy) <= 8.0 and abs(c_cx - p_cx) <= 16.0 and c_txt == p_txt
            if same_pos or _hit_box_iou(cand, prev) > 0.45:
                if float(getattr(cand, "confidence", 0.0) or 0.0) > float(getattr(prev, "confidence", 0.0) or 0.0):
                    deduped[idx] = cand
                replaced = True
                break
        if not replaced:
            deduped.append(cand)
    return deduped


def _center_y(hit: Any) -> float:
    y = float(getattr(hit, "y", 0.0) or 0.0)
    h = float(getattr(hit, "height", getattr(hit, "h", 1.0)) or 1.0)
    return y + h / 2.0


def _stage_num(code: str) -> int:
    return int(code.split("-")[1])


def _estimate_row_pitch(rows: list[tuple[Any, list[str], float, bool]]) -> float:
    pitches: list[float] = []
    for i in range(len(rows) - 1):
        _h1, c1, y1, _sep1 = rows[i]
        _h2, c2, y2, _sep2 = rows[i + 1]
        dy = y2 - y1
        if dy <= 12.0 or dy >= 320.0:
            continue
        if len(c1) == 1 and len(c2) == 1:
            step = _stage_num(c2[0]) - _stage_num(c1[0])
            if 1 <= step <= 4:
                pitches.append(dy / float(step))
    if pitches:
        pitches.sort()
        return pitches[len(pitches) // 2]

    all_dys = [rows[i + 1][2] - rows[i][2] for i in range(len(rows) - 1) if 12.0 < (rows[i + 1][2] - rows[i][2]) < 320.0]
    if all_dys:
        all_dys.sort()
        return min(220.0, max(24.0, all_dys[len(all_dys) // 2]))
    return 60.0


def parse_stage_rows(
    ocr_hits: Sequence[Any],
    allowed_ids: Sequence[str] = ALLOWED_IDS,
) -> list[tuple[str, Any]]:
    """按垂直行间距估计与序列共识解析有序活动关卡列表，消歧如 `'16'` -> `'1-06'`。"""
    raw_rows: list[tuple[Any, list[str], float, bool]] = []
    for hit in ocr_hits:
        txt = str(getattr(hit, "name", None) or getattr(hit, "text", None) or (hit if isinstance(hit, str) else ""))
        cands = stage_id_candidates(txt, allowed_ids=allowed_ids)
        if not cands:
            continue
        has_sep = bool(_SEP_STAGE_RE.match(txt.strip().translate(_CONFUSABLES_TRANS)))
        raw_rows.append((hit, cands, _center_y(hit), has_sep))

    if not raw_rows:
        return []

    raw_rows.sort(key=lambda item: (item[2], float(getattr(item[0], "x", 0.0) or 0.0)))
    pitch = _estimate_row_pitch(raw_rows)

    n = len(raw_rows)
    dp_scores: list[list[float]] = []
    back_ptrs: list[list[int]] = []

    for i, (_hit, cands, _cy, has_sep) in enumerate(raw_rows):
        row_scores: list[float] = []
        row_ptrs: list[int] = []
        for j, cand in enumerate(cands):
            unary = 1.5 if has_sep else (0.05 if j == 0 else 0.0)
            if i == 0:
                row_scores.append(unary)
                row_ptrs.append(-1)
                continue

            best_val = -1e9
            best_prev = 0
            dy = raw_rows[i][2] - raw_rows[i - 1][2]
            c_num = _stage_num(cand)
            expected_step = max(1, round(dy / pitch)) if dy > 0.4 * pitch else 0

            for k, prev_cand in enumerate(raw_rows[i - 1][1]):
                p_num = _stage_num(prev_cand)
                diff = c_num - p_num
                if dy <= 0.4 * pitch:
                    trans = 2.0 if diff == 0 else (-2.0 if diff < 0 else 0.0)
                else:
                    if diff == expected_step:
                        trans = 12.0
                    elif 1 <= diff <= expected_step + 2:
                        trans = 6.0 - 2.0 * abs(diff - expected_step)
                    elif diff > expected_step + 2:
                        trans = 1.0 - 0.5 * (diff - expected_step)
                    else:
                        trans = -12.0
                score = dp_scores[i - 1][k] + trans + unary
                if score > best_val:
                    best_val = score
                    best_prev = k
            row_scores.append(best_val)
            row_ptrs.append(best_prev)
        dp_scores.append(row_scores)
        back_ptrs.append(row_ptrs)

    last_idx = max(range(len(raw_rows[-1][1])), key=lambda j: dp_scores[-1][j])
    chosen_codes: list[str] = [""] * n
    cur_j = last_idx
    for i in range(n - 1, -1, -1):
        chosen_codes[i] = raw_rows[i][1][cur_j]
        cur_j = back_ptrs[i][cur_j]

    seen_codes: set[str] = set()
    resolved: list[tuple[str, Any]] = []
    for i, code in enumerate(chosen_codes):
        if code in seen_codes:
            continue
        seen_codes.add(code)
        resolved.append((code, raw_rows[i][0]))
    return resolved
