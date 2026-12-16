"""面向用户摘要的文本清洗工具（对齐 YES-BD2 utils/plain_text.py）。

日志文件保留完整原始键值与诊断证据，问题摘要页仅保留可读描述。
"""

from __future__ import annotations

import re

DIAGNOSTIC_PREFIX = "诊断："

_DUMP = re.compile(r"""\{['"].*""")
_KEY_VALUE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_.]*=[^,，;；）)\s]*")
_EMPTY_BRACKETS = re.compile(r"[（(][\s,，;；:：\-]*[）)]")


def plain(text: str) -> str:
    """剔除裸 key=value 数字与字典转储，保留用户可读正文。"""
    cleaned = _DUMP.sub("", str(text or ""))
    cleaned = _KEY_VALUE.sub("", cleaned)
    cleaned = _EMPTY_BRACKETS.sub("", cleaned)
    cleaned = re.sub(r"\s*([,，;；])(\s*[,，;；])+", r"\1", cleaned)
    cleaned = re.sub(r"([：:（(])\s*[,，;；]\s*", r"\1", cleaned)
    cleaned = re.sub(r"\s*[,，;；:：]\s*([。）)]|$)", r"\1", cleaned)
    cleaned = _EMPTY_BRACKETS.sub("", cleaned)
    cleaned = re.sub(r"[：:,，;；\s]+$", "", cleaned)
    return re.sub(r"\s{2,}", " ", cleaned).strip()
