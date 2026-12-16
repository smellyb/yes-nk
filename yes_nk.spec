# -*- mode: python ; coding: utf-8 -*-
"""YES-NK PyInstaller 打包配置：生成便携式 Windows 桌面客户端 dist/YES-NK/YES-NK.exe。"""

from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve()

hidden_imports = [
    "yes_nk.config",
    "yes_nk.game_path",
    "yes_nk.globals",
    "yes_nk.process_feature",
    "yes_nk.interaction",
    "yes_nk.interaction.NikkeInteraction",
    "yes_nk.capture",
    "yes_nk.capture.hdr_wgc",
    "yes_nk.compat",
    "yes_nk.compat.bitblt_gdi",
    "yes_nk.compat.windows_graphics",
    "yes_nk.compat.ocr_memory",
    "yes_nk.compat.safe_json",
    "yes_nk.compat.single_instance",
    "yes_nk.compat.elevate",
    "yes_nk.compat.taskbar_icon",
    "yes_nk.compat.runtime_env",
    "yes_nk.compat.startup_speed",
    "yes_nk.compat.wegame_guard",
    "yes_nk.utils.keep_awake",
    "yes_nk.utils.wait_limits",
    "yes_nk.utils.screen_unchanged",
    "yes_nk.utils.frozen_screen",
    "yes_nk.utils.press_confirm",
    "yes_nk.utils.press_next",
    "yes_nk.tasks.DailyTask",
    "yes_nk.tasks.run_history",
    "yes_nk.tasks.run_report",
    "yes_nk.tasks.AutoLoginTask",
    "yes_nk.tasks.MailTask",
    "yes_nk.tasks.FriendPointTask",
    "yes_nk.tasks.OutpostDefenseTask",
    "yes_nk.tasks.DispatchTask",
    "yes_nk.tasks.CashShopFreeTask",
    "yes_nk.tasks.ShopTask",
    "yes_nk.tasks.SocialRecruitTask",
    "yes_nk.tasks.AdviseGiftTask",
    "yes_nk.tasks.EquipmentUpgradeTask",
    "yes_nk.tasks.LoopRoomAndSyncTask",
    "yes_nk.tasks.LiberationTask",
    "yes_nk.tasks.InterceptionTask",
    "yes_nk.tasks.SimulationRoomTask",
    "yes_nk.tasks.ArenaTask",
    "yes_nk.tasks.TribeTowerTask",
    "yes_nk.tasks.RaidAndCoopTasks",
    "yes_nk.tasks.EventStoryTask",
    "yes_nk.tasks.DailyMissionTask",
    "yes_nk.tasks.PassRewardTask",
    "yes_nk.tasks.PopupGuardTrigger",
    "yes_nk.gui.desktop_client",
    "yes_nk.gui.task_config_store",
    "yes_nk.gui.controller",
    "yes_nk.gui.theme",
    "yes_nk.gui.shell",
    "yes_nk.gui.shell.data",
    "yes_nk.gui.shell.actions",
    "yes_nk.gui.shell.clone_flow",
    "yes_nk.gui.shell.autorun",
    "yes_nk.gui.shell.install",
    "tools.convert_maa_assets",
]

try:
    hidden_imports += collect_submodules("ok")
except Exception:
    pass

try:
    hidden_imports += collect_submodules("yes_nk")
except Exception:
    pass

datas = [
    (str(ROOT / "assets"), "assets"),
    (str(ROOT / "tools" / "clone_desktop"), "tools/clone_desktop"),
    (str(ROOT / "README.md"), "."),
]

icon_file = ROOT / "assets" / "icon.ico"

a = Analysis(
    [str(ROOT / "desktop_launcher.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="YES-NK",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon=str(icon_file) if icon_file.exists() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="YES-NK",
)
