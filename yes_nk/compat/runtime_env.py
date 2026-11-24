"""自动探测并挂载同级目录（如 yes-bd2）或本机便携环境中的 ok-script 运行时路径。"""

from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Optional


def _has_runtime_binary_deps() -> bool:
    """确认当前 Python 解释器已具备 ok-script 所需的二进制依赖，避免跨版本误挂路径。"""
    try:
        import PySide6  # noqa: F401
        if sys.platform == "win32":
            import win32gui  # noqa: F401
        return True
    except Exception:
        return False


def _ensure_front(path_str: str) -> None:
    if path_str in sys.path:
        sys.path.remove(path_str)
    sys.path.insert(0, path_str)


def ensure_ok_runtime_on_path() -> Optional[Path]:
    """确保 PROJECT_ROOT 永远优先于外挂 working/ok 目录加入 ``sys.path``。"""
    if getattr(sys, "frozen", False):
        return None

    project_root = Path(__file__).resolve().parents[2]
    root_str = str(project_root)
    # 关键：YES-NK 根目录必须在 sys.path 最前，避免 import main 误命中 yes-bd2/working/main.py
    _ensure_front(root_str)

    try:
        import ok  # noqa: F401

        return Path(ok.__file__).resolve().parent
    except Exception:
        pass

    if not _has_runtime_binary_deps() and not os.environ.get("YES_NK_FORCE_OK_PATH"):
        return None

    candidates: list[Path] = []
    env_dir = os.environ.get("YES_NK_OK_DIR", "").strip()
    if env_dir:
        candidates.append(Path(env_dir))

    exe_path = Path(sys.executable).resolve()
    if len(exe_path.parents) >= 2:
        candidates.append(exe_path.parents[1] / "working")
    candidates.append(project_root.parent / "yes-bd2" / "data" / "apps" / "yes-bd2" / "working")
    candidates.append(project_root / "working")

    for candidate in candidates:
        if (candidate / "ok" / "__init__.py").is_file():
            cand_str = str(candidate)
            if cand_str not in sys.path:
                sys.path.append(cand_str)
            existing_pp = os.environ.get("PYTHONPATH", "")
            parts = [p for p in existing_pp.split(os.pathsep) if p and p != root_str] if existing_pp else []
            if cand_str not in parts:
                parts.append(cand_str)
            os.environ["PYTHONPATH"] = os.pathsep.join([root_str, *parts])
            return candidate
    return None
