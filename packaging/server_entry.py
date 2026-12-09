"""PyInstaller独立服务器入口。"""

from __future__ import annotations

import logging
from multiprocessing import freeze_support


def main() -> None:
    freeze_support()
    try:
        from trump_game.server.__main__ import main as run_server

        run_server()
    except SystemExit:
        raise
    except Exception:
        from trump_game.common.runtime import ensure_standard_streams, user_data_root

        ensure_standard_streams(user_data_root() / "server" / "logs", "server-console.log")
        logging.exception("服务器启动失败，请检查程序文件和数据目录权限。")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
