"""网络慢时的等待设定：玩家在「设置」里自己调。

这里存四个数，「设置 → 游戏」可以改：

- 打开游戏最长等多久（秒）：等游戏视窗出现、等游戏能截图，各自最多等这么久
- 打开游戏没好再试几次：等太久时自动再等一轮（游戏已经开着就不会再开一次）
- 登录后等主页最长多久（秒）：按了 TOUCH TO START 之后等进主页
- 登录没进主页重试几次：连续这么多次没进主页，就取消这次一键日常/周常

另外提供可选的「速度档位」``speed_mode``（normal / fast / safe），
``wait_scale()`` 返回 1.0 / 0.75 / 1.35，调用方可用 ``scaled(setting)``
按档位等比缩放等待时长（仍会夹在 setting 允许范围内）。
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from pathlib import Path

from yes_nk.compat.safe_json import write_text_atomic

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = ROOT / "configs" / "wait_settings.json"


@dataclass(frozen=True)
class Setting:
    key: str
    title: str
    sub: str
    default: int
    low: int
    high: int
    unit: str  # 秒 or 次


START_TIMEOUT = Setting(
    "start_timeout",
    "打开游戏最长等多久",
    "等游戏视窗出现、等到能截图，各自最多等这么久",
    180,
    60,
    600,
    "秒",
)
START_RETRIES = Setting(
    "start_retries",
    "打开游戏没好，再等几轮",
    "等太久时自动再等一轮，游戏开着就不会再开一次",
    1,
    0,
    3,
    "次",
)
LOGIN_HOME_WAIT = Setting(
    "login_home_wait",
    "登录后等主页最长多久",
    "按了 TOUCH TO START 之后，最多等这么久进主页",
    300,
    120,
    900,
    "秒",
)
LOGIN_GIVE_UP = Setting(
    "login_give_up",
    "登录没进主页，重试几次",
    "连续这么多次没进主页，就取消这次一键日常/周常",
    3,
    1,
    10,
    "次",
)
SETTINGS = (START_TIMEOUT, START_RETRIES, LOGIN_HOME_WAIT, LOGIN_GIVE_UP)

SPEED_MODE_KEY = "speed_mode"
SPEED_MODES = ("normal", "fast", "safe")
WAIT_SCALES = {"normal": 1.0, "fast": 0.75, "safe": 1.35}
DEFAULT_SPEED_MODE = "normal"


def _read() -> dict:
    try:
        saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


def clamp(setting: Setting, value) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return setting.default
    return max(setting.low, min(setting.high, number))


def saved(setting: Setting) -> int | None:
    """The player's own value, or None when they never changed it."""
    value = _read().get(setting.key)
    return None if value is None else clamp(setting, value)


def get(setting: Setting) -> int:
    """Read from the file each time: 设置 may have changed it since the last start."""
    value = saved(setting)
    return setting.default if value is None else value


def set_values(values: dict[Setting, int]) -> None:
    current = _read()
    for setting, value in values.items():
        current[setting.key] = clamp(setting, value)
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(SETTINGS_FILE, json.dumps(current, ensure_ascii=False))
    except OSError as exc:
        logger.warning(f"wait settings: not saved ({exc})")


def speed_mode() -> str:
    value = str(_read().get(SPEED_MODE_KEY) or DEFAULT_SPEED_MODE).strip().lower()
    return value if value in WAIT_SCALES else DEFAULT_SPEED_MODE


def set_speed_mode(mode: str) -> str:
    resolved = str(mode or "").strip().lower()
    if resolved not in WAIT_SCALES:
        resolved = DEFAULT_SPEED_MODE
    current = _read()
    current[SPEED_MODE_KEY] = resolved
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(SETTINGS_FILE, json.dumps(current, ensure_ascii=False))
    except OSError as exc:
        logger.warning(f"wait settings: speed mode not saved ({exc})")
    return resolved


def wait_scale(mode: str | None = None) -> float:
    """Multiplier for the configured wait times: normal 1.0, fast 0.75, safe 1.35."""
    resolved = speed_mode() if mode is None else str(mode or "").strip().lower()
    return WAIT_SCALES.get(resolved, 1.0)


def scaled(setting: Setting, mode: str | None = None) -> int:
    """``get(setting)`` multiplied by the speed profile, still clamped to its range."""
    base = get(setting) * wait_scale(mode)
    return max(setting.low, min(setting.high, int(round(base))))


__all__ = [
    "DEFAULT_SPEED_MODE",
    "LOGIN_GIVE_UP",
    "LOGIN_HOME_WAIT",
    "SETTINGS",
    "SETTINGS_FILE",
    "SPEED_MODES",
    "SPEED_MODE_KEY",
    "START_RETRIES",
    "START_TIMEOUT",
    "Setting",
    "WAIT_SCALES",
    "clamp",
    "get",
    "saved",
    "scaled",
    "set_speed_mode",
    "set_values",
    "speed_mode",
    "wait_scale",
]
