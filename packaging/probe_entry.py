"""PyInstaller纯标准库网络诊断入口，仅检查用户指定目标。"""

from __future__ import annotations

from multiprocessing import freeze_support

from lan_probe import main

if __name__ == "__main__":
    freeze_support()
    raise SystemExit(main())
