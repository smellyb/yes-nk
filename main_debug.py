"""YES-NK 开发者调试入口（对齐 YES-BD2 main_debug.py）。

自动启用 ok-script 调试模式、注册截图 OCR / 输入对比 / 性能诊断任务与开发调试标题。
支持透传命令行参数（如 `--desktop-clone`、`--record-frames`、`--no-elevate`）。
"""

from __future__ import annotations

import sys

from main import main

if __name__ == "__main__":
    argv = list(sys.argv[1:])
    if "--debug" not in argv:
        argv.insert(0, "--debug")
    raise SystemExit(main(argv))
