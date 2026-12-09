"""三个真实Qt窗口连接独立服务器的桌面集成验收。

此文件仅是测试操作夹具，没有给产品增加机器人或自动出牌功能。
同进程三窗口和本机网络不能替代三台Windows电脑的真人验收。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QPushButton, QSpinBox, QWidget

PROJECT_ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.gui


def configured_server_host() -> str:
    """显式指定本机网卡地址时客户端走该地址；默认保留回环测试。"""
    return os.environ.get("TRUMP_TEST_SERVER_HOST", "127.0.0.1")


def wait_until(
    qapp: QApplication, predicate: Callable[[], bool], *, timeout: float = 8, message: str = ""
) -> None:
    """持续处理真实Qt网络/绘制事件，等待服务端异步回复而不阻塞GUI。"""
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            pytest.fail(message or "等待Qt界面状态超时")
        qapp.processEvents()
        QTest.qWait(10)
    qapp.processEvents()


def click(window: QWidget, name: str) -> QPushButton:
    button = window.findChild(QPushButton, name)
    assert button is not None, f"缺少按钮: {name}"
    assert button.isEnabled() and button.isVisible(), f"按钮不可操作: {name}"
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    return button


def enter_text(window: QWidget, name: str, text: str) -> QLineEdit:
    field = window.findChild(QLineEdit, name)
    assert field is not None, f"缺少输入框: {name}"
    field.setFocus()
    field.selectAll()
    # 测试昵称使用ASCII；QTest.keyClicks对中文输入会断言，因此不伪造IME测试。
    assert text.isascii()
    QTest.keyClicks(field, text)
    return field


def press(button: QPushButton) -> None:
    assert button.isEnabled() and button.isVisible(), button.text()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)


def type_into(field: QLineEdit, text: str) -> None:
    assert text.isascii()
    QTest.mouseClick(field, Qt.MouseButton.LeftButton)
    field.selectAll()
    QTest.keyClicks(field, text)


def set_port(spin: QSpinBox, port: int) -> None:
    type_into(spin.lineEdit(), str(port))
    QTest.keyClick(spin, Qt.Key.Key_Tab)
    assert spin.value() == port


def page_name(window: Any) -> str:
    return window.stack.currentWidget().objectName()


def current_snapshot(window: Any) -> dict[str, Any]:
    snapshot = window.connection.snapshot
    assert snapshot is not None
    return snapshot


def wait_settled(qapp: QApplication, windows: list[Any]) -> None:
    """只观察收到的真实网络状态，不主动提交游戏动作。"""

    def same_version() -> bool:
        if any(window.connection.busy or window.connection.snapshot is None for window in windows):
            return False
        return len({current_snapshot(window)["state_version"] for window in windows}) == 1

    wait_until(qapp, same_version, message="三窗口未同步到同一版本")


@contextmanager
def three_windows(qapp: QApplication, port: int, directory: Path) -> Iterator[list[Any]]:
    from trump_game.client.window import MainWindow

    windows = [MainWindow(data_directory=directory / f"client-{index}") for index in range(3)]
    try:
        for index, (window, nickname) in enumerate(
            zip(windows, ("HostAlpha", "FarmerBeta", "FarmerGamma"), strict=True)
        ):
            window.show()
            qapp.processEvents()
            assert (window.width(), window.height()) == (1280, 800)
            assert window.minimumSize() == window.maximumSize()
            assert page_name(window) == "main_menu"
            if index == 0:
                capture(window, "main_menu", evidence_directory(directory))
            press(window.menu_create_button if index == 0 else window.menu_join_button)
            assert page_name(window) == "nickname"
            if index == 0:
                capture(window, "nickname", evidence_directory(directory))
            type_into(window.nickname_input, nickname)
            press(window.nickname_continue_button)
            if index == 0:
                assert page_name(window) == "create_room"
                if window.create_local_checkbox.isChecked():
                    QTest.mouseClick(
                        window.create_local_checkbox,
                        Qt.MouseButton.LeftButton,
                        pos=QPoint(10, window.create_local_checkbox.height() // 2),
                    )
                assert not window.create_local_checkbox.isChecked()
                type_into(window.create_host, configured_server_host())
                set_port(window.create_port, port)
                capture(window, "create_room", evidence_directory(directory))
                press(window.create_button)
            else:
                assert page_name(window) == "join_room"
                type_into(window.join_host, configured_server_host())
                set_port(window.join_port, port)
                type_into(window.join_room, current_snapshot(windows[0])["room_id"])
                if index == 1:
                    capture(window, "join_room", evidence_directory(directory))
                press(window.join_button)
            wait_until(
                qapp,
                lambda window=window: page_name(window) == "lobby" and not window.connection.busy,
                message=f"第{index + 1}个真实窗口未进入大厅：{window.status_label.text()}",
            )
        wait_settled(qapp, windows)
        assert [current_snapshot(window)["you_seat"] for window in windows] == [0, 1, 2]
        yield windows
    finally:
        for window in windows:
            window.connection.disconnect_from_server()
        qapp.processEvents()
        for window in windows:
            window.close()
            window.deleteLater()
        qapp.processEvents()


def start_from_lobby(qapp: QApplication, windows: list[Any]) -> None:
    for window in windows:
        press(window.lobby_ready_button)
        wait_settled(qapp, windows)
    assert windows[0].lobby_start_button.isEnabled()
    assert not windows[1].lobby_start_button.isEnabled()
    assert not windows[2].lobby_start_button.isEnabled()
    press(windows[0].lobby_start_button)
    wait_until(qapp, lambda: all(page_name(window) == "table" for window in windows))
    wait_settled(qapp, windows)


def bid_three(qapp: QApplication, windows: list[Any]) -> int:
    seat = current_snapshot(windows[0])["game"]["current_seat"]
    press(windows[seat].table_page.bid_buttons[3])
    wait_until(
        qapp, lambda: all(current_snapshot(window)["phase"] == "playing" for window in windows)
    )
    wait_settled(qapp, windows)
    return seat


def select_card(window: Any, card_id: str) -> None:
    hand = window.table_page.hand
    card = next(widget for widget in hand.card_widgets if widget.card["card_id"] == card_id)
    # 真实牌面重叠，只点左上角可见区域，和用户点击同一路径。
    QTest.mouseClick(card, Qt.MouseButton.LeftButton, pos=QPoint(9, 12))


def evidence_directory(tmp_path: Path) -> Path:
    return Path(os.environ.get("TRUMP_GUI_EVIDENCE_DIR", str(tmp_path / "screenshots")))


@contextmanager
def live_server(
    qapp: QApplication, directory: Path
) -> Iterator[tuple[subprocess.Popen[bytes], int]]:
    """正式CLI启动独立Uvicorn进程，随机牌组和临时SQLite均由真实服务管理。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        port = int(listener.getsockname()[1])
    log = directory / "gui-server.log"
    with log.open("wb") as output:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "trump_game.server",
                "--host",
                "0.0.0.0" if "TRUMP_TEST_SERVER_HOST" in os.environ else "127.0.0.1",
                "--port",
                str(port),
                "--database",
                str(directory / "gui-scores.sqlite3"),
                "--log-directory",
                str(directory / "logs"),
                "--discovery-port",
                "0",
                "--idle-timeout",
                "0",
            ],
            cwd=PROJECT_ROOT,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"},
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            deadline = time.monotonic() + 15
            with httpx.Client(trust_env=False, timeout=0.2) as client:
                while True:
                    if process.poll() is not None:
                        pytest.fail(log.read_text(encoding="utf-8"))
                    try:
                        if client.get(f"http://127.0.0.1:{port}/health").status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if time.monotonic() >= deadline:
                        pytest.fail("GUI测试服务器未能启动")
                    qapp.processEvents()
                    QTest.qWait(25)
            yield process, port
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


def capture(
    window: QWidget, name: str, directory: Path, snapshot: dict[str, Any] | None = None
) -> None:
    """保存实际QWidget绘制结果和状态摘要；不以虚构牌桌图替代运行证据。"""
    directory.mkdir(parents=True, exist_ok=True)
    assert window.grab().save(str(directory / f"{name}.png"))
    metadata = {
        "scope": "same_windows_host_three_qt_windows_real_sockets_not_three_pc_human_test",
        "window_size": [window.width(), window.height()],
        "platform": QApplication.platformName(),
        "device_pixel_ratio": window.devicePixelRatioF(),
        "test_server_host": configured_server_host(),
        "phase": None if snapshot is None else snapshot.get("phase"),
        "room_id": None if snapshot is None else snapshot.get("room_id"),
        "round_id": None if snapshot is None else snapshot.get("round_id"),
        "state_version": None if snapshot is None else snapshot.get("state_version"),
    }
    (directory / f"{name}.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def test_three_real_windows_complete_deal_selection_settlement_and_next_round(
    qapp: QApplication, tmp_path: Path
) -> None:
    evidence = evidence_directory(tmp_path)
    with (
        live_server(qapp, tmp_path) as (_process, port),
        three_windows(qapp, port, tmp_path) as windows,
    ):
        capture(windows[0], "lobby", evidence, current_snapshot(windows[0]))
        assert not windows[0].lobby_start_button.isEnabled()
        start_from_lobby(qapp, windows)
        first = current_snapshot(windows[0])["game"]["first_bid_seat"]
        original_round = current_snapshot(windows[0])["round_id"]
        for window in windows:
            snapshot = current_snapshot(window)
            assert snapshot["phase"] == "bidding"
            assert len(window.table_page.hand.card_widgets) == 17
            assert all(card.card is None for card in window.table_page.bottom_cards.cards)
            assert window.table_page.bid_buttons[3].isEnabled() == (snapshot["you_seat"] == first)
        capture(windows[first], "bidding", evidence, current_snapshot(windows[first]))
        landlord = bid_three(qapp, windows)
        leader = windows[landlord]
        for window in windows:
            snapshot = current_snapshot(window)
            assert snapshot["game"]["landlord_seat"] == landlord
            assert len(snapshot["game"]["bottom"]) == 3
            assert len(window.table_page.bottom_cards.cards) == 3
            assert all(card.card is not None for card in window.table_page.bottom_cards.cards)
            assert len(window.table_page.hand.card_widgets) == (20 if window is leader else 17)
        hand = leader.table_page.hand
        card_id = hand.cards[0]["card_id"]
        select_card(leader, card_id)
        assert hand.selected_ids() == [card_id]
        assert leader.table_page.play_button.isEnabled()
        select_card(leader, card_id)
        assert hand.selected_ids() == []
        assert not leader.table_page.play_button.isEnabled()
        select_card(leader, card_id)
        press(leader.table_page.clear_button)
        assert hand.selected_ids() == []

        # 不同点数的两张实体牌是非法组合；必须由真实服务器拒绝并显示原因。
        second_id = next(
            card["card_id"] for card in hand.cards if card["rank"] != hand.cards[0]["rank"]
        )
        select_card(leader, card_id)
        select_card(leader, second_id)
        before = current_snapshot(leader)["state_version"]
        press(leader.table_page.play_button)
        wait_until(
            qapp,
            lambda: (
                not leader.connection.busy
                and (
                    "牌型" in leader.status_label.text()
                    or "牌型" in leader.table_page.error_label.text()
                )
            ),
            message="服务器非法出牌原因没有显示",
        )
        assert current_snapshot(leader)["state_version"] == before
        assert len(hand.cards) == 20
        capture(leader, "rejected_play", evidence, current_snapshot(leader))
        press(leader.table_page.clear_button)
        capture(leader, "playing", evidence, current_snapshot(leader))
        assert leader.close() is False
        assert leader.isVisible() and page_name(leader) == "table"
        assert "不能" in leader.status_label.text()

        # 测试鼠标操作20次领出+两家不要；服务端仍使用正式随机发牌和权威裁决。
        for remaining in range(20, 0, -1):
            card_id = leader.table_page.hand.cards[0]["card_id"]
            select_card(leader, card_id)
            press(leader.table_page.play_button)
            wait_until(qapp, lambda: not leader.connection.busy)
            wait_settled(qapp, windows)
            if remaining > 1:
                assert len(leader.table_page.hand.cards) == remaining - 1
                assert not leader.table_page.play_button.isEnabled()
                assert leader.table_page.hand.selected_ids() == []
                for offset in (1, 2):
                    farmer = windows[(landlord + offset) % 3]
                    press(farmer.table_page.pass_button)
                    wait_until(qapp, lambda farmer=farmer: not farmer.connection.busy)
                    wait_settled(qapp, windows)
                assert current_snapshot(leader)["game"]["current_seat"] == landlord
                assert not leader.table_page.pass_button.isEnabled()
        wait_until(qapp, lambda: all(page_name(window) == "result" for window in windows))
        for window in windows:
            snapshot = current_snapshot(window)
            result = snapshot["last_result"]
            assert snapshot["phase"] == "lobby"
            assert result["status"] == "finished"
            assert result["winner_seat"] == landlord
            assert result["spring"] and result["multiplier"] == 2
            assert sorted(result["deltas"]) == [-6, -6, 12]
            assert sum(player["total_score"] for player in snapshot["players"]) == 0
        capture(leader, "settlement", evidence, current_snapshot(leader))
        for window in windows:
            press(window.result_continue_button)
        assert all(page_name(window) == "lobby" for window in windows)
        start_from_lobby(qapp, windows)
        assert current_snapshot(windows[0])["round_id"] != original_round
        assert current_snapshot(windows[0])["game"]["first_bid_seat"] == (first + 1) % 3


def test_three_real_windows_server_loss_ends_activity_without_offline_scoring(
    qapp: QApplication, tmp_path: Path
) -> None:
    evidence = evidence_directory(tmp_path)
    with (
        live_server(qapp, tmp_path) as (process, port),
        three_windows(qapp, port, tmp_path) as windows,
    ):
        start_from_lobby(qapp, windows)
        bid_three(qapp, windows)
        process.kill()
        process.wait(timeout=5)
        wait_until(
            qapp,
            lambda: all(not window.connection.is_connected for window in windows),
            message="真实服务进程终止后Qt客户端未发现断线",
        )
        for window in windows:
            assert window.connection.snapshot is None
            assert "断" in window.status_label.text() or "连接" in window.status_label.text()
            assert page_name(window) != "table"
            assert not window.table_page.play_button.isEnabled()
        capture(windows[0], "server_disconnected", evidence)


def test_real_client_transport_abort_shows_survivors_unscored_result(
    qapp: QApplication, tmp_path: Path
) -> None:
    evidence = evidence_directory(tmp_path)
    with (
        live_server(qapp, tmp_path) as (_process, port),
        three_windows(qapp, port, tmp_path) as windows,
    ):
        start_from_lobby(qapp, windows)
        bid_three(qapp, windows)
        # 测试直接破坏真实Qt socket模拟不可拦截故障，没有通过正常退出绕过产品拦截。
        assert windows[2].connection._socket is not None
        windows[2].connection._socket.abort()
        wait_until(
            qapp,
            lambda: (
                not windows[2].connection.is_connected
                and all(page_name(window) == "result" for window in windows[:2])
            ),
        )
        for window in windows[:2]:
            snapshot = current_snapshot(window)
            assert snapshot["phase"] == "lobby"
            assert snapshot["last_result"]["status"] == "aborted"
            assert snapshot["players"][2] is None
            assert all(
                player["total_score"] == 0 and not player["ready"]
                for player in snapshot["players"]
                if player is not None
            )
            assert "不结算" in window.result_scores.text()
            assert not window.table_page.play_button.isEnabled()
        capture(windows[0], "client_disconnected", evidence, current_snapshot(windows[0]))
        for window in windows[:2]:
            press(window.result_continue_button)
            assert page_name(window) == "lobby"
            assert not window.lobby_start_button.isEnabled()


def test_three_real_windows_all_pass_assigns_first_bidder_then_returns_to_lobby(
    qapp: QApplication, tmp_path: Path
) -> None:
    evidence = evidence_directory(tmp_path)
    with (
        live_server(qapp, tmp_path) as (_process, port),
        three_windows(qapp, port, tmp_path) as windows,
    ):
        start_from_lobby(qapp, windows)
        first = current_snapshot(windows[0])["game"]["first_bid_seat"]
        for offset in range(3):
            current = current_snapshot(windows[0])["game"]["current_seat"]
            assert current == (first + offset) % 3
            press(windows[current].table_page.bid_buttons[0])
            wait_settled(qapp, windows)
        wait_until(
            qapp, lambda: all(current_snapshot(window)["phase"] == "playing" for window in windows)
        )
        for window in windows:
            snapshot = current_snapshot(window)
            assert snapshot["game"]["landlord_seat"] == first
            assert snapshot["game"]["base_score"] == 1
            assert snapshot["game"]["current_seat"] == first
            assert snapshot["game"]["bidding_history"] == [
                [(first + offset) % 3, 0] for offset in range(3)
            ]
            assert snapshot["game"]["hand_counts"][first] == 20
            assert len(snapshot["game"]["bottom"]) == 3
        leader = windows[first]
        capture(leader, "all_pass_landlord", evidence, current_snapshot(leader))
        select_card(leader, leader.table_page.hand.cards[0]["card_id"])
        press(leader.table_page.play_button)
        wait_settled(qapp, windows)
        for offset in (1, 2):
            farmer = windows[(first + offset) % 3]
            press(farmer.table_page.pass_button)
            wait_settled(qapp, windows)
        assert current_snapshot(leader)["game"]["current_seat"] == first
        assert current_snapshot(leader)["game"]["table_pattern"] is None
        # 不继续代打：明确的测试socket故障结束本次短局，存活两端分数仍为0。
        windows[2].connection._socket.abort()
        wait_until(qapp, lambda: all(page_name(window) == "result" for window in windows[:2]))
        for window in windows[:2]:
            assert current_snapshot(window)["last_result"]["status"] == "aborted"
            assert all(
                player["total_score"] == 0
                for player in current_snapshot(window)["players"]
                if player is not None
            )
            press(window.result_continue_button)
            assert page_name(window) == "lobby"
        press(windows[1].lobby_leave_button)
        wait_until(qapp, lambda: page_name(windows[1]) == "main_menu")
        assert windows[1].connection.snapshot is None
        assert not windows[1].connection.is_connected
