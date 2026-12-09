"""多网卡地址显示回归：只检查显示选择，不伪造游戏状态。"""

from __future__ import annotations

from PySide6.QtWidgets import QApplication

from trump_game.client.addresses import lan_addresses
from trump_game.client.window import MainWindow


def test_activity_addresses_do_not_include_loopback_or_apipa(qapp: QApplication) -> None:
    for name, address in lan_addresses():
        assert name
        assert not address.startswith(("127.", "169.254.", "0."))


def test_fresh_window_fixed_size_and_plain_text_nickname(qapp: QApplication) -> None:
    window = MainWindow()
    try:
        window.nickname_input.setText("<b>牌友</b>")
        window._destination = "join_room"
        window._set_nickname()
        assert window.identity_label.text() == "<b>牌友</b>"
        assert window.identity_label.textFormat().name == "PlainText"
        assert window.width() == 1280 and window.height() == 800
        assert window.connection.snapshot is None
    finally:
        window.close()
        window.deleteLater()
