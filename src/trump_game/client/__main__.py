"""启动原生桌面客户端；每次进程启动重新填写昵称。"""

from __future__ import annotations

import sys

from trump_game import __version__
from trump_game.common.runtime import configure_gui_logging, ensure_standard_streams, user_data_root


def main() -> None:
    if sys.argv[1:2] == ["--server"]:
        # 无邻居server EXE时同一windowed程序仍能安全启动server；此分支不加载GUI。
        sys.argv.pop(1)
        ensure_standard_streams(user_data_root() / "server" / "logs", "server-console.log")
        from trump_game.server.__main__ import main as server_main

        server_main()
        return
    if sys.argv[1:] == ["--version"]:
        ensure_standard_streams(user_data_root() / "client" / "logs", "client-console.log")
        print(__version__)
        return
    configure_gui_logging()
    from PySide6.QtWidgets import QApplication

    from trump_game.client.window import MainWindow

    application = QApplication(sys.argv)
    application.setApplicationName("TrumpLandlord")
    application.setOrganizationName("TrumpLandlord")
    application.setStyle("Fusion")
    window = MainWindow()
    window.show()
    raise SystemExit(application.exec())


if __name__ == "__main__":
    main()
