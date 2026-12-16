"""桌面客户端「任务设定」详细参数可视化配置存储层（纯 Python，与 PySide6 解耦）。

负责：
1. 无副作用探针读取全量 22 条任务的 `description` 与 `default_config`（不触发 ok-script 自动写盘）；
2. 为各项业务参数与公共识别参数提供下拉枚举、数值上下界、步进与中文帮助说明；
3. 原子读写 `configs/<TaskClassName>.json` 并实时同步至运行中的 `ok.executor` 内存任务实例。
"""

from __future__ import annotations

from collections.abc import MutableMapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any, Literal

from yes_nk.config import PROJECT_ROOT
from yes_nk.tasks.DailyTask import ALL_PIPELINE_SPECS

SHARED_BASE_KEYS: tuple[str, ...] = (
    "OCR 匹配阈值",
    "模板匹配阈值",
    "动作后基础等待(秒)",
    "返回大厅最大重试次数",
)

TASK_CLASS_BY_KEY: dict[str, type[Any]] = {
    key: task_cls for key, _cat, _default_enabled, task_cls in ALL_PIPELINE_SPECS
}


@dataclass(frozen=True)
class ParamSpec:
    """单个可调任务参数的控件描述元数据。"""

    key: str
    default: Any
    kind: Literal["bool", "choice", "int", "float", "str"]
    choices: tuple[str, ...] = ()
    editable_choice: bool = False
    min_val: float | None = None
    max_val: float | None = None
    step: float | None = None
    decimals: int = 2
    placeholder: str = ""
    help_text: str = ""
    section: Literal["business", "advanced"] = "business"
    depends_on: tuple[str, Any] | None = None
    safety_warn: str = ""


BASE_PARAM_META: dict[str, dict[str, Any]] = {
    "OCR 匹配阈值": {
        "kind": "float",
        "min_val": 0.40,
        "max_val": 0.99,
        "step": 0.02,
        "decimals": 2,
        "help_text": "RapidOCR 文本置信度下限（默认 0.78）",
        "section": "advanced",
    },
    "模板匹配阈值": {
        "kind": "float",
        "min_val": 0.50,
        "max_val": 0.99,
        "step": 0.02,
        "decimals": 2,
        "help_text": "图标模板相似度下限（默认 0.82）",
        "section": "advanced",
    },
    "动作后基础等待(秒)": {
        "kind": "float",
        "min_val": 0.1,
        "max_val": 5.0,
        "step": 0.1,
        "decimals": 2,
        "help_text": "点击/切页后的基础等待基准秒数（默认 0.8）",
        "section": "advanced",
    },
    "返回大厅最大重试次数": {
        "kind": "int",
        "min_val": 2,
        "max_val": 20,
        "step": 1,
        "help_text": "确保返回游戏主大厅的最大重尝试轮数（默认 8）",
        "section": "advanced",
    },
}

TASK_PARAM_META: dict[tuple[str, str], dict[str, Any]] = {
    # AutoLoginTask
    ("AutoLoginTask", "最大等待进入大厅次数"): {
        "kind": "int",
        "min_val": 3,
        "max_val": 60,
        "step": 1,
        "help_text": "等待热更新/公告/加载到达主大厅的最大轮询次数",
    },
    ("AutoLoginTask", "清理每日签到与限时礼包弹窗"): {
        "kind": "bool",
        "help_text": "到达大厅前自动关闭登录公告、签到页与促销宣传弹窗",
    },
    # OutpostDefenseTask
    ("OutpostDefenseTask", "执行每日免费一举歼灭"): {
        "kind": "bool",
        "help_text": "每日自动执行 1 次免费前哨防御一举歼灭",
    },
    ("OutpostDefenseTask", "使用钻石一举歼灭"): {
        "kind": "bool",
        "help_text": "高危消费项：默认关闭，仅勾选且次数 > 0 时才会耗钻歼灭",
        "safety_warn": "高危耗钻警告：开启后每次执行都将消耗钻石进行额外一举歼灭，请确认每日珠宝预算。",
    },
    ("OutpostDefenseTask", "钻石一举歼灭次数"): {
        "kind": "int",
        "min_val": 0,
        "max_val": 10,
        "step": 1,
        "help_text": "配合上一项使用的每日钻石额外歼灭次数（默认 0）",
        "depends_on": ("使用钻石一举歼灭", True),
    },
    # DispatchTask
    ("DispatchTask", "清理每周突发剧情"): {
        "kind": "bool",
        "help_text": "派遣完成后额外检查前哨突发剧情 X/5 次数并自动跳过清理",
    },
    # CashShopFreeTask
    ("CashShopFreeTask", "检查STEP UP免费礼包"): {
        "kind": "bool",
        "help_text": "切入「限时礼包 -> STEP UP」领取免费档（严禁触碰￥/珠宝项）",
    },
    ("CashShopFreeTask", "检查每日免费礼包"): {"kind": "bool"},
    ("CashShopFreeTask", "检查每周免费礼包"): {"kind": "bool"},
    ("CashShopFreeTask", "检查每月免费礼包"): {"kind": "bool"},
    # ShopTask
    ("ShopTask", "购买普通商店道具"): {"kind": "bool"},
    ("ShopTask", "使用每日免费刷新"): {"kind": "bool"},
    ("ShopTask", "购买高折扣信用点商品"): {
        "kind": "bool",
        "help_text": "开启后将购买达到下方折扣门槛且使用信用点的商品（严禁耗钻）",
    },
    ("ShopTask", "信用点最低折扣(%)"): {
        "kind": "int",
        "min_val": 10,
        "max_val": 90,
        "step": 5,
        "help_text": "普通商店购买信用点商品所需的最低折扣比例",
        "depends_on": ("购买高折扣信用点商品", True),
    },
    ("ShopTask", "购买竞技场商店技能书"): {
        "kind": "bool",
        "help_text": "默认购买第 3~5 格元素代码手册",
    },
    ("ShopTask", "竞技场商店代码元素优先"): {
        "kind": "str",
        "placeholder": "留空=第3~5格全买；如：风压,燃烧,电击",
        "help_text": "留空全买第3~5格；填逗号分隔元素名则仅买对应元素（同元素多格全买）",
        "depends_on": ("购买竞技场商店技能书", True),
    },
    ("ShopTask", "兑换竞技场通用道具"): {
        "kind": "bool",
        "help_text": "同时兑换第 6~7 格代码手册选择宝箱与企业装备熔炉",
    },
    ("ShopTask", "兑换废铁商店道具"): {
        "kind": "bool",
        "help_text": "按核心/遗骸双货币独立兑换珠宝、红球与合作宝箱",
    },
    ("ShopTask", "兑换躯体标签商店道具"): {
        "kind": "bool",
        "help_text": "检测到 40% SALE 高折扣标签商品时自动兑换",
    },
    # SocialRecruitTask
    ("SocialRecruitTask", "领取每日免费单抽"): {"kind": "bool"},
    ("SocialRecruitTask", "每日免费单抽后仍抽社交点"): {
        "kind": "bool",
        "help_text": "关闭时仅领完每日免费单抽即退出；开启后会额外抽 1 次社交点卡池",
    },
    ("SocialRecruitTask", "仅执行单抽 (10 社交点)"): {
        "kind": "bool",
        "help_text": "社交点卡池优先使用单抽（满足每日任务即可）",
        "depends_on": ("每日免费单抽后仍抽社交点", True),
    },
    ("SocialRecruitTask", "切换卡池最大翻页次数"): {
        "kind": "int",
        "min_val": 1,
        "max_val": 15,
        "step": 1,
    },
    # AdviseGiftTask
    ("AdviseGiftTask", "优先使用批量咨询"): {"kind": "bool"},
    ("AdviseGiftTask", "优先使用快速咨询"): {"kind": "bool"},
    ("AdviseGiftTask", "每日咨询最大处理人数"): {
        "kind": "int",
        "min_val": 1,
        "max_val": 20,
        "step": 1,
    },
    ("AdviseGiftTask", "顺带赠送 1 次好感礼物"): {
        "kind": "bool",
        "help_text": "手动咨询后额外赠送 1 次基础好感礼物",
        "safety_warn": "库存消耗提示：开启后将消耗背包内基础好感礼物道具完成日常赠送。",
    },
    # LoopRoomAndSyncTask
    ("LoopRoomAndSyncTask", "升级循环室"): {"kind": "bool"},
    ("LoopRoomAndSyncTask", "升级同步器"): {"kind": "bool"},
    ("LoopRoomAndSyncTask", "允许使用时间盒子道具"): {
        "kind": "bool",
        "help_text": "默认关闭，避免自动消耗囤积的资源箱子",
        "safety_warn": "资源箱消耗警告：开启后将自动消耗背包中囤积的时间资源盒子（信用点/战斗数据/核心尘箱）。",
    },
    # InterceptionTask
    ("InterceptionTask", "目标拦截模式"): {
        "kind": "choice",
        "choices": ("异常拦截战", "特殊拦截战"),
    },
    ("InterceptionTask", "特殊拦截战Boss"): {
        "kind": "choice",
        "choices": ("克拉肯", "镜像容器", "茵迪维利亚", "过激狂徒", "死神", "掘墓", "铁匠", "神罚", "嚣嘈", "古铁"),
        "editable_choice": True,
        "help_text": "异常拦截战目标 Boss 名称（支持直接选择或手动输入）",
    },
    ("InterceptionTask", "是否周一手操boss战"): {
        "kind": "bool",
        "help_text": "开启后每周一自动跳过拦截战，留给指挥官手动打满",
    },
    ("InterceptionTask", "每日最大挑战次数"): {
        "kind": "int",
        "min_val": 1,
        "max_val": 3,
        "step": 1,
    },
    ("InterceptionTask", "优先快速战斗"): {"kind": "bool"},
    # SimulationRoomTask
    ("SimulationRoomTask", "目标难度"): {
        "kind": "choice",
        "choices": ("难度 1", "难度 2", "难度 3", "难度 4", "难度 5"),
    },
    ("SimulationRoomTask", "目标区域"): {
        "kind": "choice",
        "choices": ("A", "B", "C"),
    },
    ("SimulationRoomTask", "满战力直接跳过增益选择"): {"kind": "bool"},
    ("SimulationRoomTask", "最大节点步数"): {
        "kind": "int",
        "min_val": 4,
        "max_val": 30,
        "step": 1,
    },
    # ArenaTask
    ("ArenaTask", "领取方舟排名奖励"): {
        "kind": "bool",
        "help_text": "进方舟时自动检测右上角排名图标红点，无红点 0 点击跳过",
    },
    ("ArenaTask", "收取特殊竞技场累积奖励"): {"kind": "bool"},
    ("ArenaTask", "特殊竞技场只领取奖励"): {
        "kind": "bool",
        "help_text": "关闭时将在领奖后自动打完 2 场特殊竞技场",
        "depends_on": ("收取特殊竞技场累积奖励", True),
    },
    ("ArenaTask", "执行新人竞技场免费挑战"): {"kind": "bool"},
    ("ArenaTask", "新人竞技场对手策略"): {
        "kind": "choice",
        "choices": ("固定最后一名", "战力压制优先"),
        "help_text": "战力压制优先：选低于「己方战力×系数」的对手，否则免费刷新",
        "depends_on": ("执行新人竞技场免费挑战", True),
    },
    ("ArenaTask", "新人竞技场优先对手位(1-3)"): {
        "kind": "int",
        "min_val": 1,
        "max_val": 3,
        "step": 1,
        "help_text": "固定位策略（或战力无法读取时的兜底）使用的对手槽位",
        "depends_on": ("执行新人竞技场免费挑战", True),
    },
    ("ArenaTask", "新人竞技场战力压制系数"): {
        "kind": "float",
        "min_val": 0.500,
        "max_val": 1.200,
        "step": 0.010,
        "decimals": 3,
        "help_text": "对手战力需低于 己方战力×系数（推荐 0.846）",
        "depends_on": ("新人竞技场对手策略", "战力压制优先"),
    },
    ("ArenaTask", "新人竞技场最大刷新次数"): {
        "kind": "int",
        "min_val": 0,
        "max_val": 20,
        "step": 1,
        "help_text": "仅使用免费刷新；若出现耗钻弹窗立刻中止",
        "depends_on": ("新人竞技场对手策略", "战力压制优先"),
    },
    ("ArenaTask", "新人竞技场最大免费次数"): {
        "kind": "int",
        "min_val": 1,
        "max_val": 5,
        "step": 1,
        "depends_on": ("执行新人竞技场免费挑战", True),
    },
    ("ArenaTask", "冠军竞技场自动应援"): {
        "kind": "bool",
        "help_text": "自动清理多页应援结果并给高支持率一侧应援",
    },
    # TribeTowerTask
    ("TribeTowerTask", "挑战无限之塔"): {"kind": "bool"},
    ("TribeTowerTask", "无限之塔爬塔次数"): {
        "kind": "int",
        "min_val": 1,
        "max_val": 10,
        "step": 1,
        "depends_on": ("挑战无限之塔", True),
    },
    ("TribeTowerTask", "挑战企业塔"): {"kind": "bool"},
    ("TribeTowerTask", "打满企业塔(每日3次)"): {
        "kind": "bool",
        "depends_on": ("挑战企业塔", True),
    },
    ("TribeTowerTask", "目标企业塔顺序"): {
        "kind": "str",
        "placeholder": "朝圣者,泰特拉,米西利斯,极乐净土",
        "depends_on": ("挑战企业塔", True),
    },
    ("TribeTowerTask", "单塔最大尝试次数"): {
        "kind": "int",
        "min_val": 1,
        "max_val": 10,
        "step": 1,
        "depends_on": ("挑战企业塔", True),
    },
    ("TribeTowerTask", "战败 1 次即切换下一座塔"): {
        "kind": "bool",
        "depends_on": ("挑战企业塔", True),
    },
    # CoopOperationTask
    ("CoopOperationTask", "目标难度"): {
        "kind": "choice",
        "choices": ("普通", "挑战"),
    },
    ("CoopOperationTask", "每日匹配次数"): {
        "kind": "int",
        "min_val": 1,
        "max_val": 3,
        "step": 1,
    },
    ("CoopOperationTask", "匹配等待超时(秒)"): {
        "kind": "float",
        "min_val": 10.0,
        "max_val": 180.0,
        "step": 5.0,
        "decimals": 1,
    },
    # SoloRaidTask
    ("SoloRaidTask", "每日最大扫荡次数"): {
        "kind": "int",
        "min_val": 1,
        "max_val": 3,
        "step": 1,
    },
    # UnionRaidTask
    ("UnionRaidTask", "每日出刀次数"): {
        "kind": "int",
        "min_val": 1,
        "max_val": 3,
        "step": 1,
    },
    # EventStoryTask
    ("EventStoryTask", "目标关卡编号"): {
        "kind": "str",
        "placeholder": "1-11",
        "help_text": "如 1-11 / 1-12；支持顺序识别与自动下滑定位",
    },
    ("EventStoryTask", "每日重复刷取次数"): {
        "kind": "int",
        "min_val": 1,
        "max_val": 10,
        "step": 1,
    },
    ("EventStoryTask", "优先使用快速战斗"): {"kind": "bool"},
    ("EventStoryTask", "顺带领取活动任务与签到"): {"kind": "bool"},
    ("EventStoryTask", "优先挑战困难模式"): {"kind": "bool"},
    ("EventStoryTask", "兑换活动商店道具"): {"kind": "bool"},
    ("EventStoryTask", "商店兑换高级招募券"): {
        "kind": "bool",
        "depends_on": ("兑换活动商店道具", True),
    },
    ("EventStoryTask", "商店兑换普通招募券"): {
        "kind": "bool",
        "depends_on": ("兑换活动商店道具", True),
    },
    ("EventStoryTask", "商店兑换红球箱(2H)"): {
        "kind": "bool",
        "depends_on": ("兑换活动商店道具", True),
    },
    ("EventStoryTask", "商店兑换红球"): {
        "kind": "bool",
        "depends_on": ("兑换活动商店道具", True),
    },
    ("EventStoryTask", "商店兑换信用点"): {
        "kind": "bool",
        "depends_on": ("兑换活动商店道具", True),
    },
    ("EventStoryTask", "挑战活动CHALLENGE关卡"): {"kind": "bool"},
    # DailyMissionTask
    ("DailyMissionTask", "同时领取每周任务奖励"): {"kind": "bool"},
    ("DailyMissionTask", "顺带领取反叛之路奖励"): {"kind": "bool"},
}

_TASK_INFO_CACHE: dict[type[Any], tuple[str, dict[str, Any]]] = {}


def get_default_config_dir() -> Path:
    """返回任务 JSON 配置所在目录（默认根目录 configs/，便于单测隔离替换）。"""
    return PROJECT_ROOT / "configs"


def get_task_class_for_key(task_key: str) -> type[Any] | None:
    """按流水线名称返回对应任务类；未匹配时返回 None。"""
    return TASK_CLASS_BY_KEY.get(str(task_key or ""))


def get_task_config_path(task_cls: type[Any], config_dir: Path | None = None) -> Path:
    """返回任务对应的持久化配置文件路径 `configs/<ClassName>.json`。"""
    base_dir = Path(config_dir) if config_dir is not None else get_default_config_dir()
    return base_dir / f"{task_cls.__name__}.json"


def _inspect_task_defaults(task_cls: type[Any]) -> tuple[str, dict[str, Any]]:
    """无写盘副作用地读取任务描述与 default_config（阻断 ok.BaseTask.load_config 落盘）。"""
    cached = _TASK_INFO_CACHE.get(task_cls)
    if cached is not None:
        desc, defaults = cached
        return desc, dict(defaults)

    class _DefaultsProbe(task_cls):  # type: ignore[valid-type, misc]
        def load_config(self) -> None:
            self.config = {}

        def enable(self) -> None:
            self._enabled = True

    probe = _DefaultsProbe()
    desc = str(getattr(probe, "description", "") or "").strip()
    defaults = dict(getattr(probe, "default_config", {}) or {})
    _TASK_INFO_CACHE[task_cls] = (desc, defaults)
    return desc, dict(defaults)


_TASK_USER_EXPLANATIONS: dict[str, str] = {
    "EquipmentUpgradeTask": (
        "从大厅进入物品栏装备页，使用低阶强化素材升级 1 次未满级装备以完成每日活跃任务。"
        "安全说明：仅使用低阶强化素材且绝不消耗珠宝、模块或高阶突破材料；无低阶可升级装备时自动跳过。"
    ),
    "LiberationTask": (
        "通过妮姬界面左上角进入更生馆，收取已完成的解放任务点数。"
        "安全说明：严格只领取已完成任务，绝不消耗珠宝刷新或更换任务；全部解放角色完成后可在日常列表中关闭。"
    ),
}


def get_task_description(task_cls: type[Any]) -> str:
    """读取任务的详细功能说明文本（含安全说明增强）。"""
    desc, _defaults = _inspect_task_defaults(task_cls)
    extra = _TASK_USER_EXPLANATIONS.get(getattr(task_cls, "__name__", ""))
    return extra or desc


def _build_spec(task_cls: type[Any], key: str, default: Any) -> ParamSpec:
    is_base = key in SHARED_BASE_KEYS
    meta = dict(BASE_PARAM_META.get(key, {})) if is_base else dict(TASK_PARAM_META.get((task_cls.__name__, key), {}))
    section: Literal["business", "advanced"] = meta.pop("section", "advanced" if is_base else "business")
    kind = meta.pop("kind", None)
    if kind is None:
        if isinstance(default, bool):
            kind = "bool"
        elif isinstance(default, int):
            kind = "int"
        elif isinstance(default, float):
            kind = "float"
        else:
            kind = "str"
    if kind == "int":
        meta.setdefault("min_val", 0)
        meta.setdefault("max_val", max(100, int(default) * 4 if isinstance(default, int) else 100))
        meta.setdefault("step", 1)
    elif kind == "float":
        meta.setdefault("min_val", 0.0)
        meta.setdefault("max_val", max(100.0, float(default) * 4.0 if isinstance(default, (int, float)) else 100.0))
        meta.setdefault("step", 0.1)
        meta.setdefault("decimals", 2)
    raw_dep = meta.get("depends_on")
    depends_on = (str(raw_dep[0]), raw_dep[1]) if isinstance(raw_dep, (tuple, list)) and len(raw_dep) == 2 else None
    return ParamSpec(
        key=key,
        default=default,
        kind=kind,
        choices=tuple(meta.get("choices") or ()),
        editable_choice=bool(meta.get("editable_choice", False)),
        min_val=meta.get("min_val"),
        max_val=meta.get("max_val"),
        step=meta.get("step"),
        decimals=int(meta.get("decimals", 2)),
        placeholder=str(meta.get("placeholder") or ""),
        help_text=str(meta.get("help_text") or ""),
        section=section,
        depends_on=depends_on,
        safety_warn=str(meta.get("safety_warn") or ""),
    )


def get_task_param_specs(task_cls: type[Any]) -> list[ParamSpec]:
    """返回指定任务的全部可调参数规范（业务参数在前，公共识别高级参数在后）。"""
    _desc, defaults = _inspect_task_defaults(task_cls)
    business_specs: list[ParamSpec] = []
    advanced_specs: list[ParamSpec] = []

    for key, val in defaults.items():
        if key in SHARED_BASE_KEYS:
            continue
        business_specs.append(_build_spec(task_cls, key, val))

    for key in SHARED_BASE_KEYS:
        if key in defaults:
            advanced_specs.append(_build_spec(task_cls, key, defaults[key]))

    return business_specs + advanced_specs


def coerce_param_value(spec: ParamSpec, raw: Any) -> Any:
    """按参数规范清洗并约束值类型与有效区间。"""
    if spec.kind == "bool":
        if isinstance(raw, str):
            return raw.strip().lower() not in ("false", "0", "no", "")
        return bool(raw)

    if spec.kind == "int":
        try:
            val = int(round(float(raw)))
        except (TypeError, ValueError):
            val = int(spec.default)
        if spec.min_val is not None:
            val = max(int(spec.min_val), val)
        if spec.max_val is not None:
            val = min(int(spec.max_val), val)
        return val

    if spec.kind == "float":
        try:
            val_f = float(raw)
        except (TypeError, ValueError):
            val_f = float(spec.default)
        if spec.min_val is not None:
            val_f = max(float(spec.min_val), val_f)
        if spec.max_val is not None:
            val_f = min(float(spec.max_val), val_f)
        return round(val_f, max(0, int(spec.decimals)))

    if spec.kind == "choice":
        txt = str(raw if raw is not None else spec.default).strip()
        if not spec.editable_choice and spec.choices and txt not in spec.choices:
            return str(spec.default)
        return txt if txt else str(spec.default)

    return "" if raw is None else str(raw).strip()


def load_task_config(
    task_cls: type[Any],
    *,
    live_task: Any = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """按 默认值 <- 磁盘 JSON <- 内存 live_task 的优先级合并读取当前参数。"""
    specs = get_task_param_specs(task_cls)
    values: dict[str, Any] = {spec.key: spec.default for spec in specs}

    cfg_path = get_task_config_path(task_cls, config_dir=config_dir)
    if cfg_path.exists():
        try:
            disk_data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            disk_data = None
        if isinstance(disk_data, dict):
            for spec in specs:
                if spec.key in disk_data:
                    values[spec.key] = coerce_param_value(spec, disk_data[spec.key])

    live_cfg = getattr(live_task, "config", None)
    if isinstance(live_cfg, MutableMapping):
        for spec in specs:
            if spec.key in live_cfg:
                values[spec.key] = coerce_param_value(spec, live_cfg[spec.key])

    return values


def save_task_config(
    task_cls: type[Any],
    values: dict[str, Any],
    *,
    live_task: Any = None,
    config_dir: Path | None = None,
) -> Path:
    """将调节后的参数原子写入 `configs/<TaskClassName>.json` 并同步到内存任务实例。"""
    specs = get_task_param_specs(task_cls)
    spec_map = {spec.key: spec for spec in specs}
    cfg_path = get_task_config_path(task_cls, config_dir=config_dir)

    merged: dict[str, Any] = {}
    if cfg_path.exists():
        try:
            existing = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                merged.update(existing)
        except (OSError, ValueError):
            pass

    for spec in specs:
        raw_val = values[spec.key] if spec.key in values else merged.get(spec.key, spec.default)
        merged[spec.key] = coerce_param_value(spec, raw_val)

    for k, v in values.items():
        if k not in spec_map:
            merged[k] = v

    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = cfg_path.with_name(f".{cfg_path.name}.{os.getpid()}.tmp")
    tmp_path.write_text(json.dumps(merged, ensure_ascii=False, indent=4), encoding="utf-8")
    os.replace(tmp_path, cfg_path)

    live_cfg = getattr(live_task, "config", None)
    if isinstance(live_cfg, MutableMapping):
        for spec in specs:
            target_val = merged[spec.key]
            try:
                if live_cfg.get(spec.key) != target_val:
                    live_cfg[spec.key] = target_val
            except Exception:
                try:
                    dict.__setitem__(live_cfg, spec.key, target_val)
                except Exception:
                    pass

    return cfg_path


def reset_task_config_defaults(
    task_cls: type[Any],
    *,
    live_task: Any = None,
    config_dir: Path | None = None,
) -> dict[str, Any]:
    """将指定任务的参数全部恢复为默认值并持久化保存。"""
    specs = get_task_param_specs(task_cls)
    defaults = {spec.key: spec.default for spec in specs}
    save_task_config(task_cls, defaults, live_task=live_task, config_dir=config_dir)
    return defaults
