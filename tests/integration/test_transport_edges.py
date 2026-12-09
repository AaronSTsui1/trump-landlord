"""传输边界与真实UDP发现，均不修改规则引擎。"""

from __future__ import annotations

import json
import socket
import threading
import time
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocket

from trump_game.server.app import create_app
from trump_game.server.discovery import DISCOVERY_TAG
from trump_game.server.settings import ServerSettings

pytestmark = pytest.mark.integration


def envelope(sequence: int, action: str = "heartbeat", **extra: object) -> dict:
    return {
        "protocol_version": 1,
        "request_id": str(uuid4()),
        "client_seq": sequence,
        "room_id": None,
        "round_id": None,
        "expected_state_version": None,
        "action": action,
        "payload": {},
        **extra,
    }


def receive_reply(websocket) -> dict:
    while True:
        message = websocket.receive_json()
        if message["type"] == "reply":
            return message


def settings(tmp_path: Path, **extra: object) -> ServerSettings:
    return ServerSettings(
        database=tmp_path / "scores.sqlite3",
        log_directory=tmp_path / "logs",
        discovery_port=0,
        **extra,
    )


def test_invalid_wire_messages_never_consume_a_sequence_or_create_a_room(tmp_path: Path) -> None:
    app = create_app(settings(tmp_path))
    with TestClient(app) as client, client.websocket_connect("/ws") as peer:
        assert peer.receive_json()["type"] == "welcome"
        for invalid in (
            "null",
            "[]",
            "{",
            '{"action":"sync","action":"create_room"}',
            '{"client_seq":NaN}',
            json.dumps(envelope(1, payload={"seat": 0})),
            json.dumps(envelope(1, protocol_version=True)),
            json.dumps(envelope(1, client_seq=True)),
            json.dumps(envelope(1, client_seq=1.0)),
        ):
            peer.send_text(invalid)
            rejected = receive_reply(peer)
            assert not rejected["accepted"]
            assert rejected["error_code"] == "VALIDATION_ERROR"
            assert rejected["next_client_seq"] == 1
            assert rejected["snapshot"] is None
        peer.send_bytes(b"{}")
        assert receive_reply(peer)["error_code"] == "VALIDATION_ERROR"
        peer.send_text("x" * 16_385)
        assert receive_reply(peer)["error_code"] == "MESSAGE_TOO_LARGE"
        peer.send_json(envelope(1))
        assert receive_reply(peer)["accepted"]
        assert not app.state.rooms.rooms


def test_evicted_request_cannot_execute_again_and_duplicate_error_is_cached(tmp_path: Path) -> None:
    app = create_app(settings(tmp_path, replay_cache_size=2))
    with TestClient(app) as client, client.websocket_connect("/ws") as peer:
        peer.receive_json()
        first = envelope(1, "start_round")
        peer.send_json(first)
        rejected = receive_reply(peer)
        assert rejected["error_code"] == "NOT_IN_ROOM"
        assert rejected["next_client_seq"] == 2
        peer.send_json(first)
        assert receive_reply(peer) == rejected
        for sequence in (2, 3):
            peer.send_json(envelope(sequence))
            assert receive_reply(peer)["accepted"]
        peer.send_json(first)
        old = receive_reply(peer)
        assert old["error_code"] == "OUT_OF_ORDER" and old["next_client_seq"] == 4
        assert not app.state.rooms.rooms


def test_rate_limit_is_bounded_and_has_no_business_effect(tmp_path: Path) -> None:
    app = create_app(settings(tmp_path, max_messages_per_second=2))
    with TestClient(app) as client, client.websocket_connect("/ws") as peer:
        peer.receive_json()
        for sequence in (1, 2):
            peer.send_json(envelope(sequence))
            assert receive_reply(peer)["accepted"]
        peer.send_json(envelope(3, "create_room", payload={"nickname": "频率测试"}))
        limited = receive_reply(peer)
        assert limited["error_code"] == "RATE_LIMITED"
        assert limited["next_client_seq"] == 3
        assert not app.state.rooms.rooms


def test_real_udp_discovery_uses_actual_room_and_releases_port(tmp_path: Path) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as allocation:
        allocation.bind(("127.0.0.1", 0))
        discovery_port = allocation.getsockname()[1]
    config = ServerSettings(
        database=tmp_path / "scores.sqlite3",
        log_directory=tmp_path / "logs",
        discovery_port=discovery_port,
    )
    with TestClient(create_app(config)) as client, client.websocket_connect("/ws") as peer:
        peer.receive_json()
        peer.send_json(envelope(1, "create_room", payload={"nickname": "发现房主"}))
        created = receive_reply(peer)
        room_id = created["snapshot"]["room_id"]
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as discovery:
            discovery.settimeout(2)
            discovery.sendto(
                json.dumps({"service": DISCOVERY_TAG, "room_id": room_id}).encode(),
                ("127.0.0.1", discovery_port),
            )
            result = json.loads(discovery.recvfrom(1024)[0])
            assert result["exists"] is True and result["room_id"] == room_id
            assert result["port"] == 8765 and result["protocol_version"] == 1
            assert result["instance_id"] == client.get("/health").json()["instance_id"]
            assert set(result) == {
                "service",
                "protocol_version",
                "instance_id",
                "room_id",
                "exists",
                "port",
            }
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as released:
        released.bind(("127.0.0.1", discovery_port))


@pytest.mark.parametrize("field", ("heartbeat_interval", "heartbeat_timeout", "idle_timeout"))
@pytest.mark.parametrize("value", (float("nan"), float("inf"), float("-inf"), True, "5"))
def test_invalid_time_settings_fail_before_start(field: str, value: object) -> None:
    with pytest.raises(ValueError):
        ServerSettings(**{field: value})


@pytest.mark.parametrize("failure_mode", ("send_failure", "slow_consumer"))
def test_send_failure_or_full_queue_aborts_and_removes_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_mode: str
) -> None:
    app = create_app(settings(tmp_path, send_queue_size=3))
    original = WebSocket.send_json
    target_socket: WebSocket | None = None

    async def failing_send(socket: WebSocket, data: object, mode: str = "text") -> None:
        # 只故障注入目标接收者，保留另外两条实际ASGI WebSocket连接收通知。
        if socket is target_socket:
            if failure_mode == "send_failure":
                raise OSError("injected send error")
            import asyncio

            await asyncio.sleep(30)
        await original(socket, data, mode=mode)

    monkeypatch.setattr(WebSocket, "send_json", failing_send)
    with TestClient(app) as client:
        with (
            client.websocket_connect("/ws") as first,
            client.websocket_connect("/ws") as second,
            client.websocket_connect("/ws") as third,
        ):
            peers = [first, second, third]
            seq = [1, 1, 1]
            for peer in peers:
                peer.receive_json()

            def action(seat: int, name: str, payload: dict | None = None) -> dict:
                snapshot = app.state.rooms.snapshot(
                    next(
                        member.session_id
                        for room in app.state.rooms.rooms.values()
                        for member in room.members
                        if member is not None and member.seat == seat
                    )
                )
                request = envelope(
                    seq[seat],
                    name,
                    room_id=snapshot["room_id"],
                    round_id=snapshot["round_id"],
                    expected_state_version=snapshot["state_version"],
                    payload=payload or {},
                )
                seq[seat] += 1
                peers[seat].send_json(request)
                result = receive_reply(peers[seat])
                assert result["accepted"], result
                return result

            first.send_json(envelope(1, "create_room", payload={"nickname": "故障甲"}))
            created = receive_reply(first)
            seq[0] = 2
            room_id = created["snapshot"]["room_id"]
            for index in (1, 2):
                peers[index].send_json(
                    envelope(1, "join_room", room_id=room_id, payload={"nickname": f"故障{index}"})
                )
                assert receive_reply(peers[index])["accepted"]
                seq[index] = 2
            for seat in range(3):
                action(seat, "ready", {"ready": True})
            action(0, "start_round")
            # 只故障注入网络发送，不改变任何规则状态；失败者无需收到确认。
            room = next(iter(app.state.rooms.rooms.values()))
            assert room.game is not None
            target_socket = app.state.connections[room.members[2].session_id].socket
            for _ in range(6 if failure_mode == "slow_consumer" else 1):
                third.send_json(envelope(seq[2], "heartbeat"))
                seq[2] += 1
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                room = next(iter(app.state.rooms.rooms.values()))
                if room.game is None and room.members[2] is None:
                    break
                time.sleep(0.01)
            assert room.game is None and room.members[2] is None
            assert room.last_result["status"] == "aborted"
            assert [member.total_score for member in room.members if member] == [0, 0]
            assert all(not member.ready for member in room.members if member)


def test_timeout_during_async_join_cannot_leave_a_ghost_member(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(settings(tmp_path, heartbeat_timeout=0.15, heartbeat_interval=0.05))
    entered, release, completed = threading.Event(), threading.Event(), threading.Event()
    with TestClient(app) as client:
        original = app.state.repository.ensure_player

        def delayed_ensure(nickname: str) -> int:
            entered.set()
            assert release.wait(2)
            result = original(nickname)
            completed.set()
            return result

        monkeypatch.setattr(app.state.repository, "ensure_player", delayed_ensure)
        try:
            with client.websocket_connect("/ws") as peer:
                peer.receive_json()
                peer.send_json(envelope(1, "create_room", payload={"nickname": "延迟入房"}))
                assert entered.wait(1)
                deadline = time.monotonic() + 1
                while app.state.connections and time.monotonic() < deadline:
                    time.sleep(0.01)
                assert not app.state.connections
                release.set()
                assert completed.wait(1)
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    # 构造/清理动作的全局锁已释放，才可确认不存在幽灵房间。
                    if not app.state.rooms._lock.locked() and not app.state.rooms.membership:
                        break
                    time.sleep(0.01)
                assert not app.state.rooms.membership and not app.state.rooms.rooms
        finally:
            release.set()
