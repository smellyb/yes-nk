"""配置与记录文件的原子读写保护（对齐 YES-BD2 src/compat/safe_json.py）。

防止断电、强制关闭或双进程并发读取时写坏 JSON 导致工具无法启动。
"""

from __future__ import annotations

import json
import os
import shutil
import time
from typing import Any

REPLACE_TRIES = 5
REPLACE_WAIT_SECONDS = 0.05


def read_json_file(file_path: str | os.PathLike[str]) -> Any:
    if not os.path.exists(file_path):
        return None
    try:
        with open(file_path, "r", encoding="utf-8") as file:
            return json.load(file)
    except (ValueError, UnicodeDecodeError):
        try:
            shutil.copy2(file_path, f"{file_path}.corrupt")
        except OSError:
            pass
        return None


def read_text_retrying(file_path: str | os.PathLike[str]) -> str:
    for attempt in range(REPLACE_TRIES):
        try:
            with open(file_path, "r", encoding="utf-8") as file:
                return file.read()
        except FileNotFoundError:
            raise
        except OSError:
            if attempt + 1 == REPLACE_TRIES:
                raise
            time.sleep(REPLACE_WAIT_SECONDS)
    return ""


def write_text_atomic(file_path: str | os.PathLike[str], text: str) -> None:
    """写入同目录临时文件后 fsync 并原子替换目标文件。"""
    target = os.fspath(file_path)
    folder = os.path.dirname(target)
    if folder:
        os.makedirs(folder, exist_ok=True)
    temp = f"{target}.{os.getpid()}.tmp"
    with open(temp, "w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    for attempt in range(REPLACE_TRIES):
        try:
            os.replace(temp, target)
            return
        except PermissionError:
            if attempt + 1 == REPLACE_TRIES:
                try:
                    os.remove(temp)
                except OSError:
                    pass
                raise
            time.sleep(REPLACE_WAIT_SECONDS)


def write_json_file(file_path: str | os.PathLike[str], data: Any) -> bool:
    folder = os.path.dirname(os.fspath(file_path))
    if folder:
        os.makedirs(folder, exist_ok=True)
    text = json.dumps(data, indent=4, ensure_ascii=False)
    try:
        write_text_atomic(file_path, text)
        return True
    except PermissionError:
        pass
    with open(file_path, "w", encoding="utf-8") as file:
        file.write(text)
    return True


def install_safe_json() -> bool:
    """替换 ok-script 的 JSON 读写器（缺少 ok-script 时返回 False）。"""
    try:
        import ok.util.config
        import ok.util.file
        import ok.util.GlobalConfig
    except Exception:
        return False

    for module in (ok.util.file, ok.util.config, ok.util.GlobalConfig):
        module.read_json_file = read_json_file
        module.write_json_file = write_json_file
    return True
