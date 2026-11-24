"""模板特征预处理钩子，对齐 YES-BD2 config['template_matching']['feature_processor']。"""

from __future__ import annotations

from typing import Any


def process_feature(feature_name: str, feature: Any) -> Any:
    """对 ok-script 加载的 COCO 特征执行后处理（默认原样透传）。"""
    _ = feature_name
    return feature
