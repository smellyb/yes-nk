"""单元测试路径隔离守卫（对齐 YES-BD2 utils/test_run.py）。

在 `python -m unittest` 运行期间自动将问题摘要包与探针调试输出重定向到临时目录，
防止测试数据混入工作区的 `screenshots/problem_report` 或 `screenshots/probes`。
"""

from __future__ import annotations

import atexit
from pathlib import Path
import shutil
import sys
import tempfile

_scratch: list[Path] = []


def active() -> bool:
    """仅在 unittest 运行时返回 True，生产入口恒为 False。"""
    main_mod = sys.modules.get("__main__")
    spec = getattr(main_mod, "__spec__", None)
    if getattr(spec, "name", "") == "unittest.__main__":
        return True
    return "unittest" in sys.modules and any(
        arg.endswith("unittest") or arg == "-m" for arg in sys.argv[:3]
    )


def scratch() -> Path:
    """返回本次测试进程的临时根目录（进程退出时自动清理）。"""
    if not _scratch:
        path = Path(tempfile.mkdtemp(prefix="yes-nk-tests-"))
        atexit.register(shutil.rmtree, path, True)
        _scratch.append(path)
    return _scratch[0]
