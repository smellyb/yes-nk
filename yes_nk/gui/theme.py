"""YES-NK 桌面客户端视觉设计系统与主题令牌（完全对齐 YES-BD2 `淡紫 / 深色` oink-ui 规范）。

包含两套对称色板：
- LIGHT ("淡紫"): #F4F3F9 画布 / #EEECF6 圆角侧边栏 / #FFFFFF 浮起卡片 / #7467C4 淡紫主色
- DARK  ("深色"): #16151D 紫黑画布 / #2B2A37 圆角侧边栏 / #23222E 浮起卡片 / #7467C4 主色

同时保留 `LIGHT_TOKENS`、`DARK_TOKENS`、`SHAPES`、`get_tokens()`、`build_shell_qss()` 以兼容
尚未迁移的旧版宿主模块。
"""

from __future__ import annotations

from collections.abc import Callable
import functools
import types
from typing import Any
import weakref

from PySide6.QtCore import QObject
from PySide6.QtGui import QColor, QFont

try:
    from shiboken6 import isValid as _qt_is_valid
except Exception:  # pragma: no cover - fallback when shiboken6 is unavailable
    def _qt_is_valid(_obj: Any) -> bool:
        return True


def _mix_hex(colour: str, base: str, amount: float) -> str:
    """将 ``colour`` 以 ``amount`` 不透明度叠在 ``base`` 上，返回 #RRGGBB。"""
    top = colour.lstrip("#")
    bot = base.lstrip("#")
    tr, tg, tb = int(top[0:2], 16), int(top[2:4], 16), int(top[4:6], 16)
    br, bg, bb = int(bot[0:2], 16), int(bot[2:4], 16), int(bot[4:6], 16)
    r = round(br + (tr - br) * amount)
    g = round(bg + (tg - bg) * amount)
    b = round(bb + (tb - bb) * amount)
    return f"#{r:02X}{g:02X}{b:02X}"


KINDS = ("claim", "fight", "grow", "trade", "week", "map", "plain")

_LAV = "#7467C4"
_LAV_SOFT = "#EFEDF6"

LIGHT: dict[str, str] = {
    "bg": "#F4F3F9",
    "side": "#EEECF6",
    "side_line": "transparent",
    "card": "#FFFFFF",
    "card_line": "#FFFFFF",
    "inset": "#F6F5FA",
    "line": "#EEECF6",
    "line2": "#DEDBEA",
    "track": "#EEECF6",
    "well": "#ECEAF3",
    "well2": "#DCD9E8",
    "raised": "#FFFFFF",
    "knob": "#FFFFFF",
    "fill": "#ECEAF3",
    "fill_hover": "#DCD9E8",
    "inverse": "#1F1D29",
    "on_inverse": "#F4F3F9",
    "hair": _mix_hex("#1F1D29", "#FFFFFF", 0.08),
    "hair2": _mix_hex("#1F1D29", "#FFFFFF", 0.16),
    "ink": "#1F1D29",
    "ink2": "#4A4759",
    "ink3": "#5C596B",
    "primary": _LAV,
    "primary_hover": "#675AB5",
    "on_primary": "#FFFFFF",
    "ghost_ink": "#5B4FB0",
    "ghost_line": "#DEDBEA",
    "accent": _LAV,
    "accent_soft": _LAV_SOFT,
    "on_accent": "#FFFFFF",
    "run": _LAV,
    "run_bar": _LAV,
    "ok": "#2E7A70",
    "ok_soft": "#E4F1EF",
    "warn": "#B98012",
    "warn_soft": "#FAF0D7",
    "bad": "#D4788C",
    "bad_soft": "#FAEBEF",
    "skip": "#C9C5D8",
    "el_fire": "#E0653A",
    "el_water": "#3D8FE0",
    "el_wind": "#3BAF6A",
    "el_light": "#D9A520",
    "el_dark": "#9A5BD6",
    "done_line": "#FFFFFF",
    "shot": "#1B1A26",
    "shadow": "#4A3F8C",
    "nav_icon": "#4F4B60",
    "nav_on": "#FFFFFF",
    "nav_on_line": "transparent",
    "nav_on_ink": "#1F1D29",
    "nav_on_icon": "#FFFFFF",
    "nav_on_circle": _LAV,
    "ring": "#DEDBEA",
    "badge": _LAV_SOFT,
    "badge_ink": "#5C596B",
    "badge_on": _LAV_SOFT,
    "badge_on_ink": "#5B4FB0",
    "badge_run": _LAV_SOFT,
    "badge_run_ink": _LAV,
    "badge_ok": "#E4F1EF",
    "badge_must": "#FAEBEF",
    "badge_must_ink": "#BF5F78",
    "box": "#FFFFFF",
    "box_line": "#FFFFFF",
    "row_on": _LAV_SOFT,
    "row_on_bar": "transparent",
    "pill": "#F1EFF7",
    "pill_line": "#F1EFF7",
    "pill_run": _LAV_SOFT,
    "pill_run_ink": _LAV,
    "tag": _LAV_SOFT,
    "tag_ink": _LAV,
    "dish_on_line": "transparent",
    "dish_badge": _LAV,
    "dish_badge_ink": "#FFFFFF",
    "map_done": _LAV,
    "today": _LAV_SOFT,
    "today_ink": _LAV,
    "pick": _LAV,
    "pick_bg": _LAV_SOFT,
    "slime_yellow": "#D9A521",
    "slime_blue": "#4C8FD6",
    "slime_red": "#D2605C",
    **{f"kind_{kind}": _LAV for kind in KINDS},
    **{f"kind_{kind}_bg": _LAV_SOFT for kind in KINDS},
}

_NIGHT = "#7467C4"
_NIGHT_CARD = "#23222E"
_NIGHT_SOFT = "#2C2A3B"

DARK: dict[str, str] = {
    "bg": "#16151D",
    "side": "#2B2A37",
    "side_line": "transparent",
    "card": _NIGHT_CARD,
    "card_line": _NIGHT_CARD,
    "inset": "#1E1D27",
    "line": "#2B2A37",
    "line2": "#383646",
    "track": "#2B2A37",
    "well": "#1A1922",
    "well2": "#3A3849",
    "raised": "#3A3849",
    "knob": "#FFFFFF",
    "fill": "#33313F",
    "fill_hover": "#3F3D4D",
    "inverse": "#ECEAF4",
    "on_inverse": "#1F1D29",
    "hair": _mix_hex("#FFFFFF", _NIGHT_CARD, 0.08),
    "hair2": _mix_hex("#FFFFFF", _NIGHT_CARD, 0.16),
    "ink": "#ECEAF4",
    "ink2": "#B5B2C4",
    "ink3": "#9B98AD",
    "primary": _NIGHT,
    "primary_hover": "#8A80D8",
    "on_primary": "#FFFFFF",
    "ghost_ink": "#B4ABF6",
    "ghost_line": "#383646",
    "accent": _NIGHT,
    "accent_soft": _NIGHT_SOFT,
    "on_accent": "#FFFFFF",
    "run": "#B4ABF6",
    "run_bar": _NIGHT,
    "ok": "#93CFC5",
    "ok_soft": "#1F3534",
    "warn": "#E3B04B",
    "warn_soft": _mix_hex("#E3B04B", _NIGHT_CARD, 0.16),
    "bad": "#D4788C",
    "bad_soft": _mix_hex("#D4788C", _NIGHT_CARD, 0.16),
    "skip": "#4C4A5B",
    "el_fire": "#E0653A",
    "el_water": "#3D8FE0",
    "el_wind": "#3BAF6A",
    "el_light": "#D9A520",
    "el_dark": "#9A5BD6",
    "done_line": _NIGHT_CARD,
    "shot": "#0E0D13",
    "shadow": "#000000",
    "nav_icon": "#C6C3D5",
    "nav_on": _NIGHT_CARD,
    "nav_on_line": "transparent",
    "nav_on_ink": "#ECEAF4",
    "nav_on_icon": "#FFFFFF",
    "nav_on_circle": _NIGHT,
    "ring": "#383646",
    "badge": _NIGHT_SOFT,
    "badge_ink": "#9B98AD",
    "badge_on": _NIGHT_SOFT,
    "badge_on_ink": "#B4ABF6",
    "badge_run": _NIGHT_SOFT,
    "badge_run_ink": "#B4ABF6",
    "badge_ok": "#1F3534",
    "badge_must": _mix_hex("#D4788C", _NIGHT_CARD, 0.18),
    "badge_must_ink": "#E597A8",
    "box": _NIGHT_CARD,
    "box_line": _NIGHT_CARD,
    "row_on": _NIGHT_SOFT,
    "row_on_bar": "transparent",
    "pill": "#262532",
    "pill_line": "#262532",
    "pill_run": _NIGHT_SOFT,
    "pill_run_ink": "#B4ABF6",
    "tag": _NIGHT_SOFT,
    "tag_ink": "#B4ABF6",
    "dish_on_line": "transparent",
    "dish_badge": _NIGHT,
    "dish_badge_ink": "#FFFFFF",
    "map_done": _NIGHT,
    "today": _NIGHT_SOFT,
    "today_ink": "#B4ABF6",
    "pick": _NIGHT,
    "pick_bg": _NIGHT_SOFT,
    "slime_yellow": "#E3B04B",
    "slime_blue": "#6BA6E6",
    "slime_red": "#E07B77",
    **{f"kind_{kind}": "#9A8FEA" for kind in KINDS},
    **{f"kind_{kind}_bg": _NIGHT_SOFT for kind in KINDS},
}

# 向后兼容旧版导出名
LIGHT_TOKENS: dict[str, str] = LIGHT
DARK_TOKENS: dict[str, str] = DARK

SIZES: dict[str, int] = {
    "control_sm": 28,
    "control_md": 32,
    "control_lg": 38,
    "corner_small": 8,
    "corner_report": 4,
    "check": 22,
    "toggle_w": 44,
    "toggle_h": 26,
    "toggle_sm_w": 36,
    "toggle_sm_h": 22,
    "slider_track": 6,
    "slider_knob": 18,
    "gap_xs": 4,
    "gap_sm": 8,
    "gap_md": 12,
    "gap_lg": 16,
    "text_xs": 11,
    "text_sm": 12,
    "text_md": 13,
    "text_lg": 14,
}


def size(name: str) -> int:
    """读取统一设计语言尺寸令牌（px）。"""
    return SIZES[name]


SHADOW_MARGINS: tuple[int, int, int, int] = (6, 3, 6, 10)
BOLD_MIN_PX: int = 20

SHAPES: dict[str, int | float | bool] = {
    "card": 20,
    "button": 0,
    "inset": 14,
    "scale": 2.6,
    "round_icons": True,
    "side_inset": 10,
    "side_width": 216,
    "control_sm": 28,
    "control_md": 32,
    "control_lg": 38,
    "shadow": 0.11,
}


def shape(name: str) -> Any:
    return SHAPES[name]


def radius() -> int:
    """卡片与框体的圆角半径。"""
    return int(shape("card"))


def corner(base: float, cap: float | None = None) -> float:
    """将小圆角基准值缩放到当前圆润设计语言。"""
    value = base * float(shape("scale"))
    return min(value, cap) if cap is not None else value


def seg_item_radius(height: float) -> float:
    """分段器内选中胶囊的圆角半径。"""
    return min(13.0, height / 2) if shape("button") == 0 else 4.0


def body_weight() -> QFont.Weight:
    """正文字重：Windows UI 字体使用 Normal (400) 以保持笔画均匀。"""
    return QFont.Weight.Normal


def strong(font: QFont, digits: bool = False) -> QFont:
    """仅当像素字号 >= BOLD_MIN_PX (20px) 或纯数字/拉丁指标时才启用粗体。"""
    px = font.pixelSize()
    if px <= 0:
        px = round(font.pointSizeF() * 96 / 72)
    font.setBold(bool(digits or px >= BOLD_MIN_PX))
    return font


def body_font(base: QFont) -> QFont:
    """返回使用正文字重拷贝的 QFont。"""
    font = QFont(base)
    font.setWeight(body_weight())
    return font


_mode: str = "light"


def is_dark() -> bool:
    """当前是否处于深色主题。"""
    if _mode == "dark":
        return True
    if _mode == "light":
        return False
    try:
        from qfluentwidgets import isDarkTheme

        return bool(isDarkTheme())
    except Exception:
        return False


def isDarkTheme() -> bool:  # noqa: N802 - 对齐 qfluentwidgets / YES-BD2 调用习惯
    return is_dark()


def current_mode() -> str:
    """返回当前主题模式：``'light'`` 或 ``'dark'``（若为 auto 则返回其原值）。"""
    return _mode


def theme_mode() -> str:
    return current_mode()


def tokens(mode: str | None = None) -> dict[str, str]:
    if mode is None:
        return DARK if is_dark() else LIGHT
    return DARK if mode == "dark" else LIGHT


def get_tokens(mode: str = "light") -> dict[str, str]:
    """返回指定主题（light=淡紫, dark=深色）的色板字典（向后兼容接口）。"""
    return DARK_TOKENS if mode == "dark" else LIGHT_TOKENS


def color(name: str, alpha: float | None = None) -> QColor:
    """返回当前主题下的 ``QColor``；可选设置 0..1 透明度。"""
    value = QColor(tokens()[name])
    if alpha is not None:
        value.setAlphaF(max(0.0, min(1.0, float(alpha))))
    return value


def kind_colours(kind: str) -> tuple[QColor, QColor]:
    """返回任务分类对应的（前景色, 圆形底色）。"""
    if kind not in KINDS:
        kind = "plain"
    return color(f"kind_{kind}"), color(f"kind_{kind}_bg")


def rgba(name: str, alpha: float, mode: str | None = None) -> str:
    value = QColor(tokens(mode)[name])
    return f"rgba({value.red()},{value.green()},{value.blue()},{alpha:.3f})"


class _ThemeWatcher(QObject):
    """主题切换完成后通知所有已注册的组件/页面回调（弱引用避免关闭后内存与样式表泄漏）。"""

    def __init__(self) -> None:
        super().__init__()
        self._entries: list[tuple[int, Any, str, Any]] = []
        self._next_token: int = 0
        self._last_state: tuple[str, bool] | None = None
        try:
            from qfluentwidgets import qconfig

            qconfig.themeChangedFinished.connect(self._on_qconfig_finished)
        except Exception:
            pass

    @property
    def _callbacks(self) -> list[tuple[object, Callable[[], None]]]:
        live: list[tuple[object, Callable[[], None]]] = []
        for _token, owner_ref, kind, target in list(self._entries):
            owner, fn = self._resolve(owner_ref, kind, target)
            if owner is not None and fn is not None:
                live.append((owner, fn))
        return live

    def add(self, owner: Any, callback: Callable[[], None]) -> None:
        self._next_token += 1
        token = self._next_token
        try:
            owner_ref: Any = weakref.ref(owner, functools.partial(self._drop_token_ref, token))
        except TypeError:
            owner_ref = owner

        if getattr(callback, "__self__", None) is owner and isinstance(
            getattr(callback, "__name__", None), str
        ):
            kind, target = "attr", callback.__name__
        elif isinstance(callback, types.MethodType):
            kind, target = "weak_method", weakref.WeakMethod(callback)
        else:
            kind, target = "fn", callback

        self._entries.append((token, owner_ref, kind, target))
        try:
            owner.destroyed.connect(functools.partial(self._drop_token, token))
        except Exception:
            pass

    def _drop_token(self, token: int, *_args: Any) -> None:
        self._entries = [e for e in self._entries if e[0] != token]

    def _drop_token_ref(self, token: int, _ref: Any) -> None:
        self._drop_token(token)

    def _drop(self, owner: Any) -> None:
        kept: list[tuple[int, Any, str, Any]] = []
        for entry in self._entries:
            obj = entry[1]() if isinstance(entry[1], weakref.ReferenceType) else entry[1]
            if obj is not None and obj is not owner:
                kept.append(entry)
        self._entries = kept

    @staticmethod
    def _resolve(owner_ref: Any, kind: str, target: Any) -> tuple[Any, Callable[[], None] | None]:
        owner = owner_ref() if isinstance(owner_ref, weakref.ReferenceType) else owner_ref
        if owner is None:
            return None, None
        if isinstance(owner, QObject) and not _qt_is_valid(owner):
            return None, None
        if kind == "attr":
            fn = getattr(owner, target, None)
            return owner, fn if callable(fn) else None
        if kind == "weak_method":
            fn = target()
            return owner, fn if callable(fn) else None
        return owner, target if callable(target) else None

    def _on_qconfig_finished(self) -> None:
        try:
            from qfluentwidgets import isDarkTheme as _q_is_dark

            q_dark = bool(_q_is_dark())
        except Exception:
            return
        if self._last_state is not None and self._last_state[1] == q_dark:
            return
        global _mode
        _mode = "dark" if q_dark else "light"
        self._fire()

    def _fire(self) -> None:
        self._last_state = (_mode, is_dark())
        dead_tokens: set[int] = set()
        for token, owner_ref, kind, target in list(self._entries):
            owner, fn = self._resolve(owner_ref, kind, target)
            if owner is None or fn is None:
                dead_tokens.add(token)
                continue
            try:
                fn()
            except RuntimeError:
                dead_tokens.add(token)
                continue
        if dead_tokens:
            self._entries = [e for e in self._entries if e[0] not in dead_tokens]


_watcher: _ThemeWatcher | None = None


def on_theme_changed(owner: Any, callback: Callable[[], None]) -> None:
    global _watcher
    if _watcher is None:
        _watcher = _ThemeWatcher()
    _watcher.add(owner, callback)


def sync_fluent_accent() -> None:
    """将 Fluent 内置控件强调色同步为淡紫主色。"""
    try:
        from qfluentwidgets import setThemeColor

        setThemeColor(QColor(tokens()["primary"]), lazy=True)
    except Exception:
        pass


def set_theme(mode: str) -> None:
    """切换并广播当前主题（``'light'`` / ``'dark'`` / ``'auto'``）。"""
    global _mode
    normalized = mode if mode in ("light", "dark", "auto") else "light"
    changed = normalized != _mode
    _mode = normalized
    if _watcher is not None and changed:
        _watcher._last_state = (_mode, is_dark())
    try:
        from qfluentwidgets import Theme, qconfig, setTheme

        target = {"light": Theme.LIGHT, "dark": Theme.DARK}.get(normalized, Theme.AUTO)
        if qconfig.themeMode.value != target:
            setTheme(target, save=False, lazy=True)
    except Exception:
        pass
    sync_fluent_accent()
    if _watcher is not None and changed:
        _watcher._fire()


def set_theme_mode(mode: str) -> None:
    set_theme(mode)


def toggle_dark() -> None:
    set_theme("light" if is_dark() else "dark")


_STYLE_SHEET_CACHE: dict[tuple[Any, ...], str] = {}


def style_sheet(mode: str | None = None) -> str:
    """生成与 YES-BD2 ``theme.style_sheet()`` 一致的现代化组件样式表（按模式/形状/尺寸缓存）。"""
    t = tokens(mode)
    cache_key = (
        "dark" if t is DARK else "light",
        tuple(SHAPES.items()),
        tuple(SIZES.items()),
    )
    cached = _STYLE_SHEET_CACHE.get(cache_key)
    if cached is not None:
        return cached
    z = SIZES
    inset = int(shape("inset"))
    pill = shape("button") == 0
    button, button_lg, button_sm = (16, 19, 14) if pill else (shape("button"),) * 3
    seg, seg_item = (16, 13) if pill else (shape("button"), 4)
    side_bg = "transparent" if shape("side_inset") else t["side"]
    weight_rule = " font-weight: 400;"
    secondary = (
        f"background: {t['fill']}; color: {t['ink']}; border: none;"
        if pill
        else f"background: {t['card']}; color: {t['ink']}; border: 1px solid {t['line2']};"
    )
    sheet = f"""
QWidget#shellPage, QWidget#shellView {{ background: {t["bg"]}; }}
QAbstractScrollArea[shell="true"] {{ background: {t["bg"]}; border: none; }}
QWidget#shellSide {{ background: {side_bg}; border-right: 1px solid {t["side_line"]}; }}
QLabel {{ color: {t["ink"]}; background: transparent;{weight_rule} }}
QLabel[role="h1"] {{ font-size: 23px; font-weight: 700; }}
QLabel[role="h2"] {{ font-size: 15px; font-weight: 400; }}
QLabel[role="h3"] {{ font-size: 14px; font-weight: 400; }}
QLabel[role="sub"] {{ color: {t["ink2"]}; font-size: 13px; }}
QLabel[role="muted"] {{ color: {t["ink3"]}; font-size: 12px; }}
QLabel[role="muted"][tone="bad"] {{ color: {t["badge_must_ink"]}; }}
QLabel[role="eyebrow"] {{ color: {t["ink3"]}; font-size: 12px; }}
QLabel[role="guide"] {{ font-size: 16px; }}
QLabel[role="guide_note"] {{ color: {t["ink2"]}; font-size: 15px; }}
QLabel[role="card_title"] {{ font-size: 17px; font-weight: 400; }}
QLabel[role="card_desc"] {{ color: {t["ink2"]}; font-size: 13px; }}
QLabel[role="pill"][tone="must"] {{ color: {t["badge_must_ink"]}; background: {t["badge_must"]}; border-color: {t["badge_must"]}; }}
QLabel[role="big"] {{ font-size: 26px; font-weight: 700; }}
QLabel[role="huge"] {{ font-size: 30px; font-weight: 700; }}
QLabel[role="big"][tone="ok"] {{ color: {t["ok"]}; }}
QLabel[role="big"][tone="bad"] {{ color: {t["bad"]}; }}
QLabel[role="big"][tone="warn"] {{ color: {t["warn"]}; }}
QLabel[role="big"][tone="run"] {{ color: {t["run"]}; }}
QLabel[role="ok"] {{ color: {t["ok"]}; }}
QLabel[role="bad"] {{ color: {t["bad"]}; }}
QLabel[role="warn"] {{ color: {t["warn"]}; }}
QLabel[role="pill"] {{ color: {t["ink2"]}; background: {t["pill"]}; border: 1px solid {t["pill_line"]};
    border-radius: 11px; padding: 2px 10px; font-size: 12px; }}
QLabel[role="pill"][tone="ok"] {{ color: {t["ok"]}; background: {t["ok_soft"]}; border-color: {t["ok_soft"]}; }}
QLabel[role="pill"][tone="run"] {{ color: {t["pill_run_ink"]}; background: {t["pill_run"]}; border-color: {t["pill_run"]}; }}
QLabel[role="pill"][tone="warn"] {{ color: {t["warn"]}; background: {t["warn_soft"]}; border-color: {t["warn_soft"]}; }}
QLabel[role="pill"][tone="bad"] {{ color: {t["bad"]}; background: {t["bad_soft"]}; border-color: {t["bad_soft"]}; }}
QLabel[role="pill"][tone="ok"], QLabel[role="pill"][tone="run"], QLabel[role="pill"][tone="warn"],
QLabel[role="pill"][tone="bad"] {{ padding-left: 20px; }}
QFrame[alert="warn"] {{ background: {t["warn_soft"]}; border: none; border-radius: {inset}px; }}
QFrame[alert="bad"] {{ background: {t["bad_soft"]}; border: none; border-radius: {inset}px; }}
QFrame[alert="ok"] {{ background: {t["ok_soft"]}; border: none; border-radius: {inset}px; }}
QFrame[alert="info"] {{ background: {t["accent_soft"]}; border: none; border-radius: {inset}px; }}
QLabel[role="tag"] {{ color: {t["tag_ink"]}; background: {t["tag"]}; border-radius: 3px;
    padding: 0px 5px; font-size: 11px; }}

QFrame[card="true"] {{ background: transparent; border: none; }}
QFrame[box="true"] {{ background: {t["box"]}; border: 1px solid {t["box_line"]}; border-radius: {inset}px; }}
QFrame[inset="true"] {{ background: {t["inset"]}; border: none; border-radius: {inset}px; }}
QFrame[inset="true"][outlined="true"] {{ border: 1px solid transparent; }}
QFrame[inset="true"][outlined="true"][bad="true"] {{ border: 1px solid {t["bad"]}; }}
QFrame[sep="true"] {{ background: {t["line"]}; border: none; max-height: 1px; min-height: 1px; }}

QPushButton {{ font-size: {z["text_md"]}px; border-radius: {button}px; min-height: {z["control_md"]}px;
    max-height: {z["control_md"]}px; padding: 0px 14px; }}
QPushButton[kind="primary"] {{ background: {t["primary"]}; color: {t["on_primary"]}; border: none; }}
QPushButton[kind="primary"]:hover {{ background: {t["primary_hover"]}; }}
QPushButton[kind="primary"]:disabled {{ background: {t["line2"]}; color: {t["ink3"]}; }}
QPushButton[kind="secondary"] {{ {secondary} }}
QPushButton[kind="secondary"]:hover {{ background: {t["fill_hover"] if pill else t["inset"]}; }}
QPushButton[kind="secondary"]:disabled {{ color: {t["ink3"]}; }}
QPushButton[kind="ghost"] {{ background: {t["accent_soft"] if pill else "transparent"}; color: {t["ghost_ink"]};
    border: 1px solid {"transparent" if pill else t["ghost_line"]}; }}
QPushButton[kind="ghost"]:hover {{ background: {rgba("ink", 0.06, mode)}; }}
QPushButton[kind="ghost"]:disabled {{ color: {t["ink3"]}; }}
QPushButton[kind="danger"] {{ background: {t["card"]}; color: {t["bad"]}; border: 1px solid {t["line2"]}; }}
QPushButton[kind="danger"]:hover {{ background: {t["bad_soft"]}; }}
QPushButton[kind="icon"] {{ background: transparent; border: 1px solid {t["line2"]}; padding: 0px;
    min-width: 32px; max-width: 32px; }}
QPushButton[kind="icon"]:hover {{ background: {rgba("ink", 0.06, mode)}; }}
QPushButton[kind="flat"] {{ background: transparent; border: none; color: {t["ink2"]}; padding: 0px 6px; }}
QPushButton[kind="flat"]:hover {{ color: {t["ink"]}; }}
QPushButton[kind="chip"] {{ background: transparent; color: {t["ink2"]}; border: 1px solid transparent; padding: 0px 8px; }}
QPushButton[kind="chip"]:hover {{ background: {t["accent_soft"]}; color: {t["accent"]}; border: 1px solid {t["accent"]}; }}
QPushButton[size="lg"] {{ min-height: {z["control_lg"]}px; max-height: {z["control_lg"]}px; font-size: {z["text_lg"]}px; padding: 0px 18px;
    border-radius: {button_lg}px; }}
QPushButton[size="sm"] {{ min-height: {z["control_sm"]}px; max-height: {z["control_sm"]}px; font-size: {z["text_sm"]}px; padding: 0px 10px;
    border-radius: {button_sm}px; }}
QPushButton[corner="small"] {{ border-radius: {z["corner_report"]}px; }}
QFrame[alert][corner="small"] {{ border-radius: {z["corner_report"]}px; }}

QFrame[segmented="true"] {{ background: {t["well"]}; border: none; border-radius: {seg}px; }}
QPushButton[seg="true"] {{ background: transparent; color: {t["ink2"]}; border: none; border-radius: {seg_item}px;
    min-height: {z["control_md"] - 6}px; max-height: 999px; padding: 0px 12px; font-size: {z["text_sm"]}px; }}
QPushButton[seg="true"]:hover {{ color: {t["ink"]}; }}
QPushButton[seg="true"]:checked {{ background: transparent; color: {t["ink"]};
    border: 1px solid transparent; }}
QPushButton[seg="true"][segAccent="true"]:checked {{ color: {t["on_accent"]}; }}

QFrame[stepper="true"] {{ background: {t["well"]}; border: none; border-radius: {z["control_md"] // 2}px; }}
QPushButton[kind="stepper"] {{ background: transparent; border: none; padding: 0px;
    min-width: {z["control_md"] - 6}px; max-width: {z["control_md"] - 6}px; min-height: {z["control_md"] - 6}px;
    max-height: {z["control_md"] - 6}px; border-radius: {(z["control_md"] - 6) // 2}px; }}
QPushButton[kind="stepper"]:hover {{ background: {t["raised"]}; }}
QLineEdit#stepperEdit {{ background: transparent; border: none; color: {t["ink"]}; font-size: {z["text_lg"]}px;
    selection-background-color: {t["accent_soft"]}; selection-color: {t["ink"]}; }}
QPushButton[kind="select"] {{ background: {t["fill"]}; color: {t["ink"]}; border: none;
    padding: 0px 36px 0px 14px; text-align: left; }}
QPushButton[kind="select"]:hover {{ background: {t["fill_hover"]}; }}

QToolTip {{ color: {t["on_inverse"]}; background: {t["inverse"]}; border: none; border-radius: 8px;
    padding: 5px 9px; }}
"""
    _STYLE_SHEET_CACHE[cache_key] = sheet
    return sheet


def build_shell_qss(mode: str = "light") -> str:
    """生成兼容旧版 `desktop_client.py` 与新版控件的 PySide6 全局样式表。"""
    t = get_tokens(mode)
    z = SIZES
    card_r = int(SHAPES["card"])
    inset_r = int(SHAPES["inset"])
    sm_h = z["control_sm"]
    md_h = z["control_md"]
    lg_h = z["control_lg"]
    return f"""
QMainWindow, QWidget#ShellRoot {{
    background-color: {t["bg"]};
    color: {t["ink"]};
    font-family: "Segoe UI", "Microsoft YaHei UI", "Microsoft JhengHei UI", sans-serif;
    font-size: 13px;
}}
QWidget {{
    color: {t["ink"]};
    font-family: "Segoe UI", "Microsoft YaHei UI", "Microsoft JhengHei UI", sans-serif;
    font-size: 13px;
}}
QFrame#ShellSidebar {{
    background-color: {t["side"]};
    border: none;
    border-radius: {card_r}px;
}}
QFrame#StatusFooter {{
    background-color: {t["card"]};
    border: none;
    border-radius: {inset_r}px;
}}
QFrame[card="true"] {{
    background-color: {t["card"]};
    border: 1px solid {t["line"]};
    border-radius: {card_r}px;
}}
QFrame[card="true"][customPaint="true"] {{
    background-color: transparent;
    border: none;
}}
QFrame[inset="true"] {{
    background-color: {t["inset"]};
    border: none;
    border-radius: {inset_r}px;
}}
QFrame[sep="true"] {{
    background-color: {t["line"]};
    border: none;
    min-height: 1px;
    max-height: 1px;
}}
QFrame[segmented="true"] {{
    background-color: {t["well"]};
    border: none;
    border-radius: {md_h // 2}px;
}}
QLabel {{
    background: transparent;
    color: {t["ink"]};
    font-weight: 400;
}}
QLabel[role="h1"] {{
    font-size: 23px;
    font-weight: 700;
    color: {t["ink"]};
}}
QLabel[role="h2"] {{
    font-size: 15px;
    font-weight: 400;
    color: {t["ink"]};
}}
QLabel[role="h3"] {{
    font-size: 14px;
    font-weight: 400;
    color: {t["ink"]};
}}
QLabel[role="huge"] {{
    font-size: 28px;
    font-weight: 700;
    color: {t["ink"]};
}}
QLabel[role="big"] {{
    font-size: 24px;
    font-weight: 700;
    color: {t["ink"]};
}}
QLabel[role="sub"] {{
    font-size: 13px;
    color: {t["ink2"]};
}}
QLabel[role="muted"] {{
    font-size: 12px;
    color: {t["ink3"]};
}}
QLabel[role="eyebrow"] {{
    font-size: 12px;
    color: {t["ink3"]};
}}
QLabel[role="ok"] {{
    color: {t["ok"]};
}}
QLabel[role="warn"] {{
    color: {t["warn"]};
}}
QLabel[role="bad"] {{
    color: {t["bad"]};
}}
QPushButton {{
    background-color: {t["fill"]};
    color: {t["ink"]};
    border: none;
    border-radius: {md_h // 2}px;
    min-height: {md_h}px;
    max-height: {md_h}px;
    padding: 0px 16px;
    font-size: 13px;
}}
QPushButton:hover {{
    background-color: {t["fill_hover"]};
}}
QPushButton:disabled {{
    color: {t["ink3"]};
}}
QPushButton[kind="primary"] {{
    background-color: {t["primary"]};
    color: {t["on_primary"]};
    border: none;
}}
QPushButton[kind="primary"]:hover {{
    background-color: {t["primary_hover"]};
}}
QPushButton[kind="primary"]:disabled {{
    background-color: {t["line2"]};
    color: {t["ink3"]};
}}
QPushButton[kind="danger"] {{
    background-color: {t["bad_soft"]};
    color: {t["bad"]};
    border: none;
}}
QPushButton[kind="danger"]:hover {{
    background-color: {t["bad"]};
    color: {t["on_primary"]};
}}
QPushButton[kind="flat"] {{
    background-color: transparent;
    color: {t["ink2"]};
    border: none;
    padding: 0px 8px;
}}
QPushButton[kind="flat"]:hover {{
    color: {t["ink"]};
}}
QPushButton[size="lg"] {{
    min-height: {lg_h}px;
    max-height: {lg_h}px;
    border-radius: {lg_h // 2}px;
    padding: 0px 20px;
    font-size: 14px;
}}
QPushButton[size="sm"] {{
    min-height: {sm_h}px;
    max-height: {sm_h}px;
    border-radius: {sm_h // 2}px;
    padding: 0px 12px;
    font-size: 12px;
}}
QPushButton[seg="true"] {{
    background-color: transparent;
    color: {t["ink2"]};
    border: none;
    border-radius: {sm_h // 2}px;
    min-height: {sm_h}px;
    max-height: {sm_h}px;
    padding: 0px 10px;
    font-size: 12px;
}}
QPushButton[seg="true"]:checked {{
    background-color: {t["raised"]};
    color: {t["ink"]};
}}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QTextEdit {{
    background-color: {t["inset"]};
    color: {t["ink"]};
    border: 1px solid {t["line2"]};
    border-radius: 10px;
    padding: 6px 10px;
}}
QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QTextEdit:focus {{
    border: 1px solid {t["primary"]};
}}
QComboBox::drop-down {{
    border: none;
    padding-right: 6px;
}}
QComboBox QAbstractItemView {{
    background-color: {t["card"]};
    color: {t["ink"]};
    selection-background-color: {t["row_on"]};
    selection-color: {t["primary"]};
    border: 1px solid {t["line2"]};
    border-radius: 8px;
    outline: 0;
}}
QCheckBox {{
    spacing: 8px;
    color: {t["ink"]};
    background: transparent;
}}
QCheckBox::indicator {{
    width: 18px;
    height: 18px;
    border-radius: 6px;
    border: 1.5px solid {t["line2"]};
    background: {t["card"]};
}}
QCheckBox::indicator:checked {{
    background-color: {t["primary"]};
    border-color: {t["primary"]};
}}
QScrollArea {{
    border: none;
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 7px;
    margin: 4px 0px;
}}
QScrollBar::handle:vertical {{
    background: {t["line2"]};
    border-radius: 3px;
    min-height: 30px;
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0px;
}}
"""
