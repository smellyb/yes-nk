"""应用字体栈：优先 Windows 像素微调 (Hinting) 字体，Noto Sans 作为兜底。

Segoe UI 负责西文与数字；中文依次使用 Microsoft YaHei UI / Microsoft JhengHei UI，
避免无 hinting 信息的 Noto Sans 在 12px-16px 小字号下横竖笔画 2px/1px 不均。
"""

from __future__ import annotations

from pathlib import Path

_NOTO = ("Noto Sans SC", "Noto Sans TC")

# 简体中文默认栈（Windows Hinting 优先）
APP_FONT_FAMILIES = (
    "Segoe UI",
    "Microsoft YaHei UI",
    "Microsoft JhengHei UI",
    *_NOTO,
)
_TRADITIONAL_FAMILIES = (
    "Segoe UI",
    "Microsoft JhengHei UI",
    "Microsoft YaHei UI",
    "Noto Sans TC",
    "Noto Sans SC",
)
_JAPANESE_FAMILIES = ("Segoe UI", "Yu Gothic UI", "Meiryo UI", "Microsoft YaHei UI", *_NOTO)
_KOREAN_FAMILIES = ("Segoe UI", "Malgun Gothic", "Microsoft YaHei UI", *_NOTO)
_FONT_FILES = ("NotoSansSC-VF.ttf", "NotoSansTC-VF.ttf")
_TRADITIONAL_LOCALES = frozenset({"zh_TW", "zh_HK", "zh_MO", "zh_Hant"})


def _app_locale_name() -> str:
    """读取当前界面语言设置；未初始化时回退到系统区域。"""
    try:
        from PySide6.QtCore import QLocale
        from ok.ui.qt.common.config import Language, cfg

        language = cfg.get(cfg.language)
        locale = QLocale.system() if language == Language.AUTO else language.value
        return locale.name()
    except Exception:
        try:
            from PySide6.QtCore import QLocale

            return QLocale.system().name()
        except Exception:
            return "zh_CN"


def font_families(locale_name: str | None = None) -> tuple[str, ...]:
    """返回指定语言区域对应的 Hinting 优先字体栈。"""
    name = _app_locale_name() if locale_name is None else str(locale_name or "")
    if name in _TRADITIONAL_LOCALES:
        return _TRADITIONAL_FAMILIES
    if name.startswith("ja"):
        return _JAPANESE_FAMILIES
    if name.startswith("ko"):
        return _KOREAN_FAMILIES
    return APP_FONT_FAMILIES


def _install_framework_fonts(families_list: tuple[str, ...]) -> None:
    """防止上游 ok-script / qfluentwidgets QSS 覆盖统一 UI 字体栈。"""
    try:
        from ok.ui.qt.common.style_sheet import StyleSheet
        from ok.ui.qt.start.LogWindow import LogWindow
        from ok.ui.qt.util import app as app_module
    except Exception:
        return

    if getattr(StyleSheet, "_nk_fonts_installed", False):
        return

    original_content = StyleSheet.content
    original_log_theme = LogWindow._apply_theme
    original_init = app_module.init_app_config
    families = ", ".join(f"'{family}'" for family in families_list)

    def content(self, *args, **kwargs):
        qss = original_content(self, *args, **kwargs)
        qss = qss.replace("'Segoe UI', 'Microsoft YaHei', 'PingFang SC'", families)
        qss = qss.replace(
            '"Segoe UI SemiBold", "Microsoft YaHei", \'PingFang SC\'',
            families,
        )
        return qss.replace("'Microsoft YaHei Light'", families + "; font-weight: 300")

    def log_theme(self):
        original_log_theme(self)
        self.status_label.setStyleSheet(f"font-family: {families};")

    def init_app_config():
        result = original_init()
        apply_app_font()
        return result

    try:
        from qfluentwidgets import StrongBodyLabel, getFont

        StrongBodyLabel.getFont = lambda self: getFont(14)
    except Exception:
        pass

    StyleSheet.content = content
    LogWindow._apply_theme = log_theme
    app_module.init_app_config = init_app_config
    StyleSheet._nk_fonts_installed = True


def apply_app_font(locale_name: str | None = None) -> tuple[str, ...]:
    """在创建控件前应用 Hinting 优先字体栈，返回生效字体列表。"""
    families = font_families(locale_name)

    try:
        from ok.ui.qt.common.config import cfg as _cfg  # noqa: F401
    except Exception:
        pass

    try:
        from qfluentwidgets import setFontFamilies

        setFontFamilies(list(families), save=False)
    except Exception:
        pass

    _install_framework_fonts(families)

    try:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
    except Exception:
        app = None

    if app is not None:
        if not app.property("nk_bundled_font_loaded"):
            from PySide6.QtGui import QFontDatabase

            folder = Path(__file__).resolve().parents[2] / "assets" / "fonts"
            loaded = False
            if folder.is_dir():
                font_ids = [
                    QFontDatabase.addApplicationFont(str(folder / name))
                    for name in _FONT_FILES
                    if (folder / name).is_file()
                ]
                loaded = bool(font_ids) and all(fid >= 0 for fid in font_ids)
            app.setProperty("nk_bundled_font_loaded", loaded)
        font = app.font()
        font.setFamilies(list(families))
        app.setFont(font)

    return families
