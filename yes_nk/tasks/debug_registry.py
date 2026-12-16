"""调试专用任务注册表（对齐 YES-BD2 tasks/debug_registry.py）。

正式默认运行列表保持精简；当以 `main_debug.py` 或 `main.py --debug` 启动时，
自动向 ok-script `onetime_tasks` 注册截图 OCR 探针、鼠标/按键输入对比探针与性能诊断任务。
"""

from __future__ import annotations

from typing import Any

DEBUG_ONETIME_TASKS: list[list[str]] = [
    ["yes_nk.tasks.NKProbeTask", "NKProbeTask"],
    ["yes_nk.tasks.NKInputTestTask", "NKMouseClickInputTestTask"],
    ["yes_nk.tasks.NKInputTestTask", "NKMouseWheelInputTestTask"],
    ["yes_nk.tasks.NKInputTestTask", "NKKeyInputTestTask"],
    ["yes_nk.tasks.NKDiagnosisTask", "NKDiagnosisTask"],
]

DEBUG_TRIGGER_TASKS: list[list[str]] = []


def install_debug_tasks(cfg: dict[str, Any]) -> dict[str, Any]:
    """幂等注册调试与探针任务到 config['onetime_tasks']。"""
    onetime = cfg.setdefault("onetime_tasks", [])
    existing = {tuple(item) for item in onetime}
    for entry in DEBUG_ONETIME_TASKS:
        if tuple(entry) not in existing:
            onetime.append(list(entry))
            existing.add(tuple(entry))

    triggers = cfg.setdefault("trigger_tasks", [])
    existing_triggers = {tuple(item) for item in triggers}
    for entry in reversed(DEBUG_TRIGGER_TASKS):
        if tuple(entry) not in existing_triggers:
            triggers.insert(0, list(entry))
            existing_triggers.add(tuple(entry))
    return cfg
