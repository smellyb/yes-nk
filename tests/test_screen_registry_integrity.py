"""声明式屏幕注册表与 NikkeROI 归一化边界完整性及匹配逻辑单测。"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import unittest

from yes_nk.scene.NikkeScene import NikkeROI, SCREEN_REGISTRY
from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class _Hit:
    name: str
    x: float = 0.0
    y: float = 0.0
    width: float = 20.0
    height: float = 20.0
    confidence: float = 1.0


def _assert_valid_box(test: unittest.TestCase, box: object, label: str) -> None:
    test.assertIsInstance(box, tuple, msg=f"{label} 应为 tuple")
    test.assertEqual(len(box), 4, msg=f"{label} 应包含 4 个坐标")
    x1, y1, x2, y2 = (float(v) for v in box)  # type: ignore[misc]
    test.assertGreaterEqual(x1, 0.0, msg=f"{label} x1 < 0")
    test.assertGreaterEqual(y1, 0.0, msg=f"{label} y1 < 0")
    test.assertLess(x1, x2, msg=f"{label} x1 >= x2")
    test.assertLess(y1, y2, msg=f"{label} y1 >= y2")
    test.assertLessEqual(x2, 1.0, msg=f"{label} x2 > 1")
    test.assertLessEqual(y2, 1.0, msg=f"{label} y2 > 1")


class ScreenRegistryIntegrityTests(unittest.TestCase):
    def test_all_nikke_roi_bounds_are_valid(self) -> None:
        checked = 0
        for attr in dir(NikkeROI):
            if attr.startswith("_") or not attr.isupper():
                continue
            val = getattr(NikkeROI, attr)
            if isinstance(val, tuple) and val and isinstance(val[0], tuple):
                for idx, sub in enumerate(val):
                    _assert_valid_box(self, sub, f"NikkeROI.{attr}[{idx}]")
                    checked += 1
            elif isinstance(val, tuple):
                _assert_valid_box(self, val, f"NikkeROI.{attr}")
                checked += 1
        self.assertGreater(checked, 20)

    def test_screen_registry_features_and_ocr_boxes_registered(self) -> None:
        result_path = _PROJECT_ROOT / "assets" / "result.json"
        payload = json.loads(result_path.read_text(encoding="utf-8"))
        categories = {c["name"] for c in payload.get("categories", []) if isinstance(c, dict) and "name" in c}
        self.assertGreater(len(categories), 50)
        self.assertGreaterEqual(len(SCREEN_REGISTRY), 15)

        for screen_name, spec in SCREEN_REGISTRY.items():
            for field in ("features", "any_features", "absent"):
                for feat in spec.get(field) or ():
                    self.assertIn(
                        feat,
                        categories,
                        msg=f"SCREEN_REGISTRY[{screen_name!r}][{field!r}] 包含未注册模板 {feat!r}",
                    )
            if "ocr_box" in spec:
                _assert_valid_box(self, spec["ocr_box"], f"SCREEN_REGISTRY[{screen_name!r}].ocr_box")

    def test_match_current_and_wait_screen_priority_and_debounce(self) -> None:
        task = BaseNikkeTask()
        task.sleep = lambda _s: None  # type: ignore[method-assign]
        state = {
            "feats": {"lobby_ark_icon", "lobby_nikke_nav", "outpost_bulletin_icon", "ark_arena_entry"},
            "ocr": {"剧情活动", "商店"},
        }
        task.find_one = lambda feat, *_a, **_kw: _Hit(feat) if feat in state["feats"] else None  # type: ignore[method-assign]
        task.ocr = lambda *_a, match=None, **_kw: (  # type: ignore[method-assign]
            [_Hit(m) for m in (match if isinstance(match, list) else [match]) if m in state["ocr"]]
            if match
            else [_Hit(t) for t in state["ocr"]]
        )

        # lobby_ark_icon 存在时，absent=["lobby_ark_icon"] 阻止误判 outpost，lobby (priority=10) 获胜
        self.assertFalse(task.match_screen("outpost"))
        self.assertTrue(task.match_screen("lobby"))
        self.assertEqual(task.current_screen(), "lobby")

        # 去掉 lobby_ark_icon，保留 outpost_bulletin_icon -> 切换为 outpost
        state["feats"].discard("lobby_ark_icon")
        self.assertTrue(task.match_screen("outpost"))

        # wait_screen(min_frames=2)：第1帧命中，第2帧闪烁丢失，第3-4帧连续命中后才返回 True
        seq = iter([True, False, True, True])
        state["feats"] = set()
        task.find_one = lambda feat, *_a, **_kw: (  # type: ignore[method-assign]
            _Hit(feat) if (feat in ("simroom_5c",) and next(seq, True)) else None
        )
        self.assertTrue(task.wait_screen("simulation_room", timeout=3.0, min_frames=2))


if __name__ == "__main__":
    unittest.main()
