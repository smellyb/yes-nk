"""YES-NK: 仿 YES-BD2 (ok-script) 的《胜利女神：新的希望》国服 PC 自动化包。"""

from __future__ import annotations

import os

__version__ = "0.1.0"


def _ensure_system32_in_path() -> None:
    """确保 System32 在 PATH 中，避免部分精简环境或启动器丢失系统工具路径。"""
    system32 = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "System32")
    path_value = os.environ.get("PATH", "")
    entries = [entry for entry in path_value.split(os.pathsep) if entry]
    norm_system32 = os.path.normcase(os.path.normpath(system32))
    has_system32 = any(
        os.path.normcase(os.path.normpath(entry)) == norm_system32 for entry in entries
    )
    if os.path.isdir(system32) and not has_system32:
        os.environ["PATH"] = path_value + (os.pathsep if path_value else "") + system32


# 单元测试进程下自动激活 real_pc_guard（玩家正常运行时不生效）
try:
    from yes_nk.compat import real_pc_guard as _real_pc_guard

    _real_pc_guard.install()
except Exception:
    pass

try:
    _ensure_system32_in_path()
except Exception:
    pass

# 在任何 OpenVINO / ONNX OCR 初始化之前限制 oneDNN 不使用 AMX，避免 Xeon 0xC000001D 崩溃
try:
    from yes_nk.compat.ocr_cpu_isa import install_no_amx_cap as _install_no_amx_cap

    _install_no_amx_cap()
except Exception:
    pass
