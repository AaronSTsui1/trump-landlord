"""PyInstaller窗口程序入口，不包含演示牌局或测试玩家。"""

from __future__ import annotations

from multiprocessing import freeze_support


def main() -> None:
    freeze_support()
    try:
        from trump_game.client.__main__ import main as run_client

        run_client()
    except SystemExit:
        raise
    except Exception:
        from trump_game.common.runtime import report_startup_failure

        report_startup_failure("斗地主客户端")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
