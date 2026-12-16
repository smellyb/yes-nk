"""大型限时活动关卡刷取、签到任务、活动商店兑换与挑战关卡任务（闭环状态机版）。

对齐 MaaNikke v2.4.2 流水线：
- task/limitedevent/GoddessFall.json
- task/limitedevent/LiecauseRecoil.json
- task/example/limitedevent.json
- agent/custom/reco/stagenum.py (StageNum / StageMatch / StagePre)
- agent/custom/reco/my_reco.py (RotatedOCR)
"""

from __future__ import annotations

import math
import re
from typing import Any, Sequence

from yes_nk.scene.NikkeScene import NikkeROI, NormalizedBox
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask, _make_box
from yes_nk.utils.event_stage_parser import normalize_stage_code, ocr_tiles, parse_stage_rows

try:
    import numpy as np
except Exception:  # pragma: no cover - 无 numpy 环境降级
    np = None  # type: ignore[assignment]

try:
    from PIL import Image as _PILImage
    from PIL import ImageFilter as _PILImageFilter
except Exception:  # pragma: no cover - 无 Pillow 环境降级
    _PILImage = None  # type: ignore[assignment]
    _PILImageFilter = None  # type: ignore[assignment]


def _norm_box(x: int, y: int, w: int, h: int) -> NormalizedBox:
    """将 1280x720 基准 [x, y, w, h] 转换为归一化 (x1, y1, x2, y2)。"""
    return (x / 1280.0, y / 720.0, (x + w) / 1280.0, (y + h) / 720.0)


def _box_center(box: NormalizedBox) -> tuple[float, float]:
    """返回归一化 ROI 的中心点 (cx, cy)。"""
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)


# --- 大型活动 (GoddessFall / LiecauseRecoil / limitedevent, 1280x720 归一化) ---
EVENT_GODDESSFALL_INTO_ROI: NormalizedBox = _norm_box(762, 426, 289, 243)
EVENT_EXCHANGE_BTN_ROI: NormalizedBox = _norm_box(774, 553, 247, 121)
EVENT_INTRO_SKIP_ROI: NormalizedBox = _norm_box(1178, 4, 98, 49)
EVENT_INTRO_TOUCH_ROI: NormalizedBox = _norm_box(477, 508, 324, 208)
EVENT_HOME_HEADER_ROI: NormalizedBox = _norm_box(0, 6, 102, 39)
EVENT_TOP_LEFT_ROI: NormalizedBox = _norm_box(0, 0, 90, 200)
_EVENT_3D_MAP_ROI: NormalizedBox = (0.10, 0.05, 0.94, 0.88)

# Sub-flow 1: 签到 & 活动任务
EVENT_QIANDAO_BTN_ROI: NormalizedBox = _norm_box(716, 510, 141, 129)
EVENT_QIANDAO_CLAIM_ROI: NormalizedBox = _norm_box(280, 9, 730, 706)
EVENT_QIANDAO_CONFIRM_ROI: NormalizedBox = _norm_box(406, 339, 503, 365)
EVENT_MISSION_ICON_ROI: NormalizedBox = _norm_box(1181, 89, 98, 128)
EVENT_MISSION_OCR_ROI: NormalizedBox = _norm_box(1191, 112, 86, 168)
EVENT_MISSION_CLAIM_ROI: NormalizedBox = _norm_box(451, 589, 377, 93)
EVENT_MISSION_PAGE_ROI: NormalizedBox = _norm_box(450, 30, 376, 576)
EVENT_MISSION_REWARD_POPUP_ROI: NormalizedBox = _norm_box(466, 307, 347, 330)
EVENT_MISSION_EXIT_POS_ROI: NormalizedBox = _norm_box(983, 515, 128, 78)

# Sub-flow 2: 剧情活动 & 关卡刷取
EVENT_STORY1_ENTRY_ROI: NormalizedBox = _norm_box(487, 526, 59, 16)
EVENT_STORY2_ENTRY_ROI: NormalizedBox = _norm_box(485, 558, 70, 12)
EVENT_STORY_LOCKED_ROI: NormalizedBox = _norm_box(361, 233, 596, 247)
EVENT_ENTER_BTN_ROI: NormalizedBox = _norm_box(356, 28, 577, 671)
EVENT_HELP_MODAL_ROI: NormalizedBox = _norm_box(439, 54, 406, 626)
EVENT_HELP_CLOSE_ROI: NormalizedBox = _norm_box(39, 670, 37, 20)
EVENT_REMAINING_TIME_ROI: NormalizedBox = _norm_box(263, 6, 741, 693)
EVENT_HARD_BTN_ROI: NormalizedBox = _norm_box(636, 606, 222, 113)
EVENT_HARD_DOT_ROI: NormalizedBox = _norm_box(776, 672, 8, 8)
EVENT_TICKET_ROTATED_ROI: NormalizedBox = _norm_box(398, 3, 517, 715)
EVENT_ACCESS_DENIED_ROI: NormalizedBox = _norm_box(404, 128, 479, 566)
EVENT_STAGE_TEMPLATE_ROI: NormalizedBox = _norm_box(382, 20, 511, 696)
EVENT_STAGE_LIST_ROI: NormalizedBox = _norm_box(361, 134, 566, 530)
EVENT_STAGE_SWIPE_START_ROI: NormalizedBox = _norm_box(528, 552, 235, 21)
EVENT_STAGE_SWIPE_END_ROI: NormalizedBox = _norm_box(552, 282, 198, 11)
EVENT_STAGE_PREP_ROI: NormalizedBox = _norm_box(626, 583, 263, 135)
EVENT_QUICK_FIGHT_BTN_ROI: NormalizedBox = _norm_box(649, 574, 221, 87)
EVENT_FIRST_CLEAR_TIP_ROI: NormalizedBox = _norm_box(379, 269, 550, 227)
EVENT_QUICK_MAX_ROI: NormalizedBox = _norm_box(479, 454, 325, 70)
EVENT_QUICK_START_ROI: NormalizedBox = _norm_box(479, 525, 323, 59)
EVENT_QUICK_CONFIRM_ROI: NormalizedBox = _norm_box(538, 590, 207, 89)
EVENT_INTO_FIGHT_ROI: NormalizedBox = _norm_box(404, 594, 466, 111)
EVENT_NOTEAM_POPUP_ROI: NormalizedBox = _norm_box(436, 290, 444, 165)
EVENT_NOTEAM_SAVE_ROI: NormalizedBox = _norm_box(999, 612, 280, 104)
EVENT_NOTEAM_ADD_SLOTS: tuple[NormalizedBox, ...] = (
    _norm_box(65, 415, 27, 40),
    _norm_box(155, 404, 35, 54),
    _norm_box(260, 403, 25, 65),
    _norm_box(1186, 414, 29, 51),
    _norm_box(1083, 403, 38, 75),
)
EVENT_NO_CHANCE_ROI: NormalizedBox = _norm_box(420, 284, 406, 162)
EVENT_BATTLE_SKIP_ROI: NormalizedBox = _norm_box(1150, 0, 128, 120)
EVENT_BATTLE_FINISH_ROI: NormalizedBox = _norm_box(526, 528, 238, 168)
EVENT_NEXT_STAGE_ROI: NormalizedBox = _norm_box(1069, 604, 208, 108)
EVENT_NEXT_ZONE_ROI: NormalizedBox = _norm_box(374, 193, 543, 260)

# Sub-flow 3: 活动商店兑换
EVENT_SHOP_ENTRY_ROI: NormalizedBox = _norm_box(406, 463, 479, 225)
EVENT_SHOP_BACK_ROI: NormalizedBox = _norm_box(24, 672, 46, 14)
EVENT_SHOP_DIALOG_ROI: NormalizedBox = _norm_box(455, 90, 366, 303)
EVENT_SHOP_MAX_ROI: NormalizedBox = _norm_box(765, 436, 26, 15)
EVENT_SHOP_BUY_ROI: NormalizedBox = _norm_box(598, 539, 228, 123)
EVENT_SHOP_NO_COIN_ROI: NormalizedBox = _norm_box(458, 268, 355, 152)
EVENT_SHOP_CLAIM_REWARD_ROI: NormalizedBox = _norm_box(440, 209, 401, 358)

# Sub-flow 4: 挑战关卡 CHALLENGE STAGE
EVENT_CHALLENGE_ENTRY_ROI: NormalizedBox = _norm_box(406, 463, 479, 225)
EVENT_CHALLENGE_STAGE_ROI: NormalizedBox = _norm_box(399, 168, 474, 538)
EVENT_CHALLENGE_FIGHT_ROI: NormalizedBox = _norm_box(623, 579, 243, 140)
EVENT_CHALLENGE_FINISH_ROI: NormalizedBox = _norm_box(382, 445, 534, 262)

# =====================================================================
# 移植自 MaaNikke stagenum.py 的纯 Python 关卡号归一化匹配引擎
# =====================================================================
_STAGE_RE = re.compile(r"(\d{1,2})\s*[-—–_./,·:：' ]+\s*(\d{1,2})")
_CONFUSE_AS_ONE = str.maketrans(
    {"I": "1", "l": "1", "|": "1", "!": "1", "i": "1", "H": "1"}
)
_LOOSE_SEP = "-—–_./,·:：'"


def parse_stage(text: str) -> tuple[int, int] | None:
    """从文本提取关卡号整数对；"1-01" -> (1, 1)，无分隔符纯数字 -> None。"""
    if not text:
        return None
    m = _STAGE_RE.search(text)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def stages_equal(candidate: str, expected: str) -> bool:
    """严格归一化比较两个关卡号（"1-01" 与 "1-1" 互通）。"""
    a, b = parse_stage(candidate), parse_stage(expected)
    return a is not None and b is not None and a == b


def _digits(text: str) -> str:
    return "".join(ch for ch in text if ch.isdigit())


def stages_equal_loose(candidate: str, expected: str) -> bool:
    """宽松关卡号匹配（对齐 MaaNikke stagenum.py 错配防护规则）。"""
    if not candidate:
        return False
    mapped = candidate.translate(_CONFUSE_AS_ONE)
    if any(not (ch.isdigit() or ch.isspace() or ch in _LOOSE_SEP) for ch in mapped):
        return False

    m_stage = parse_stage(mapped)
    if m_stage is not None:
        e_stage = parse_stage(expected)
        return e_stage is not None and m_stage == e_stage

    a, b = _digits(mapped), _digits(expected)
    if a and b and len(a) >= 3 and a == b:
        return True

    tail = parse_stage(expected)
    if not a or tail is None:
        return False
    if any(ch in _LOOSE_SEP for ch in mapped):
        return int(a) == tail[1]
    s = mapped.strip()
    if s.isdigit() and len(s) >= 2:
        return int(s) == tail[1]
    return False


def _hit_text(hit: Any) -> str:
    if isinstance(hit, str):
        return hit
    return str(getattr(hit, "name", None) or getattr(hit, "text", "") or "")


def _hit_xywh(hit: Any) -> tuple[int, int, int, int]:
    x = int(getattr(hit, "x", 0) or 0)
    y = int(getattr(hit, "y", 0) or 0)
    w = int(getattr(hit, "width", getattr(hit, "w", 1)) or 1)
    h = int(getattr(hit, "height", getattr(hit, "h", 1)) or 1)
    return (x, y, w, h)


def _near_anchor(box: tuple[int, int, int, int], anchor_boxes: Sequence[tuple[int, int, int, int]], max_dist: int) -> bool:
    bx, by, bw, bh = box
    for ax, ay, aw, ah in anchor_boxes:
        if by < ay + ah and ay < by + bh:
            if max(0, max(ax - (bx + bw), bx - (ax + aw))) <= max_dist:
                return True
        elif bx < ax + aw and ax < bx + bw:
            if max(0, max(ay - (by + bh), by - (ay + ah))) <= max_dist:
                return True
    return False


def match_stage_code(
    candidate: str,
    expected: str,
    *,
    anchor_fields_lower: Sequence[str] = (),
) -> str | None:
    """对单条 OCR 文本按严格 -> 宽松 -> 锚点尾段/单H 顺序匹配关卡号。"""
    if stages_equal(candidate, expected):
        return "严格"
    if stages_equal_loose(candidate, expected):
        return "宽松"
    expected_stage = parse_stage(expected)
    if anchor_fields_lower and expected_stage is not None:
        low = (candidate or "").lower()
        if any(f in low for f in anchor_fields_lower):
            groups = re.findall(r"\d+", candidate or "")
            if groups and int(groups[-1]) == expected_stage[1]:
                return "锚点尾段"
        if expected_stage == (1, 1) and (candidate or "").strip().translate(_CONFUSE_AS_ONE) == "1":
            return "锚点单H"
    return None


def find_stage_hit_in_ocr_results(
    ocr_results: Sequence[Any],
    expected_stages: Sequence[str],
    *,
    anchor_fields: Sequence[str] = (
        "CLEAR",
        "LEAR",
        "CLEA",
        "EVENT",
        "VENT",
        "EVEN",
        "Stage",
        "stage",
    ),
    max_dist: int = 300,
) -> tuple[str, Any] | None:
    """在 OCR 结果列表中按优先顺序查找最匹配的关卡号命中项。"""
    if not ocr_results:
        return None
    ordered = sorted(ocr_results, key=lambda h: (_hit_xywh(h)[1], _hit_xywh(h)[0]))
    low_anchors = [a.lower() for a in anchor_fields if a]
    anchor_boxes = [
        _hit_xywh(h)
        for h in ordered
        if any(a in _hit_text(h).lower() for a in low_anchors)
    ]
    candidates = (
        [h for h in ordered if _near_anchor(_hit_xywh(h), anchor_boxes, max_dist)]
        if anchor_boxes
        else list(ordered)
    )
    active_anchors = low_anchors if anchor_boxes else ()

    for expected in expected_stages:
        if parse_stage(expected) is None:
            continue
        for hit in candidates:
            if match_stage_code(_hit_text(hit), expected, anchor_fields_lower=active_anchors):
                return (expected, hit)
    return None


# =====================================================================
# 移植自 MaaNikke my_reco.py 的纯 Python RotatedOCR 增强识别器
# =====================================================================
def _build_rotation_angles(angle_step: int = 3, angle_range: int = 45) -> list[float]:
    step = max(1, int(angle_step))
    rng = max(0, int(angle_range))
    angles: list[float] = [0.0]
    for i in range(1, rng // step + 1):
        deg = float(i * step)
        angles.append(deg)
        angles.append(-deg)
    if rng > 0 and rng % step != 0:
        angles.append(float(rng))
        angles.append(float(-rng))
    return angles


def rotate_crop(img: Any, angle: float) -> Any:
    """围绕中心旋转图像并自动扩边（无 PIL/numpy 时安全返回 None）。"""
    if img is None or _PILImage is None or np is None:
        return None
    mode = "L" if getattr(img, "ndim", 3) == 2 else "RGB"
    pil = _PILImage.fromarray(img, mode=mode)
    rotated = pil.rotate(angle, expand=True, fillcolor=0 if mode == "L" else (0, 0, 0))
    return np.array(rotated)


def enhance_crop(img: Any, scale: int = 2, sharpen_strength: float = 1.0) -> Any:
    """LANCZOS 上采样 + Unsharp Mask 锐化（无 PIL/numpy 时返回原图）。"""
    if img is None or _PILImage is None or np is None:
        return img
    pil = _PILImage.fromarray(img)
    if scale > 1:
        pil = pil.resize((pil.width * scale, pil.height * scale), _PILImage.Resampling.LANCZOS)
    if sharpen_strength > 0 and _PILImageFilter is not None:
        blurred = pil.filter(_PILImageFilter.GaussianBlur(radius=2))
        orig_arr = np.array(pil, dtype=np.float32)
        blur_arr = np.array(blurred, dtype=np.float32)
        sharpened = orig_arr + float(sharpen_strength) * (orig_arr - blur_arr)
        return np.clip(sharpened, 0, 255).astype(np.uint8)
    return np.array(pil)


def _map_rotated_box(
    ocr_hit: Any,
    angle: float,
    crop_size: tuple[int, int],
    roi_offset: tuple[int, int],
    scale: int,
) -> Any:
    crop_w, crop_h = crop_size
    roi_x, roi_y = roi_offset
    bx, by, bw, bh = _hit_xywh(ocr_hit)
    rx = bx / float(scale)
    ry = by / float(scale)
    rw = bw / float(scale)
    rh = bh / float(scale)
    rcx = rx + rw / 2.0
    rcy = ry + rh / 2.0

    if angle == 0.0:
        ox = rcx + roi_x - rw / 2.0
        oy = rcy + roi_y - rh / 2.0
    else:
        abs_rad = math.radians(abs(angle))
        cos_a = abs(math.cos(abs_rad))
        sin_a = abs(math.sin(abs_rad))
        rot_w = int(crop_h * sin_a + crop_w * cos_a)
        rot_h = int(crop_h * cos_a + crop_w * sin_a)
        dx = rcx - rot_w / 2.0
        dy = rcy - rot_h / 2.0
        rad = math.radians(angle)
        cx_crop = dx * math.cos(rad) - dy * math.sin(rad) + crop_w / 2.0
        cy_crop = dx * math.sin(rad) + dy * math.cos(rad) + crop_h / 2.0
        ox = cx_crop + roi_x - rw / 2.0
        oy = cy_crop + roi_y - rh / 2.0

    return _make_box(
        max(0, int(round(ox))),
        max(0, int(round(oy))),
        max(1, int(round(rw))),
        max(1, int(round(rh))),
        float(getattr(ocr_hit, "confidence", 1.0) or 1.0),
        _hit_text(ocr_hit),
    )


def detect_rotated_ocr(
    task: BaseNikkeTask,
    roi: NormalizedBox,
    expected: str | Sequence[str],
    *,
    frame: Any = None,
    angle_step: int = 3,
    angle_range: int = 45,
    scale_factor: int = 2,
    sharpen_strength: float = 1.0,
    threshold: float = 0.3,
) -> Any | None:
    """在实帧上执行多角度旋转增强 OCR；无实帧或无 PIL/numpy 时安全降级。"""
    patterns = [expected] if isinstance(expected, str) else list(expected)
    target_frame = frame if frame is not None else task.capture_frame()
    shape = getattr(target_frame, "shape", None)
    if (
        target_frame is None
        or shape is None
        or len(shape) < 2
        or np is None
        or _PILImage is None
    ):
        return None

    img_h, img_w = int(shape[0]), int(shape[1])
    x1 = max(0, min(img_w, int(round(roi[0] * img_w))))
    y1 = max(0, min(img_h, int(round(roi[1] * img_h))))
    x2 = max(0, min(img_w, int(round(roi[2] * img_w))))
    y2 = max(0, min(img_h, int(round(roi[3] * img_h))))
    cw, ch = x2 - x1, y2 - y1
    if cw <= 0 or ch <= 0:
        return None

    crop = target_frame[y1:y2, x1:x2]
    for deg in _build_rotation_angles(angle_step=angle_step, angle_range=angle_range):
        rotated = crop if deg == 0.0 else rotate_crop(crop, deg)
        if rotated is None:
            continue
        enhanced = enhance_crop(rotated, scale=scale_factor, sharpen_strength=sharpen_strength)
        try:
            hits = task.ocr(
                x=0,
                y=0,
                to_x=1,
                to_y=1,
                frame=enhanced,
                match=patterns,
                threshold=threshold,
                name="rotated_ocr",
            ) or []
        except TypeError:
            hits = task.ocr_in_roi(roi, match=patterns, name="rotated_ocr")
            return hits[0] if hits else None
        if hits:
            return _map_rotated_box(hits[0], deg, (cw, ch), (x1, y1), max(1, scale_factor))
    return None


class EventStoryTask(BaseNikkeTask):
    """大型限时活动全流程任务（GoddessFall / LiecauseRecoil / 通用剧情活动）。"""

    frozen_retry = False

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.name = "大型活动刷取与签到"
        self.description = (
            "进入当前大型限时活动（支持 GoddessFall 等活动皮肤），领取签到与活动任务，"
            "自动首通推图与扫荡目标关卡，并可按配置兑换活动商店道具及挑战 CHALLENGE 关卡。"
        )
        self.default_config.update(
            {
                "目标关卡编号": "1-11",
                "每日重复刷取次数": 5,
                "优先使用快速战斗": True,
                "顺带领取活动任务与签到": True,
                "优先挑战困难模式": True,
                "兑换活动商店道具": True,
                "商店兑换高级招募券": True,
                "商店兑换普通招募券": True,
                "商店兑换红球箱(2H)": True,
                "商店兑换红球": True,
                "商店兑换信用点": False,
                "挑战活动CHALLENGE关卡": True,
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def _other_claim_all_panel_present(self) -> bool:
        """避免将活动任务弹窗底部的“全部领取”误判成登录奖励宣传页关闭。"""
        return self.has_ocr(
            EVENT_MISSION_PAGE_ROI,
            ["剩余时间", "每日任务"],
            name="event_mission_claim_guard",
        )

    def _is_event_home(self) -> bool:
        return (
            self.has_ocr(EVENT_HOME_HEADER_ROI, ["活动地区", "活动", "地区"], name="event_home_hdr")
            or self.has_ocr(
                NikkeROI.EVENT_MAIN_STAGE_AREA,
                ["STORY", "剧情", "剧情活动", "NORMAL", "HARD", "任务", "签到", "商店"],
                name="event_home_check",
            )
        )

    def _click_event_banner(self) -> bool:
        """支持 GoddessFall + 通用左侧/右下大型活动入口及切换按钮。"""
        if self.click_feature_or_ocr(
            "goddessfall_into",
            ["EVENT", "活动", "剧情活动"],
            EVENT_GODDESSFALL_INTO_ROI,
            wait_after=0.5,
        ):
            return True
        if self.click_feature_or_ocr(
            "lobby_event_banner",
            ["EVENT", "活动", "剧情活动"],
            NikkeROI.LOBBY_LEFT_BANNERS,
            wait_after=0.5,
        ):
            return True
        if self.click_feature_or_ocr(
            "event_exchange",
            ["切换"],
            EVENT_EXCHANGE_BTN_ROI,
            wait_after=0.4,
        ) or self.find_feature_in_roi("exchange_btn", box=EVENT_EXCHANGE_BTN_ROI) is not None:
            if self.click_feature_or_ocr(
                "goddessfall_into",
                ["EVENT", "活动", "剧情活动"],
                EVENT_GODDESSFALL_INTO_ROI,
                wait_after=0.5,
            ):
                return True
            return self.click_feature_or_ocr(
                "lobby_event_banner",
                ["EVENT", "活动", "剧情活动"],
                NikkeROI.LOBBY_LEFT_BANNERS,
                wait_after=0.5,
            )
        return False

    def _skip_event_intro_if_needed(self) -> None:
        """处理进入大型活动时的开场剧情 Skip 与 TOUCH TO CONTINUE（含 3D 活动场景加载等待）。"""
        has_real_or_frame = self._peek_latest_frame() is not None
        max_wait = 16.0 if has_real_or_frame else 0.0
        deadline = self._now() + max_wait
        clicks = 0
        while clicks < 8:
            if self._is_event_home():
                return
            progressed = False
            if self.click_ocr(
                ["Skip", "skip", "SKIP", "跳过"],
                EVENT_INTRO_SKIP_ROI,
                wait_after=0.6,
                name="event_intro_skip",
            ):
                progressed = True
                clicks += 1
            elif self.click_ocr(
                ["TOUCH TO CONTINUE", "TOUCH", "CONTINUE"],
                EVENT_INTRO_TOUCH_ROI,
                wait_after=0.6,
                name="event_intro_touch",
            ):
                progressed = True
                clicks += 1
            if self._is_event_home():
                return
            if progressed:
                if not has_real_or_frame:
                    continue
                deadline = max(deadline, self._now() + 8.0)
            if not has_real_or_frame or self._now() >= deadline:
                if not progressed:
                    break
            if has_real_or_frame:
                self._timed_sleep(0.6)
                self.watch_frame(self.capture_frame())

    def _return_to_event_home(self) -> None:
        """从活动子页面（商店/关卡/任务）返回活动主界面。"""
        for _ in range(4):
            if self._is_event_home():
                return
            if self.click_feature_or_ocr(
                "nav_back_btn",
                ["返回"],
                NikkeROI.TOP_LEFT_BACK,
                wait_after=0.5,
            ):
                continue
            bx, by = _box_center(EVENT_SHOP_BACK_ROI)
            self.notify_pressed()
            self.click_relative(bx, by)
            self._wait_step(0.5)

    def _claim_checkin_and_missions(self) -> None:
        """Sub-flow 1: 领取活动签到印章与活动任务奖励。"""
        if self.confirm_click_ocr(
            "进入活动签到印章",
            ["签到印章", "签到印", "到印章", "签到"],
            EVENT_QIANDAO_BTN_ROI,
            harmless=True,
            wait_after=0.5,
            name="event_qiandao_entry",
        ) or self.confirm_click_ocr(
            "进入活动签到印章(3D活动场)",
            ["签到印章", "签到印"],
            _EVENT_3D_MAP_ROI,
            harmless=True,
            wait_after=0.5,
            name="event_qiandao_entry_3d",
        ):
            for _ in range(3):
                if not self.confirm_click_ocr(
                    "领取活动签到奖励",
                    ["全部领取"],
                    EVENT_QIANDAO_CLAIM_ROI,
                    harmless=True,
                    wait_after=0.5,
                    name="event_qiandao_claim",
                ):
                    break
                self.confirm_click_ocr(
                    "确认签到奖励弹窗",
                    ["确定", "确认"],
                    EVENT_QIANDAO_CONFIRM_ROI,
                    harmless=True,
                    wait_after=0.4,
                    name="event_qiandao_confirm",
                )
            self.dismiss_popups_until_clear(max_rounds=2)
            self._return_to_event_home()

        entered_mission = (
            self.confirm_click_feature_or_ocr(
                "进入活动任务(GoddessFall图标)",
                "goddessfall_mission",
                ["任务"],
                EVENT_MISSION_ICON_ROI,
                harmless=True,
                wait_after=0.6,
            )
            or self.confirm_click_feature_or_ocr(
                "进入活动任务(通用绿色图标)",
                "event_mission_green",
                ["任务", "成就"],
                EVENT_MISSION_OCR_ROI,
                harmless=True,
                wait_after=0.6,
            )
            or self.confirm_click_ocr(
                "进入活动任务(主页区域)",
                ["任务", "成就"],
                NikkeROI.EVENT_MAIN_STAGE_AREA,
                harmless=True,
                wait_after=0.6,
                name="event_mission_fallback",
            )
        )
        if entered_mission:
            for _ in range(3):
                if not self.confirm_click_ocr(
                    "全部领取活动任务奖励",
                    ["全部领取", "一键领取", "全部", "领取"],
                    EVENT_MISSION_CLAIM_ROI,
                    harmless=True,
                    wait_after=0.5,
                    name="event_mission_claim_all",
                ):
                    break
                self.confirm_click_ocr(
                    "确认活动任务领取/角色弹窗",
                    ["点击领取奖励", "点击领取", "领取奖励", "确认", "确定"],
                    EVENT_MISSION_REWARD_POPUP_ROI,
                    harmless=True,
                    wait_after=0.4,
                    name="event_mission_popup_confirm",
                )
            self.confirm_click_ocr(
                "关闭任务角色确认窗",
                ["确认"],
                NikkeROI.FULL_CENTER,
                harmless=True,
                wait_after=0.4,
                name="event_mission_juese_confirm",
            )
            self.dismiss_popups_until_clear(max_rounds=2)
            if self.has_ocr(
                EVENT_MISSION_PAGE_ROI,
                ["剩余时间", "每日任务"],
                name="event_mission_page_exit",
            ):
                ex, ey = _box_center(EVENT_MISSION_EXIT_POS_ROI)
                self.notify_pressed()
                self.click_relative(ex, ey)
                self._wait_step(0.5)
            self._return_to_event_home()

    def _enter_story_stage_list(self) -> bool:
        """从活动主页进入 Story 区域并打开“活动关卡”列表。"""
        if not self.has_ocr(EVENT_TOP_LEFT_ROI, ["活动关卡"], name="event_already_stage_list"):
            if not self.has_ocr(EVENT_TOP_LEFT_ROI, ["剧情活动"], name="event_already_story"):
                sx2, sy2 = _box_center(EVENT_STORY2_ENTRY_ROI)
                self.notify_pressed()
                self.click_relative(sx2, sy2)
                self._wait_step(0.5)
                if self.has_ocr(
                    EVENT_STORY_LOCKED_ROI,
                    ["后开放", "需要通关"],
                    name="event_story2_locked",
                ):
                    sx1, sy1 = _box_center(EVENT_STORY1_ENTRY_ROI)
                    self.notify_pressed()
                    self.click_relative(sx1, sy1)
                    self._wait_step(0.5)
                if not self.has_ocr(EVENT_TOP_LEFT_ROI, ["剧情活动", "活动关卡"], name="event_story_check"):
                    self.confirm_click_ocr(
                        "进入活动剧情区域",
                        ["STORY", "剧情", "剧情活动", "NORMAL", "HARD"],
                        NikkeROI.EVENT_MAIN_STAGE_AREA,
                        harmless=True,
                        wait_after=0.5,
                        name="event_story_generic",
                    )

            for _ in range(3):
                if self.has_ocr(EVENT_TOP_LEFT_ROI, ["活动关卡"], name="event_stage_list_check"):
                    break
                if self.has_ocr(
                    EVENT_HELP_MODAL_ROI,
                    ["帮助", "关于", "奖励内容", "活动相薄"],
                    name="event_help_modal_check",
                ):
                    hx, hy = _box_center(EVENT_HELP_CLOSE_ROI)
                    self.notify_pressed()
                    self.click_relative(hx, hy)
                    self._wait_step(0.4)
                if self.confirm_click_ocr(
                    "点击 Enter 进入活动关卡列表",
                    ["Enter", "ENTER", "ENTE", "NTER"],
                    EVENT_ENTER_BTN_ROI,
                    harmless=True,
                    wait_after=0.6,
                    name="event_enter_stage_list",
                ):
                    continue
                time_hits = self.ocr_in_roi(
                    EVENT_REMAINING_TIME_ROI,
                    match=["剩余时间"],
                    name="event_remaining_time_anchor",
                )
                if time_hits:
                    self.notify_pressed()
                    self.click_box(time_hits[0])
                    self._wait_step(0.5)

        if self.config.get("优先挑战困难模式", True):
            if not self.confirm_click_ocr(
                "切换活动困难模式",
                ["Hard", "HARD"],
                EVENT_HARD_BTN_ROI,
                harmless=True,
                wait_after=0.5,
                name="event_click_hard",
            ):
                hx, hy = _box_center(EVENT_HARD_DOT_ROI)
                self.notify_pressed()
                self.click_relative(hx, hy)
                self._wait_step(0.4)

        return (
            self.has_ocr(EVENT_TOP_LEFT_ROI, ["活动关卡"], name="event_stage_list_ready")
            or self.has_ocr(EVENT_STAGE_PREP_ROI, ["进入战斗"], name="event_stage_prep_ready")
        )

    def _tickets_exhausted(self) -> bool:
        """使用 RotatedOCR 检测旋转角度上的“0/5”入场券耗尽标识（兼容无头单测）。"""
        frame = self.capture_frame()
        if detect_rotated_ocr(
            self,
            EVENT_TICKET_ROTATED_ROI,
            "0/5",
            frame=frame,
            threshold=0.3,
        ) is not None:
            self.log_info("RotatedOCR 检测到活动挑战券 0/5，结束刷图")
            return True

        raw_hits = self.ocr_in_roi(EVENT_TICKET_ROTATED_ROI, name="event_ticket_check")
        if any("0/5" in _hit_text(h) for h in raw_hits):
            self.log_info("检测到活动挑战券 0/5，结束刷图")
            return True
        return False

    def _is_last_stage_locked(self) -> bool:
        if (
            self.find_feature_in_roi("goddessfall_story1_accessdenied", box=EVENT_ACCESS_DENIED_ROI)
            is not None
            or self.find_feature_in_roi("goddessfall_story2_accessdenied", box=EVENT_ACCESS_DENIED_ROI)
            is not None
        ):
            return True
        return self.has_ocr(
            EVENT_ACCESS_DENIED_ROI,
            ["Access Denied", "ACCESS DENIED", "NONE"],
            name="event_access_denied",
        )

    def _select_target_stage(self, target_stage: str) -> bool:
        """使用 stagematch + MaaNikke 模板定位目标关卡，必要时下滑列表。"""
        priority_stages = [target_stage] + [
            f"1-{d}" for d in range(12, 0, -1) if f"1-{d}" != target_stage
        ]
        replace_templates = (
            "goddessfall_story2_hard_replace",
            "goddessfall_story2_replace",
            "goddessfall_story1_replace",
        )
        into_templates = (
            "goddessfall_hard_into",
            "goddessfall_story2_into",
            "goddessfall_story1_into",
        )

        for swipe_idx in range(3):
            stage_ocr_hits = self.ocr_in_roi(EVENT_STAGE_LIST_ROI, name="event_stage_list")
            matched = find_stage_hit_in_ocr_results(stage_ocr_hits, priority_stages)
            if matched is not None:
                matched_code, hit_box = matched
                self.notify_pressed()
                self.click_box(hit_box)
                self._wait_step(0.6)
                self.log_info(f"stagematch 命中并选中活动关卡 {matched_code}")
                return True

            parsed_rows = parse_stage_rows(stage_ocr_hits)
            if len(parsed_rows) < 2:
                frame = self._peek_latest_frame()
                shape = getattr(frame, "shape", None)
                if (
                    frame is not None
                    and shape is not None
                    and len(shape) >= 2
                    and int(shape[0]) >= 200
                    and int(shape[1]) >= 300
                    and float(frame.std()) >= 5.0
                ):
                    tile_hits = ocr_tiles(
                        frame,
                        EVENT_STAGE_LIST_ROI,
                        lambda tile: self.ocr(
                            frame=tile,
                            threshold=float(self.config.get("OCR 匹配阈值", 0.78)),
                        )
                        or [],
                    )
                    if tile_hits:
                        parsed_rows = parse_stage_rows(tile_hits)
            if parsed_rows:
                parsed_map = {code: hit for code, hit in parsed_rows}
                for cand in priority_stages:
                    norm_code = normalize_stage_code(cand)
                    if norm_code and norm_code in parsed_map:
                        self.notify_pressed()
                        self.click_box(parsed_map[norm_code])
                        self._wait_step(0.6)
                        self.log_info(f"序列共识解析选中活动关卡 {norm_code}")
                        return True

            tmpl_order = (
                into_templates + replace_templates
                if self._is_last_stage_locked()
                else replace_templates + into_templates
            )
            for feat in tmpl_order:
                feat_hit = self.find_feature_in_roi(feat, box=EVENT_STAGE_TEMPLATE_ROI)
                if feat_hit is not None:
                    self.notify_pressed()
                    self.click_box(feat_hit)
                    self._wait_step(0.6)
                    self.log_info(f"模板 {feat} 选中活动关卡")
                    return True

            if self.confirm_click_ocr(
                f"选择活动关卡 {target_stage}",
                [target_stage],
                NikkeROI.EVENT_MAIN_STAGE_AREA,
                harmless=True,
                wait_after=0.5,
                name="event_stage_fallback_ocr",
            ):
                return True

            if swipe_idx < 2:
                swipe_fn = getattr(self, "swipe_relative", None)
                if callable(swipe_fn):
                    sx, sy = _box_center(EVENT_STAGE_SWIPE_START_ROI)
                    ex, ey = _box_center(EVENT_STAGE_SWIPE_END_ROI)
                    swipe_fn(sx, sy, ex, ey, duration=0.5)
                self._wait_step(0.5)
        return False

    def _auto_fill_event_team(self) -> bool:
        """处理“未编队”弹窗：点击 noteam_btn，补满 5 名妮姬并点击“保存”。"""
        if not self.has_ocr(
            EVENT_NOTEAM_POPUP_ROI,
            ["未编队", "无法进入"],
            name="event_noteam_popup",
        ):
            return False
        self.confirm_click_feature_or_ocr(
            "打开活动队伍编辑",
            "noteam_btn",
            ["未编队", "确定", "确认"],
            NikkeROI.POPUP_CENTER_DIALOG,
            harmless=True,
            wait_after=0.5,
        )
        for slot_box in EVENT_NOTEAM_ADD_SLOTS:
            sx, sy = _box_center(slot_box)
            self.notify_pressed()
            self.click_relative(sx, sy)
            self._wait_step(0.15)
        self.confirm_click_ocr(
            "保存活动出战编队",
            ["保存"],
            EVENT_NOTEAM_SAVE_ROI,
            harmless=True,
            wait_after=0.6,
            name="event_noteam_save",
        )
        return True

    def _skip_battle_story_if_present(self) -> None:
        self.click_ocr(
            ["跳过", "Skip", "skip", "SKIP"],
            EVENT_BATTLE_SKIP_ROI,
            wait_after=0.4,
            name="event_battle_story_skip",
        )

    def _farm_stages(self) -> None:
        """Sub-flow 2: 活动关卡首通推图与扫荡。"""
        if not self._enter_story_stage_list():
            return

        if self._tickets_exhausted():
            self._return_to_event_home()
            return

        stage_code = str(self.config.get("目标关卡编号", "1-11"))
        if not self._select_target_stage(stage_code):
            self._return_to_event_home()
            return

        runs = max(1, int(self.config.get("每日重复刷取次数", 5)))
        prefer_quick = bool(self.config.get("优先使用快速战斗", True))

        for idx in range(runs):
            self.watch_frame(self.capture_frame())
            if self._tickets_exhausted():
                break

            if prefer_quick and self.confirm_click_ocr(
                f"活动关卡 {stage_code} 快速战斗",
                ["快速战斗"],
                EVENT_QUICK_FIGHT_BTN_ROI,
                harmless=False,
                wait_after=0.6,
                name="event_quick_fight_btn",
            ):
                if self.has_ocr(
                    EVENT_QUICK_MAX_ROI,
                    ["MAX", "MA"],
                    name="event_quick_max_check",
                ):
                    self.confirm_click_ocr(
                        "选择活动快速战斗 MAX",
                        ["MAX", "MA"],
                        EVENT_QUICK_MAX_ROI,
                        harmless=True,
                        wait_after=0.3,
                        name="event_quick_max_click",
                    )
                    if self.confirm_click_ocr(
                        "确认进行活动快速战斗",
                        ["进行战斗", "战斗"],
                        EVENT_QUICK_START_ROI,
                        harmless=False,
                        wait_after=0.8,
                        name="event_quick_start_click",
                    ):
                        self.confirm_click_ocr(
                            "关闭活动快速战斗结算",
                            ["点击任意处", "任意处进行", "ESC"],
                            EVENT_QUICK_CONFIRM_ROI,
                            harmless=True,
                            wait_after=0.5,
                            name="event_quick_confirm_click",
                        )
                        self.dismiss_popups_until_clear(max_rounds=2)
                        self.log_info(f"活动关卡 {stage_code} 快速战斗 MAX 完成")
                        break
                    break

                if self.has_ocr(
                    EVENT_NO_CHANCE_ROI,
                    ["道具不足"],
                    name="event_quick_nochance",
                ):
                    self.dismiss_popups_until_clear(max_rounds=1)
                    break

                if self.has_ocr(
                    EVENT_FIRST_CLEAR_TIP_ROI,
                    ["首次通关", "首次"],
                    name="event_first_clear_tip",
                ):
                    self.dismiss_popups_until_clear(max_rounds=1)

            entered_fight = self.confirm_click_ocr(
                f"活动关卡 {stage_code} 进入战斗",
                ["进入战斗", "再次挑战", "开始战斗"],
                EVENT_INTO_FIGHT_ROI,
                harmless=False,
                wait_after=0.8,
                name="event_into_fight_btn",
            )
            if not entered_fight:
                entered_fight = self.confirm_click_ocr(
                    f"活动关卡 {stage_code} 进入战斗(兜底)",
                    ["进入战斗", "再次挑战", "开始战斗"],
                    NikkeROI.BATTLE_START_BTN,
                    harmless=False,
                    wait_after=0.8,
                    name="event_into_fight_fallback",
                )
            if not entered_fight:
                break

            if self._auto_fill_event_team():
                self.confirm_click_ocr(
                    "补满编队后再次进入战斗",
                    ["进入战斗"],
                    EVENT_INTO_FIGHT_ROI,
                    harmless=False,
                    wait_after=0.8,
                    name="event_into_fight_after_team",
                )

            if self.has_ocr(EVENT_NO_CHANCE_ROI, ["道具不足"], name="event_fight_nochance"):
                self.dismiss_popups_until_clear(max_rounds=1)
                break

            self._skip_battle_story_if_present()
            self.wait_battle_result(
                f"活动关卡 {stage_code} 第 {idx + 1} 场结算",
                max_battle_seconds=180.0,
                result_keywords=(
                    "下一关卡",
                    "点击任意处",
                    "进行下一步",
                    "再次挑战",
                    "点击继续",
                    "返回",
                ),
            )
            self._skip_battle_story_if_present()

            if self.confirm_click_ocr(
                "推进至下一活动关卡",
                ["下一关卡"],
                EVENT_NEXT_STAGE_ROI,
                harmless=False,
                wait_after=0.6,
                name="event_next_stage",
            ):
                if self.has_ocr(EVENT_NO_CHANCE_ROI, ["道具不足"], name="event_next_nochance"):
                    self.dismiss_popups_until_clear(max_rounds=1)
                    break
                continue

            if self.confirm_click_ocr(
                "前往下一活动区域",
                ["前往区域"],
                EVENT_NEXT_ZONE_ROI,
                harmless=True,
                wait_after=0.6,
                name="event_next_zone",
            ):
                self.log_info("活动区域已推进，重新进入下一章节列表")
                break

            self.confirm_click_ocr(
                "点击结算返回关卡列表",
                ["点击任意处", "进行下一步", "ESC"],
                EVENT_BATTLE_FINISH_ROI,
                harmless=True,
                wait_after=0.5,
                name="event_battle_finish",
            )
            self.dismiss_popups_until_clear(max_rounds=2)
            self.log_info(f"活动关卡 {stage_code} 手动挑战完成 ({idx + 1}/{runs})")

        self._return_to_event_home()

    def _buy_event_shop_items(self) -> None:
        """Sub-flow 3: 打开活动商店并兑换配置好的道具（资金不足即停）。"""
        if not self.config.get("兑换活动商店道具", True):
            return

        if not (
            self.confirm_click_ocr(
                "打开活动商店",
                ["商店"],
                EVENT_SHOP_ENTRY_ROI,
                harmless=True,
                wait_after=0.7,
                name="event_open_shop",
            )
            or self.confirm_click_ocr(
                "打开活动商店(3D活动场)",
                ["商店"],
                _EVENT_3D_MAP_ROI,
                harmless=True,
                wait_after=0.7,
                name="event_open_shop_3d",
            )
        ):
            return

        if not self.has_ocr(EVENT_TOP_LEFT_ROI, ["商店"], name="event_in_shop_check"):
            self._return_to_event_home()
            return

        shop_items: tuple[tuple[str, str, str, float], ...] = (
            ("商店兑换高级招募券", "event_premiumticket", "高级招募券", 0.87),
            ("商店兑换普通招募券", "event_basicticket", "普通招募券", 0.87),
            ("商店兑换红球箱(2H)", "event_redeyesbox2h", "核心尘埃箱(2H)", 0.87),
            ("商店兑换红球", "event_redeyes", "核心尘埃", 0.82),
            ("商店兑换信用点", "event_credit", "信用点", 0.82),
        )

        for cfg_key, feat_name, label, th in shop_items:
            if not self.config.get(cfg_key, False):
                continue
            item_hit = self.find_feature_in_roi(feat_name, threshold=th)
            if item_hit is None:
                continue

            self.notify_pressed()
            self.click_box(item_hit)
            self._wait_step(0.5)
            if not self.has_ocr(
                EVENT_SHOP_DIALOG_ROI,
                ["购买道具"],
                name="event_shop_buy_dialog",
            ):
                continue

            mx, my = _box_center(EVENT_SHOP_MAX_ROI)
            self.notify_pressed()
            self.click_relative(mx, my)
            self._wait_step(0.3)

            bought_clicked = self.confirm_click_ocr(
                f"购买活动商店道具 {label}",
                ["购买"],
                EVENT_SHOP_BUY_ROI,
                harmless=False,
                wait_after=0.6,
                name="event_shop_buy_btn",
            )
            if not bought_clicked:
                bought_clicked = self.confirm_click_feature_or_ocr(
                    f"免费/兑换活动商店道具 {label}",
                    "shop_0zuanpay_btn",
                    ["购买", "免费"],
                    EVENT_SHOP_BUY_ROI,
                    harmless=False,
                    wait_after=0.6,
                )
            if not bought_clicked:
                self.dismiss_popups_until_clear(max_rounds=1)
                continue

            if self.has_ocr(
                EVENT_SHOP_NO_COIN_ROI,
                ["资金不足", "不足"],
                name="event_shop_nocoin",
            ):
                self.log_info("活动商店代币/资金不足，结束商店兑换")
                self.dismiss_popups_until_clear(max_rounds=1)
                break

            self.confirm_click_ocr(
                f"领取活动商店购买道具 {label}",
                ["点击领取奖励", "点击任意处", "确认"],
                EVENT_SHOP_CLAIM_REWARD_ROI,
                harmless=True,
                wait_after=0.5,
                name="event_shop_claim_reward",
            )
            self.dismiss_popups_until_clear(max_rounds=1)

        bx, by = _box_center(EVENT_SHOP_BACK_ROI)
        self.notify_pressed()
        self.click_relative(bx, by)
        self._wait_step(0.5)
        self._return_to_event_home()

    def _run_challenge_stage(self) -> None:
        """Sub-flow 4: 挑战活动 CHALLENGE STAGE。"""
        if not self.config.get("挑战活动CHALLENGE关卡", True):
            return

        if not (
            self.confirm_click_ocr(
                "进入活动挑战关卡页",
                ["挑战"],
                EVENT_CHALLENGE_ENTRY_ROI,
                harmless=True,
                wait_after=0.6,
                name="event_open_challenge",
            )
            or self.confirm_click_ocr(
                "进入活动挑战关卡页(3D活动场)",
                ["挑战"],
                _EVENT_3D_MAP_ROI,
                harmless=True,
                wait_after=0.6,
                name="event_open_challenge_3d",
            )
        ):
            return

        if not self.has_ocr(EVENT_TOP_LEFT_ROI, ["挑战关卡"], name="event_in_challenge_check"):
            self._return_to_event_home()
            return

        if not self.confirm_click_ocr(
            "选择 CHALLENGE STAGE",
            ["CHALLENGE STAGE", "CHALLENGE"],
            EVENT_CHALLENGE_STAGE_ROI,
            harmless=True,
            wait_after=0.6,
            name="event_select_challenge",
        ):
            self._return_to_event_home()
            return

        if self.confirm_click_ocr(
            "CHALLENGE STAGE 进入战斗",
            ["进入战斗"],
            EVENT_CHALLENGE_FIGHT_ROI,
            harmless=False,
            wait_after=1.0,
            name="event_challenge_fight",
        ):
            self.wait_battle_result(
                "等待活动 CHALLENGE STAGE 结算",
                max_battle_seconds=180.0,
                result_keywords=("点击任意处", "进行下一步", "点击画面继续", "确认"),
            )
            self.confirm_click_ocr(
                "退出 CHALLENGE STAGE 结算",
                ["点击任意处", "进行下一步"],
                EVENT_CHALLENGE_FINISH_ROI,
                harmless=True,
                wait_after=0.5,
                name="event_challenge_finish",
            )
            self.dismiss_popups_until_clear(max_rounds=2)

        self._return_to_event_home()

    def run(self) -> bool:
        self._done_already_note = ""
        self.log_info("开始执行：大型活动刷取与签到")
        if not self.ensure_in_lobby():
            return False

        in_event = self.enter_page(
            "event_story",
            self._click_event_banner,
            target_check=lambda _fr: (
                self._is_event_home()
                or self.has_ocr(EVENT_INTRO_SKIP_ROI, ["Skip", "skip", "SKIP", "跳过"], name="event_intro_peek")
                or self.has_ocr(EVENT_INTRO_TOUCH_ROI, ["TOUCH TO CONTINUE", "TOUCH"], name="event_touch_peek")
            ),
            before_check=lambda fr: self.in_lobby(fr),
            label="进入大型活动主页",
            harmless=True,
            timeout=40.0,
        )
        if not in_event:
            self.log_info("未在大厅检测到大型活动入口")
            self._done_already_note = "当前未开放大型限时活动，已跳过"
            self.back_to_lobby()
            return True

        self._skip_event_intro_if_needed()

        if self.config.get("顺带领取活动任务与签到", True):
            self._claim_checkin_and_missions()

        self._farm_stages()
        self._buy_event_shop_items()
        self._run_challenge_stage()

        return self.back_to_lobby()
