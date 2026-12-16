"""面向玩家的更新日志数据与版本比较工具（含 YES-BD2 视觉架构全量对齐里程碑）。"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re

from yes_nk import __version__
from yes_nk.config import RESOURCE_ROOT

NOTES_FILE = RESOURCE_ROOT / "assets" / "update_notes.json"
_VERSION = re.compile(r"^v?(\d+(?:\.\d+)*)$")
_BULLET = re.compile(r"^\s*[•·\-*]\s*")


@dataclass(frozen=True)
class ReleaseNote:
    version: str
    date: str
    title: str
    notes: tuple[str, ...]


CHANGELOG: list[ReleaseNote] = [
    ReleaseNote(
        version=f"v{__version__}",
        date="2026-12",
        title="YES-BD2 视觉与工程化全量对齐里程碑",
        notes=(
            "全新淡紫 / 深色双套主题令牌与 8 层软阴影悬浮卡片，统一 Lucide 线性矢量图标系统",
            "侧边栏升级为悬浮圆角面板，新增 320ms OutBack 滑动高亮胶囊、主题切换环形揭示动效与实时进度状态脚",
            "新增「运行前确认」居中浮窗：支持跑没跑完的/全部重跑切换、临时勾选微调、预计耗时与键鼠防误触提醒",
            "新增「问题回报」页与 820px @2x 诊断长图预览灯箱，支持一键复制长图、保存 PNG 与脱敏打包回报 GitHub",
            "新增「使用说明」4 步卡片式横向引导轮播，首次阅读自动消除侧边栏「必看」提示",
            "新增「玩家介入提示卡」「FPS/画面异常提示条」与「版本新特性导览」，全方位护航国服 NIKKE 日常挂机",
        ),
    ),
    ReleaseNote(
        version="v0.0.9",
        date="2026-11",
        title="桌面分身跨进程闭环与 22 条 NIKKE 日常流水线",
        notes=(
            "接入 22 条完整日常流水线与强类型 ParamSpec 参数配置引擎",
            "支持 Windows Child Session 桌面分身后台挂机、游戏日 05:00 历史账本与断线重连看门狗",
            "内置调试工作台：120ms 实时抓图预览、坐标拾取、全流程录帧与输入探针检测",
        ),
    ),
]


def version_key(version: str | None) -> tuple[int, ...] | None:
    match = _VERSION.match(str(version or "").strip())
    return tuple(int(part) for part in match.group(1).split(".")) if match else None


def all_releases() -> list[ReleaseNote]:
    return list(CHANGELOG)


def latest_release() -> ReleaseNote:
    return CHANGELOG[0]


def builtin_versions() -> dict[tuple[int, ...], list[str]]:
    versions: dict[tuple[int, ...], list[str]] = {}
    for entry in CHANGELOG:
        key = version_key(entry.version)
        if key:
            versions[key] = list(entry.notes)
    return versions


def load(path: Path | None = None) -> dict[tuple[int, ...], list[str]]:
    """优先读取 assets/update_notes.json，缺省或为空时合并内置玩家更新日志。"""
    versions = builtin_versions()
    target = path or NOTES_FILE
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return versions
    items = data.get("versions") if isinstance(data, dict) else None
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        key = version_key(item.get("version"))
        notes = item.get("notes")
        if key and isinstance(notes, list):
            cleaned = [str(note).strip() for note in notes if str(note).strip()]
            if cleaned:
                versions[key] = cleaned
    return versions


def notes_between(
    versions: dict[tuple[int, ...], list[str]], old: str | None, new: str | None
) -> list[str] | None:
    low, high = version_key(old), version_key(new)
    if high is None:
        return None
    if low is not None and low > high:
        low, high = high, low
    if high not in versions:
        return None
    if low is None or low == high:
        return list(versions[high])
    notes: list[str] = []
    for key in sorted(versions, reverse=True):
        if low < key <= high:
            notes.extend(note for note in versions[key] if note not in notes)
    return notes


def split_lines(text: str) -> list[str]:
    lines: list[str] = []
    for line in (text or "").splitlines():
        cleaned = _BULLET.sub("", line).strip()
        if cleaned and cleaned not in lines:
            lines.append(cleaned)
    return lines
