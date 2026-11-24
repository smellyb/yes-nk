"""设置 Windows 任务栏显式 AppUserModelID，确保任务栏图标与分组独立。"""

from __future__ import annotations

import ctypes
import sys

APP_USER_MODEL_ID = "YES-NK.DesktopClient"


def set_process_app_id(app_id: str = APP_USER_MODEL_ID) -> bool:
    if sys.platform != "win32":
        return False
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(str(app_id))
        return True
    except Exception:
        return False
