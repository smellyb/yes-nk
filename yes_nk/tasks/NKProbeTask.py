"""NIKKE 截图与全屏 OCR 探针任务（对齐 YES-BD2 tasks/BD2ProbeTask.py）。

后台抓取一帧《胜利女神：新的希望》画面，按 16:9 几何规则校验客户区，
执行 OCR 并将分辨率、抓图方式、文本框与置信度写入 `screenshots/probes/nk_probe_ocr_latest.txt`。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from yes_nk.tasks.BaseNikkeTask import BaseNikkeTask
from yes_nk.utils.window_1080p import evaluate_client_geometry

try:
    from qfluentwidgets import FluentIcon

    _SEARCH_ICON = FluentIcon.SEARCH
    _GROUP_ICON = FluentIcon.BOOK_SHELF
except Exception:  # pragma: no cover
    _SEARCH_ICON = None
    _GROUP_ICON = None


class NKProbeTask(BaseNikkeTask):
    """抓一帧画面并导出全屏 OCR 探针报告。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.name = "NIKKE 截图 OCR 探针"
        self.description = "后台抓取一帧画面、校验 16:9 几何并导出全屏 OCR 结果。"
        self.group_name = "测试"
        if _SEARCH_ICON is not None:
            self.icon = _SEARCH_ICON
        if _GROUP_ICON is not None:
            self.group_icon = _GROUP_ICON
        self.visible = True
        self.default_config.update(
            {
                "OCR 识别阈值": 0.2,
                "保存 OCR 调试截图": False,
            }
        )
        self.config_description.update(
            {
                "OCR 识别阈值": "全帧 OCR 探针使用的最低置信度（默认 0.2）。",
                "保存 OCR 调试截图": "同时让 ok-script 保存带框调试图。",
            }
        )
        for k, v in self.default_config.items():
            self.config.setdefault(k, v)

    def run(self) -> bool:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        frame = self.capture_frame_or_raise(f"nk_probe_{ts}")
        height, width = int(frame.shape[0]), int(frame.shape[1])
        geom = evaluate_client_geometry(width, height)
        threshold = float(self.config.get("OCR 识别阈值", 0.2))
        save_debug_shot = bool(self.config.get("保存 OCR 调试截图", False))
        boxes = self.ocr_frame(
            frame=frame,
            threshold=threshold,
            screenshot=save_debug_shot,
        )

        lines = [
            f"timestamp={ts}",
            f"capture_method={self.capture_method_name}",
            f"resolution={width}x{height}",
            f"geometry={geom.status} ({geom.aspect_ratio:.4f}) - {geom.recommendation}",
            f"ocr_threshold={threshold}",
            f"text_count={len(boxes)}",
            "",
        ]
        for box in boxes:
            conf = float(getattr(box, "confidence", 0.0) or 0.0)
            lines.append(f"{getattr(box, 'name', '')}\t{conf:.3f}\t{box}")

        output_path = self.write_probe_text("nk_probe_ocr_latest.txt", lines)
        self.info_set("探针状态", f"完成：共识别 {len(boxes)} 条文本")
        self.log_info(f"NIKKE 截图 OCR 探针完成（{width}x{height}, {len(boxes)} 条）：{output_path}")
        return True
