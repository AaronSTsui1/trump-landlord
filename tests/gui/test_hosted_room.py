"""真实桌面房主启动、第二连接存续及空服退出回归，不创建模拟牌局。"""

from __future__ import annotations

import socket
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from trump_game.client.addresses import lan_addresses
from trump_game.client.hosting import LocalServer
from trump_game.client.network import GameConnection
from trump_game.client.window import MainWindow

pytestmark = pytest.mark.gui


def wait_until(qapp: QApplication, predicate: Callable[[], bool], *, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline, "等待真实Qt房主/服务状态超时"
        qapp.processEvents()
        QTest.qWait(10)
    qapp.processEvents()


def port_is_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def test_real_local_host_survives_lobby_window_and_exits_only_after_last_member(
    qapp: QApplication, tmp_path: Path
) -> None:
    """完整走菜单昵称创建，再观察真实第二连接及独立服务生命周期。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as allocation:
        allocation.bind(("127.0.0.1", 0))
        port = allocation.getsockname()[1]
    directory = tmp_path / "真实 房主数据"
    server = LocalServer(data_directory=directory, idle_timeout=1.5)
    host = MainWindow(server=server, data_directory=directory)
    second = GameConnection()
    errors: list[str] = []
    server.error.connect(errors.append)
    second.error.connect(errors.append)
    replies: list[tuple[str, bool, dict]] = []
    second.action_finished.connect(lambda action, ok, reply: replies.append((action, ok, reply)))
    try:
        host.show()
        qapp.processEvents()
        assert host.nickname == "" and host.nickname_input.text() == ""
        assert host.stack.currentWidget().objectName() == "main_menu"
        QTest.mouseClick(host.menu_create_button, Qt.MouseButton.LeftButton)
        assert host.stack.currentWidget().objectName() == "nickname"
        QTest.keyClicks(host.nickname_input, "ActualHost")
        QTest.mouseClick(host.nickname_continue_button, Qt.MouseButton.LeftButton)
        assert host.stack.currentWidget().objectName() == "create_room"
        assert host.create_local_checkbox.isChecked()
        host.create_port.lineEdit().selectAll()
        QTest.keyClicks(host.create_port.lineEdit(), str(port))
        QTest.keyClick(host.create_port, Qt.Key.Key_Tab)
        assert host.create_port.value() == port
        QTest.mouseClick(host.create_button, Qt.MouseButton.LeftButton)
        wait_until(
            qapp,
            lambda: host.connection.snapshot is not None and not host.connection.busy,
            timeout=15,
        )
        assert not errors, errors
        assert host.stack.currentWidget().objectName() == "lobby"
        snapshot = host.connection.snapshot
        assert snapshot is not None
        room_id = snapshot["room_id"]
        assert len(room_id) == 6 and room_id.isascii() and room_id.isdecimal()
        assert snapshot["players"][0]["nickname"] == "ActualHost"
        assert server.pid is not None and server.instance_id is not None
        choices = {
            host.share_address_combo.itemData(index)
            for index in range(host.share_address_combo.count())
        }
        # 所有活动网卡均保留，不硬编码WLAN地址或把虚拟网卡数量截为三条。
        expected = {f"{ip}:{port}" for _name, ip in lan_addresses()}
        assert expected <= choices
        assert not list(directory.glob(".launch-*.json"))

        second.connect_to("127.0.0.1", port)
        wait_until(qapp, lambda: second.is_connected)
        assert second.send_action("join_room", {"nickname": "ActualGuest"}, room_id=room_id)
        wait_until(qapp, lambda: second.snapshot is not None and not second.busy)
        assert second.snapshot["you_seat"] == 1
        assert second.snapshot["room_id"] == room_id

        assert host.close()  # 大厅普通关闭合法，但不能杀掉独立服务。
        wait_until(qapp, lambda: not host.connection.is_connected)
        wait_until(
            qapp,
            lambda: (
                second.snapshot is not None
                and second.snapshot["players"][0] is None
                and second.snapshot["host_seat"] == 1
            ),
        )
        QTest.qWait(1800)  # 超过空服期限，有第二成员时仍必须持续服务。
        qapp.processEvents()
        assert second.is_connected and port_is_open(port)
        before = len(replies)
        assert second.send_action("sync")
        wait_until(qapp, lambda: len(replies) > before)
        assert replies[-1][0:2] == ("sync", True)
        with httpx.Client(trust_env=False, timeout=2) as health:
            result = health.get(f"http://127.0.0.1:{port}/health").json()
        assert result["pid"] == server.pid and result["instance_id"] == server.instance_id
        assert result["status"] == "ok"

        before = len(replies)
        assert second.send_action("leave_room")
        wait_until(qapp, lambda: len(replies) > before and second.snapshot is None)
        assert replies[-1][0:2] == ("leave_room", True)
        second.disconnect_from_server()
        # 只观察已识别服务自己空服退出，不按端口/PID猜测并强杀任何进程。
        wait_until(qapp, lambda: not port_is_open(port), timeout=8)
        console = directory / "server-console.log"
        wait_until(
            qapp,
            lambda: (
                console.exists()
                and "Finished server process" in console.read_text(encoding="utf-8")
            ),
            timeout=4,
        )
        assert "Traceback (most recent call last)" not in console.read_text(encoding="utf-8")
        assert not list(directory.glob(".launch-*.json"))
        assert (directory / "scores.sqlite3").is_file()
        fresh = MainWindow(data_directory=tmp_path / "new-session")
        assert fresh.nickname == "" and fresh.nickname_input.text() == ""
        fresh.close()
        fresh.deleteLater()
    finally:
        second.disconnect_from_server()
        host.connection.disconnect_from_server()
        host.close()
        host.deleteLater()
        second.deleteLater()
        qapp.processEvents()
        # 即使断言失败，也只释放本测试客户端，等待服务自己的空服清理。
        if server.pid is not None and port_is_open(port):
            wait_until(qapp, lambda: not port_is_open(port), timeout=8)
