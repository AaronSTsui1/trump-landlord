"""源码及冻结程序通用入口，服务器模式无需创建Qt应用。"""

from __future__ import annotations

import sys


def main() -> None:
    if "--server" in sys.argv:
        sys.argv.remove("--server")
        from trump_game.server.__main__ import main as server_main

        server_main()
    else:
        from trump_game.client.__main__ import main as client_main

        client_main()


if __name__ == "__main__":
    main()
