"""设置 Windows 任务栏显式 AppUserModelID，确保任务栏图标与分组独立。"""

from __future__ import annotations

import ctypes
import sys
import os
import logging
import subprocess
from pathlib import Path

APP_USER_MODEL_ID = "YES-NK.DesktopClient"


def set_process_app_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    if sys.platform != "win32":
        return False
    try:
        return ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id)) == 0
    except Exception:
        return False


APP_ID = APP_USER_MODEL_ID
DISPLAY_NAME = "YES-NK"
ICON_FILE = Path("assets") / "icon.ico"

# win32con values, kept here so the module imports on any system.
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXICON = 11
SM_CYICON = 12
SM_CXSMICON = 49
SM_CYSMICON = 50


def icon_path(script_dir: str | os.PathLike) -> Path | None:
    path = Path(script_dir) / ICON_FILE
    return path.resolve() if path.is_file() else None


def relaunch_command(script_dir: str | os.PathLike, python: str | None = None) -> str:
    if getattr(sys, "frozen", False):
        return subprocess.list2cmdline([python or sys.executable])
    main = Path(script_dir) / "main.py"
    return subprocess.list2cmdline([python or sys.executable, str(main)])


def window_properties(script_dir: str | os.PathLike, app_id: str = APP_ID) -> list[tuple[str, str]]:
    """(property name, value) in the order to write; the ID goes last (Windows reads it then)."""
    properties = [
        ("System.AppUserModel.RelaunchCommand", relaunch_command(script_dir)),
        ("System.AppUserModel.RelaunchDisplayNameResource", DISPLAY_NAME),
    ]
    icon = icon_path(script_dir)
    if icon is not None:
        properties.append(("System.AppUserModel.RelaunchIconResource", f"{icon},0"))
    properties.append(("System.AppUserModel.ID", app_id))
    return properties


def set_window_properties(hwnd: int, properties: list[tuple[str, str]]) -> bool:
    import pythoncom
    from win32com.propsys import propsys

    store = propsys.SHGetPropertyStoreForWindow(hwnd, propsys.IID_IPropertyStore)
    for name, value in properties:
        key = propsys.PSGetPropertyKeyFromName(name)
        store.SetValue(key, propsys.PROPVARIANTType(value, pythoncom.VT_LPWSTR))
    store.Commit()
    return True


def set_window_icons(hwnd: int, icon: Path) -> bool:
    """WM_SETICON with the .ico's own big and small pictures (not a scaled PNG)."""
    import ctypes

    user32 = ctypes.windll.user32
    user32.LoadImageW.restype = ctypes.c_void_p
    user32.SendMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_void_p]
    done = False
    for which, cx, cy in ((ICON_BIG, SM_CXICON, SM_CYICON), (ICON_SMALL, SM_CXSMICON, SM_CYSMICON)):
        handle = user32.LoadImageW(
            None, str(icon), IMAGE_ICON,
            user32.GetSystemMetrics(cx), user32.GetSystemMetrics(cy), LR_LOADFROMFILE,
        )
        if handle:
            user32.SendMessageW(hwnd, WM_SETICON, which, handle)
            done = True
    return done


def apply_to_main_window(main_window, script_dir: str | os.PathLike | None = None) -> bool:
    """Set the taskbar identity and icon on ok-script's main window; never raises."""
    if sys.platform != "win32":
        return False
    logger = logging.getLogger(__name__)
    try:
        from PySide6.QtGui import QGuiApplication
    except Exception:
        # 兼容仅 mock 了 QIcon/QApplication 的单元测试环境，按既有路径继续。
        QGuiApplication = None
    if QGuiApplication is not None and QGuiApplication.instance() is None:
        # 无 QApplication/QGuiApplication 上下文时构造 QIcon 会触发 Qt 原生 fail-fast
        # （0xC0000409 / -1073740791），该崩溃不是 Python 异常，调用方 try/except 无法捕获。
        logger.debug("taskbar icon: skipped (no QGuiApplication instance)")
        return False
    if script_dir is None:
        script_dir = getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[2])
    ok = False
    try:
        icon = icon_path(script_dir)
        if icon is not None:
            from PySide6.QtGui import QIcon
            from PySide6.QtWidgets import QApplication

            qt_icon = QIcon(str(icon))
            QApplication.setWindowIcon(qt_icon)
            main_window.setWindowIcon(qt_icon)
        hwnd = int(main_window.winId())
        try:
            ok = set_window_properties(hwnd, window_properties(script_dir))
        except Exception as exc:
            logger.warning(f"taskbar icon: window properties not set ({exc})")
        if icon is not None:
            try:
                ok = set_window_icons(hwnd, icon) or ok
            except Exception as exc:
                logger.warning(f"taskbar icon: window icon not set ({exc})")
        logger.info(f"taskbar icon: {APP_ID} icon={icon} applied={ok}")
    except Exception as exc:
        logger.warning(f"taskbar icon: skipped ({exc})")
    return ok
