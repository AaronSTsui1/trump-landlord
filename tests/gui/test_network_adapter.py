"""Qt网络适配器状态保护；不执行规则裁判或构造自动玩家。"""

from __future__ import annotations

import copy
import json
import socket
import time
from collections.abc import Callable
from typing import Any

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtNetwork import QNetworkProxy
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from trump_game.client.discovery import Discovery
from trump_game.client.hosting import LocalServer
from trump_game.client.network import GameConnection

pytestmark = pytest.mark.gui


class Wire:
    """记录实际序列化信封，便于检查单线请求与确认关联。"""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def sendTextMessage(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    def abort(self) -> None:
        pass

    def deleteLater(self) -> None:
        pass


def connected_adapter(qapp: QApplication) -> tuple[GameConnection, Wire]:
    peer, wire = GameConnection(), Wire()
    peer._socket = wire  # type: ignore[assignment]
    peer.is_connected = True
    return peer, wire


def snapshot(version: int) -> dict[str, Any]:
    return {"room_id": "123456", "round_id": None, "state_version": version, "players": []}


def confirm(peer: GameConnection, *, value: dict | None = None, accepted: bool = True) -> None:
    assert peer._pending is not None
    request = peer._pending.envelope
    peer._on_reply(
        {
            "request_id": request["request_id"],
            "accepted": accepted,
            "next_client_seq": request["client_seq"] + 1,
            "snapshot": value,
        }
    )


def test_heartbeat_null_reply_preserves_current_snapshot(qapp: QApplication) -> None:
    peer, wire = connected_adapter(qapp)
    peer.snapshot = snapshot(3)
    assert peer.send_action("heartbeat")
    confirm(peer)
    assert peer.snapshot == snapshot(3)
    assert wire.sent[0]["room_id"] is None
    assert peer._next_seq == 2


def test_old_snapshot_is_ignored_and_gap_requests_sync(qapp: QApplication) -> None:
    peer, wire = connected_adapter(qapp)
    peer.snapshot = snapshot(3)
    peer._apply_snapshot(snapshot(2))
    assert peer.snapshot == snapshot(3) and not wire.sent
    peer._apply_snapshot(snapshot(7))
    assert peer.snapshot == snapshot(7)
    assert wire.sent[-1]["action"] == "sync"
    confirm(peer, value=snapshot(7))
    assert peer._pending is None


def test_user_intent_queued_behind_heartbeat_stays_busy_until_own_confirmation(
    qapp: QApplication,
) -> None:
    peer, wire = connected_adapter(qapp)
    peer.snapshot = snapshot(2)
    actions = []
    peer.action_finished.connect(lambda action, accepted, reply: actions.append((action, accepted)))
    assert peer.send_action("heartbeat")
    assert peer.send_action("ready", {"ready": True})
    assert peer.busy
    assert not peer.send_action("start_round")
    confirm(peer)
    assert peer.busy and peer._pending.action == "ready"
    assert [request["client_seq"] for request in wire.sent] == [1, 2]
    confirm(peer, value=snapshot(3))
    assert not peer.busy and actions == [("ready", True)]


def test_gap_sync_and_user_callback_do_not_overwrite_pending_requests(qapp: QApplication) -> None:
    peer, wire = connected_adapter(qapp)
    peer.snapshot = snapshot(2)
    assert peer.send_action("ready", {"ready": True})
    first_request = copy.deepcopy(wire.sent[0])
    peer.action_finished.connect(lambda *_: peer.send_action("start_round"))
    confirm(peer, value=snapshot(7))
    assert wire.sent[0] == first_request
    assert wire.sent[-1]["action"] == "start_round"
    assert peer._pending.action == "start_round" and peer.busy
    assert len({item["client_seq"] for item in wire.sent}) == len(wire.sent)


def test_leave_success_clears_snapshot_but_other_null_reply_does_not(qapp: QApplication) -> None:
    peer, _wire = connected_adapter(qapp)
    peer.snapshot = snapshot(3)
    assert peer.send_action("sync")
    confirm(peer)
    assert peer.snapshot is not None
    assert peer.send_action("leave_room")
    confirm(peer)
    assert peer.snapshot is None


def test_unrelated_reply_never_consumes_pending_action(qapp: QApplication) -> None:
    peer, _wire = connected_adapter(qapp)
    assert peer.send_action("create_room", {"nickname": "真实昵称"})
    before = peer._pending
    peer._on_reply({"request_id": "unrelated", "next_client_seq": 999, "accepted": True})
    assert peer._pending is before and peer._next_seq == 1 and peer.busy


def test_old_connection_generation_cannot_apply_messages(qapp: QApplication) -> None:
    peer, _wire = connected_adapter(qapp)
    peer.snapshot = snapshot(3)
    peer._on_text(peer._generation - 1, json.dumps({"type": "state", "snapshot": snapshot(8)}))
    assert peer.snapshot == snapshot(3)


def test_welcome_is_required_before_connected_and_bad_handshake_is_rejected(
    qapp: QApplication,
) -> None:
    peer = GameConnection()
    wire = Wire()
    peer._socket = wire  # type: ignore[assignment]
    signals = []
    peer.connected.connect(lambda: signals.append("connected"))
    assert not peer.is_connected
    peer._on_text(
        peer._generation,
        json.dumps(
            {
                "type": "welcome",
                "protocol_version": 1,
                "heartbeat_interval": 5,
                "heartbeat_timeout": 15,
            }
        ),
    )
    assert peer.is_connected and signals == ["connected"]
    peer._on_text(peer._generation, json.dumps({"type": "welcome", "protocol_version": 2}))
    assert not peer.is_connected and peer._socket is None


def test_timeout_retransmits_exact_envelope_once_then_clears_connection(qapp: QApplication) -> None:
    peer, wire = connected_adapter(qapp)
    errors = []
    peer.error.connect(errors.append)
    peer._last_received = time.monotonic()
    peer.snapshot = snapshot(3)
    assert peer.send_action("ready", {"ready": True})
    first = copy.deepcopy(wire.sent[0])
    peer._pending.sent_at -= peer._request_timeout + 1
    peer._tick()
    assert wire.sent == [first, first]
    peer._pending.sent_at -= peer._request_timeout + 1
    peer._tick()
    assert not peer.is_connected and peer._pending is None and peer.snapshot is None
    assert errors and len(wire.sent) == 2


def wait_until(qapp: QApplication, condition: Callable[[], bool], seconds: float = 4) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "Qt网络等待超时"
        qapp.processEvents()
        QTest.qWait(10)


def test_discovery_uses_real_udp_source_and_filters_room_mismatch(qapp: QApplication) -> None:
    try:
        listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        listener.bind(("127.0.0.1", 18765))
        listener.setblocking(False)
    except OSError as exc:
        listener.close()
        pytest.skip(f"UDP18765已由其他服务占用，保留真实跨机验收：{exc}")
    discovery = Discovery()
    found = []
    discovery.found.connect(lambda host, port, instance: found.append((host, port, instance)))
    poll = QTimer()

    def respond() -> None:
        try:
            request, sender = listener.recvfrom(1024)
        except BlockingIOError:
            return
        assert json.loads(request) == {"service": "trump-landlord-v1", "room_id": "123456"}
        for room_id in ("654321", "123456", "123456"):
            listener.sendto(
                json.dumps(
                    {
                        "service": "trump-landlord-v1",
                        "protocol_version": 1,
                        "room_id": room_id,
                        "exists": True,
                        "port": 8765,
                        "instance_id": "actual-socket",
                    }
                ).encode(),
                sender,
            )

    poll.timeout.connect(respond)
    poll.start(10)
    try:
        discovery.search("123456")
        wait_until(qapp, lambda: bool(found))
        QTest.qWait(100)
        qapp.processEvents()
        assert found == [("127.0.0.1", 8765, "actual-socket")]
    finally:
        discovery._finish()
        poll.stop()
        listener.close()


def test_local_host_rejects_occupied_port_without_starting_unknown_process(
    qapp: QApplication,
) -> None:
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        server = LocalServer()
        errors = []
        server.error.connect(errors.append)
        server.start(occupied.getsockname()[1])
        assert errors and not server.is_starting and server.pid is None


def test_each_new_websocket_uses_direct_lan_connection(qapp: QApplication) -> None:
    """系统HTTP代理不得转发局域网WebSocket；每次重建socket都须NoProxy。"""
    peer = GameConnection()
    peer.connect_to("127.0.0.1", 1)
    first = peer._socket
    assert first is not None
    assert first.proxy().type() == QNetworkProxy.ProxyType.NoProxy
    peer.connect_to("127.0.0.1", 2)
    assert peer._socket is not None and peer._socket is not first
    assert peer._socket.proxy().type() == QNetworkProxy.ProxyType.NoProxy
    peer.disconnect_from_server()
