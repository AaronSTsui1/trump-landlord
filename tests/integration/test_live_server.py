"""INT-SYNC/INT-PROTOCOL：独立服务进程和真实WebSocket传输。

三条连接是自动化协议夹具，不是产品机器人，也不能替代三台Windows真人验收。
正式服务正常随机发牌；本文件不添加指定牌序接口，不修改服务端规则。
"""

from __future__ import annotations

import asyncio
import copy
import json
import os
import socket
import sqlite3
import subprocess
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import httpx
import pytest
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

PROJECT_ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.integration


def free_tcp_port() -> int:
    """为测试进程申请一个当前空闲的回环TCP端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


class LiveServer:
    """每个测试独立的Uvicorn子进程、数据文件与日志。"""

    def __init__(
        self, directory: Path, *, heartbeat_timeout: float = 15, idle_timeout: float = 0
    ) -> None:
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.database = directory / "scores.sqlite3"
        self.log_path = directory / "server.log"
        self.heartbeat_timeout = heartbeat_timeout
        self.idle_timeout = idle_timeout
        self.port = free_tcp_port()
        self.process: subprocess.Popen[bytes] | None = None
        self.log_file: Any = None

    @property
    def ws_url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    async def __aenter__(self) -> LiveServer:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop()

    async def start(self) -> None:
        self.log_file = self.log_path.open("ab")
        command = [
            sys.executable,
            "-m",
            "trump_game.server",
            "--host",
            "127.0.0.1",
            "--port",
            str(self.port),
            "--database",
            str(self.database),
            "--discovery-port",
            "0",
            "--heartbeat-timeout",
            str(self.heartbeat_timeout),
            "--idle-timeout",
            str(self.idle_timeout),
        ]
        self.process = subprocess.Popen(
            command,
            cwd=PROJECT_ROOT,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"},
            stdin=subprocess.DEVNULL,
            stdout=self.log_file,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            async with httpx.AsyncClient(trust_env=False, timeout=0.5) as client:
                async with asyncio.timeout(15):
                    while True:
                        if self.process.poll() is not None:
                            pytest.fail(
                                f"服务启动失败：{self.log_path.read_text(encoding='utf-8')}"
                            )
                        try:
                            response = await client.get(f"http://127.0.0.1:{self.port}/health")
                            if response.status_code == 200:
                                assert isinstance(response.json(), dict)
                                break
                        except httpx.HTTPError:
                            pass
                        await asyncio.sleep(0.05)
        except BaseException:
            await self.stop()
            raise

    async def stop(self, *, force: bool = False) -> None:
        if self.process is not None and self.process.poll() is None:
            if force:
                self.process.kill()
            else:
                self.process.terminate()
            try:
                await asyncio.to_thread(self.process.wait, 5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                await asyncio.to_thread(self.process.wait, 5)
        if self.log_file is not None:
            self.log_file.close()
            self.log_file = None


class Peer:
    """单条真实WebSocket的请求关联和快照接收器，不自行裁决牌局。"""

    def __init__(self, websocket: ClientConnection, welcome: dict[str, Any]) -> None:
        self.websocket = websocket
        self.welcome = welcome
        self.next_seq = 1
        self.snapshot: dict[str, Any] | None = None
        self.pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.condition = asyncio.Condition()
        self.lock = asyncio.Lock()
        self.closed = asyncio.Event()
        self.reader = asyncio.create_task(self._read())
        self.heartbeat_task: asyncio.Task[None] | None = None

    @classmethod
    async def open(cls, url: str) -> Peer:
        websocket = await connect(url, proxy=None, open_timeout=5, close_timeout=1)
        welcome = json.loads(await asyncio.wait_for(websocket.recv(), 5))
        assert welcome["type"] == "welcome"
        assert welcome["protocol_version"] == 1
        assert welcome["session_id"]
        assert welcome["heartbeat_interval"] > 0
        assert welcome["heartbeat_timeout"] > 0
        return cls(websocket, welcome)

    async def __aenter__(self) -> Peer:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _read(self) -> None:
        try:
            async for raw in self.websocket:
                message = json.loads(raw)
                snapshot = message.get("snapshot")
                if snapshot is not None:
                    current = self.snapshot
                    if (
                        current is None
                        or current["room_id"] != snapshot["room_id"]
                        or snapshot["state_version"] >= current["state_version"]
                    ):
                        self.snapshot = snapshot
                    async with self.condition:
                        self.condition.notify_all()
                if message.get("type") == "reply":
                    pending = self.pending.get(message.get("request_id"))
                    if pending is not None and not pending.done():
                        pending.set_result(message)
        except ConnectionClosed:
            pass
        finally:
            self.closed.set()
            for pending in self.pending.values():
                if not pending.done():
                    pending.set_exception(ConnectionError("服务连接已关闭"))
            async with self.condition:
                self.condition.notify_all()

    def envelope(
        self,
        action: str,
        payload: dict[str, Any] | None = None,
        **overrides: Any,
    ) -> dict[str, Any]:
        snapshot = self.snapshot or {}
        return {
            "protocol_version": 1,
            "request_id": str(uuid4()),
            "client_seq": self.next_seq,
            "room_id": snapshot.get("room_id"),
            "round_id": snapshot.get("round_id"),
            "expected_state_version": snapshot.get("state_version"),
            "action": action,
            "payload": payload or {},
            **overrides,
        }

    async def send(self, request: dict[str, Any]) -> dict[str, Any]:
        async with self.lock:
            return await self._send_locked(request)

    async def _send_locked(self, request: dict[str, Any]) -> dict[str, Any]:
        request_id = request["request_id"]
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        try:
            await self.websocket.send(json.dumps(request, ensure_ascii=False))
            reply = await asyncio.wait_for(future, 5)
            self.next_seq = reply["next_client_seq"]
            return reply
        finally:
            self.pending.pop(request_id, None)
            if future.done() and not future.cancelled():
                # 空服退出可能恰好与测试保活任务取消竞争，及时收取消费关闭异常。
                future.exception()
            elif not future.done():
                future.cancel()

    async def action(
        self, action: str, payload: dict[str, Any] | None = None, **overrides: Any
    ) -> dict[str, Any]:
        async with self.lock:
            return await self._send_locked(self.envelope(action, payload, **overrides))

    async def sync(self) -> dict[str, Any]:
        reply = await self.action("sync")
        assert reply["accepted"], reply
        assert self.snapshot is not None
        return self.snapshot

    async def wait_snapshot(
        self, predicate: Callable[[dict[str, Any]], bool], timeout: float = 5
    ) -> dict[str, Any]:
        async with asyncio.timeout(timeout):
            async with self.condition:
                while self.snapshot is None or not predicate(self.snapshot):
                    if self.closed.is_set():
                        raise ConnectionError("等待快照时连接已关闭")
                    await self.condition.wait()
                return self.snapshot

    def keep_alive(self, interval: float = 0.15) -> None:
        async def heartbeat() -> None:
            while not self.closed.is_set():
                await asyncio.sleep(interval)
                reply = await self.action("heartbeat")
                assert reply["accepted"], reply

        self.heartbeat_task = asyncio.create_task(heartbeat())

    async def close(self) -> None:
        if self.heartbeat_task is not None:
            self.heartbeat_task.cancel()
            await asyncio.gather(self.heartbeat_task, return_exceptions=True)
        await self.websocket.close()
        await asyncio.gather(self.reader, return_exceptions=True)


def accepted(reply: dict[str, Any]) -> dict[str, Any]:
    assert reply["accepted"], reply
    return reply


def rejected(reply: dict[str, Any], code: str | None = None) -> dict[str, Any]:
    assert reply["accepted"] is False, reply
    assert reply["error_code"] and reply["message"], reply
    if code is not None:
        assert reply["error_code"] == code, reply
    return reply


def public_projection(snapshot: dict[str, Any]) -> dict[str, Any]:
    """仅去掉接收者字段，剩余公共状态必须逐字段相同。"""
    public = copy.deepcopy(snapshot)
    public.pop("you_seat")
    if public["game"] is not None:
        public["game"].pop("seat")
        public["game"].pop("hand")
    return public


async def synchronize(peers: list[Peer]) -> list[dict[str, Any]]:
    snapshots = list(await asyncio.gather(*(peer.sync() for peer in peers)))
    public = [public_projection(snapshot) for snapshot in snapshots]
    assert all(snapshot == public[0] for snapshot in public)
    return snapshots


async def create_three(stack: AsyncExitStack, server: LiveServer) -> list[Peer]:
    peers = [await stack.enter_async_context(await Peer.open(server.ws_url)) for _ in range(3)]
    assert len({peer.welcome["session_id"] for peer in peers}) == 3
    created = accepted(await peers[0].action("create_room", {"nickname": "房主甲"}))
    room_id = created["snapshot"]["room_id"]
    assert len(room_id) == 6 and room_id.isdigit()
    for peer, nickname in zip(peers[1:], ("农民乙", "农民丙"), strict=True):
        accepted(await peer.action("join_room", {"nickname": nickname}, room_id=room_id))
    snapshots = await synchronize(peers)
    assert [snapshot["you_seat"] for snapshot in snapshots] == [0, 1, 2]
    assert all(snapshot["phase"] == "lobby" for snapshot in snapshots)
    assert all(snapshot["game"] is None for snapshot in snapshots)
    assert [player["total_score"] for player in snapshots[0]["players"]] == [0, 0, 0]
    return peers


async def ready_and_start(peers: list[Peer]) -> list[dict[str, Any]]:
    for peer in peers:
        await peer.sync()
        accepted(await peer.action("ready", {"ready": True}))
    await peers[0].sync()
    host = peers[peers[0].snapshot["host_seat"]]
    await host.sync()
    accepted(await host.action("start_round"))
    return await synchronize(peers)


async def choose_landlord(peers: list[Peer]) -> int:
    snapshots = await synchronize(peers)
    current = snapshots[0]["game"]["current_seat"]
    accepted(await peers[current].action("bid", {"score": 3}))
    snapshots = await synchronize(peers)
    assert snapshots[0]["phase"] == "playing"
    assert snapshots[0]["game"]["landlord_seat"] == current
    return current


async def test_three_real_sockets_sync_protocol_guards_abort_and_next_round(tmp_path: Path) -> None:
    async with LiveServer(tmp_path) as server, AsyncExitStack() as stack:
        peers = await create_three(stack, server)
        fourth = await stack.enter_async_context(await Peer.open(server.ws_url))
        rejected(
            await fourth.action(
                "join_room", {"nickname": "第四人"}, room_id=peers[0].snapshot["room_id"]
            ),
            "ROOM_FULL",
        )
        rejected(await peers[0].action("start_round"), "NOT_ALL_READY")
        rejected(await peers[1].action("start_round"), "HOST_ONLY")
        snapshots = await ready_and_start(peers)
        first_bidder = snapshots[0]["game"]["first_bid_seat"]
        original_round_id = snapshots[0]["round_id"]
        hands = [{card["card_id"] for card in snapshot["game"]["hand"]} for snapshot in snapshots]
        assert all(len(hand) == 17 for hand in hands)
        assert not hands[0] & hands[1] and not hands[1] & hands[2] and not hands[0] & hands[2]
        for snapshot in snapshots:
            assert snapshot["game"]["bottom"] == []
            assert "hands" not in snapshot["game"]
            assert snapshot["game"]["hand_counts"] == [17, 17, 17]
        landlord = await choose_landlord(peers)
        snapshots = await synchronize(peers)
        bottom = snapshots[0]["game"]["bottom"]
        assert len(bottom) == 3
        assert all(snapshot["game"]["bottom"] == bottom for snapshot in snapshots)
        assert snapshots[landlord]["game"]["hand_counts"][landlord] == 20
        assert {card["card_id"] for card in bottom}.issubset(
            card["card_id"] for card in snapshots[landlord]["game"]["hand"]
        )

        # 格式错误/乱序不消费序号；业务错误消费序号但不改牌局版本。
        current = peers[landlord]
        before_seq = current.next_seq
        request = current.envelope("play", {"card_ids": [], "seat": (landlord + 1) % 3})
        rejected(await current.send(request), "VALIDATION_ERROR")
        assert current.next_seq == before_seq
        request = current.envelope("pass", client_seq=before_seq + 10)
        rejected(await current.send(request), "OUT_OF_ORDER")
        assert current.next_seq == before_seq
        before_version = current.snapshot["state_version"]
        rejected(await current.action("pass"), "CANNOT_PASS")
        assert current.next_seq == before_seq + 1
        assert current.snapshot["state_version"] == before_version
        rejected(await current.action("play", {"card_ids": ["forged-card-id"]}), "CARD_NOT_OWNED")
        assert current.snapshot["state_version"] == before_version
        rejected(
            await current.action(
                "play",
                {"card_ids": [current.snapshot["game"]["hand"][0]["card_id"]]},
                expected_state_version=before_version - 1,
            ),
            "STALE_STATE",
        )
        rejected(
            await current.action(
                "play",
                {"card_ids": [current.snapshot["game"]["hand"][0]["card_id"]]},
                round_id=str(uuid4()),
            ),
            "ROUND_MISMATCH",
        )
        other = peers[(landlord + 1) % 3]
        rejected(
            await other.action(
                "play", {"card_ids": [other.snapshot["game"]["hand"][0]["card_id"]]}
            ),
            "NOT_YOUR_TURN",
        )
        assert current.snapshot["state_version"] == before_version

        request = current.envelope(
            "play", {"card_ids": [current.snapshot["game"]["hand"][0]["card_id"]]}
        )
        first_reply = accepted(await current.send(request))
        assert (await current.send(request)) == first_reply
        next_seq = current.next_seq
        conflict = {**request, "payload": {"card_ids": []}}
        rejected(await current.send(conflict), "REQUEST_ID_CONFLICT")
        assert current.next_seq == next_seq
        snapshots = await synchronize(peers)
        assert snapshots[0]["game"]["hand_counts"][landlord] == 19
        assert snapshots[0]["game"]["play_counts"][landlord] == 1
        for offset in (1, 2):
            peer = peers[(landlord + offset) % 3]
            await peer.sync()
            accepted(await peer.action("pass"))
        snapshots = await synchronize(peers)
        assert snapshots[0]["game"]["current_seat"] == landlord
        assert snapshots[0]["game"]["table_pattern"] is None

        disconnected_seat = (landlord + 1) % 3
        await peers[disconnected_seat].close()
        survivors = [peer for index, peer in enumerate(peers) if index != disconnected_seat]
        for peer in survivors:
            snapshot = await peer.wait_snapshot(lambda state: state["phase"] == "lobby")
            assert snapshot["last_result"] is not None
            assert snapshot["players"][disconnected_seat] is None
            assert all(
                player["total_score"] == 0 and not player["ready"]
                for player in snapshot["players"]
                if player is not None
            )
        replacement = await stack.enter_async_context(await Peer.open(server.ws_url))
        nickname = ("房主甲", "农民乙", "农民丙")[disconnected_seat]
        accepted(
            await replacement.action(
                "join_room", {"nickname": nickname}, room_id=survivors[0].snapshot["room_id"]
            )
        )
        peers[disconnected_seat] = replacement
        await synchronize(peers)
        assert replacement.snapshot["you_seat"] == disconnected_seat
        snapshots = await ready_and_start(peers)
        assert snapshots[0]["round_id"] != original_round_id
        assert snapshots[0]["game"]["first_bid_seat"] == (first_bidder + 1) % 3


async def test_normal_random_deal_settlement_persists_after_server_restart(tmp_path: Path) -> None:
    server = LiveServer(tmp_path)
    totals: dict[str, int] = {}
    async with server, AsyncExitStack() as stack:
        peers = await create_three(stack, server)
        await ready_and_start(peers)
        landlord = await choose_landlord(peers)
        # 自动化协议夹具只提交真人同样可选的合法操作；正式服务无自动出牌入口。
        # 实际随机发牌，地主每次领出自己的一张实体牌，两农民明确发送不要。
        for remaining in range(20, 0, -1):
            peer = peers[landlord]
            await peer.sync()
            card_id = peer.snapshot["game"]["hand"][0]["card_id"]
            request = peer.envelope("play", {"card_ids": [card_id]})
            played = accepted(await peer.send(request))
            if remaining > 1:
                for offset in (1, 2):
                    farmer = peers[(landlord + offset) % 3]
                    await farmer.sync()
                    accepted(await farmer.action("pass"))
            else:
                # 致胜请求原样回放应返回原回复，不再次执行已结束局或重复记分。
                assert await peer.send(request) == played
                assert await peer.send(request) == played
        snapshots = await synchronize(peers)
        assert snapshots[0]["phase"] == "lobby"
        assert snapshots[0]["game"] is None
        result = snapshots[0]["last_result"]
        assert result["status"] == "finished"
        assert result["winner"] == "landlord"
        assert result["landlord_seat"] == result["winner_seat"] == landlord
        assert result["base_score"] == 3
        assert result["multiplier"] == 2
        assert result["spring"] and not result["anti_spring"]
        assert result["bombs"] == result["rockets"] == 0
        assert sum(result["deltas"]) == 0
        players = snapshots[0]["players"]
        assert players[landlord]["total_score"] == 12
        assert sorted(player["total_score"] for player in players) == [-6, -6, 12]
        assert sum(player["total_score"] for player in players) == 0
        assert all(not player["ready"] for player in players)
        totals = {player["nickname"]: player["total_score"] for player in players}
        with sqlite3.connect(server.database) as connection:
            stored = dict(connection.execute("SELECT display_nickname,total_score FROM scores"))
            assert stored == totals
            assert connection.execute("SELECT count(*) FROM applied_rounds").fetchone() == (1,)
    # 新进程重开同一SQLite，房间不会恢复，但昵称累计分应保留。
    server.port = free_tcp_port()
    async with server, AsyncExitStack() as stack:
        peers = [await stack.enter_async_context(await Peer.open(server.ws_url)) for _ in range(3)]
        accepted(await peers[0].action("create_room", {"nickname": "房主甲"}))
        room_id = peers[0].snapshot["room_id"]
        for peer, nickname in zip(peers[1:], ("农民乙", "农民丙"), strict=True):
            accepted(await peer.action("join_room", {"nickname": nickname}, room_id=room_id))
        snapshots = await synchronize(peers)
        assert {p["nickname"]: p["total_score"] for p in snapshots[0]["players"]} == totals


async def test_silent_client_heartbeat_timeout_aborts_without_score(tmp_path: Path) -> None:
    async with LiveServer(tmp_path, heartbeat_timeout=1) as server, AsyncExitStack() as stack:
        peers = await create_three(stack, server)
        for peer in peers:
            peer.keep_alive()
        await ready_and_start(peers)
        await choose_landlord(peers)
        silent = peers[2]
        silent.heartbeat_task.cancel()
        await asyncio.gather(silent.heartbeat_task, return_exceptions=True)
        await asyncio.wait_for(silent.closed.wait(), 5)
        for peer in peers[:2]:
            snapshot = await peer.wait_snapshot(lambda state: state["phase"] == "lobby")
            assert snapshot["players"][2] is None
            assert all(
                player["total_score"] == 0 for player in snapshot["players"] if player is not None
            )
            assert snapshot["last_result"] is not None


async def test_server_process_kill_closes_real_clients(tmp_path: Path) -> None:
    server = LiveServer(tmp_path)
    async with server, AsyncExitStack() as stack:
        peers = await create_three(stack, server)
        await ready_and_start(peers)
        await choose_landlord(peers)
        await server.stop(force=True)
        await asyncio.wait_for(asyncio.gather(*(peer.closed.wait() for peer in peers)), 5)
        assert all(peer.closed.is_set() for peer in peers)
    server.port = free_tcp_port()
    async with server, AsyncExitStack() as stack:
        # create_three同时断言同名玩家累计分仍全为0；中断牌局没有补算。
        peers = await create_three(stack, server)
        assert peers[0].snapshot["round_id"] is None
        assert peers[0].snapshot["last_result"] is None


async def test_real_wire_malformed_json_binary_and_forged_fields_do_not_consume_sequence(
    tmp_path: Path,
) -> None:
    async with (
        LiveServer(tmp_path) as server,
        connect(server.ws_url, proxy=None, open_timeout=5, close_timeout=1) as websocket,
    ):
        welcome = json.loads(await asyncio.wait_for(websocket.recv(), 5))
        assert welcome["type"] == "welcome"
        base = {
            "protocol_version": 1,
            "request_id": str(uuid4()),
            "client_seq": 1,
            "room_id": None,
            "round_id": None,
            "expected_state_version": None,
            "action": "sync",
            "payload": {},
        }
        # 使用真实线上JSON解码：重复字段、非有限数、二进制不能经Python对象预先过滤。
        invalid_messages: tuple[str | bytes, ...] = (
            "not-json",
            "[]",
            '{"client_seq":1,"client_seq":2}',
            json.dumps({**base, "client_seq": float("nan")}),
            json.dumps({**base, "protocol_version": True}),
            json.dumps({**base, "client_seq": True}),
            json.dumps({**base, "expected_state_version": 1.0}),
            json.dumps({**base, "session_id": welcome["session_id"], "seat": 0}),
            json.dumps({**base, "action": "bid", "payload": {"score": True}}),
            json.dumps({**base, "action": "ready", "payload": {"ready": 1}}),
            json.dumps({**base, "action": "play", "payload": {"card_ids": ["S3", "S3"]}}),
            json.dumps({**base, "action": "play", "payload": {"card_ids": ["S3"], "winner": 0}}),
            json.dumps({**base, "payload": {"total_score": 1000, "multiplier": 999}}),
            b'{"action":"sync"}',
        )
        for raw in invalid_messages:
            await websocket.send(raw)
            async with asyncio.timeout(5):
                while True:
                    reply = json.loads(await websocket.recv())
                    if reply.get("type") == "reply":
                        break
            rejected(reply, "VALIDATION_ERROR")
            assert reply["next_client_seq"] == 1
            assert reply["snapshot"] is None
        await websocket.send(json.dumps(base))
        async with asyncio.timeout(5):
            while True:
                reply = json.loads(await websocket.recv())
                if reply.get("type") == "reply":
                    break
        accepted(reply)
        assert reply["request_id"] == base["request_id"]
        assert reply["client_seq"] == 1 and reply["next_client_seq"] == 2


async def test_external_sqlite_lock_keeps_health_and_other_heartbeat_responsive(
    tmp_path: Path,
) -> None:
    async with LiveServer(tmp_path) as server, AsyncExitStack() as stack:
        observer = await stack.enter_async_context(await Peer.open(server.ws_url))
        creator = await stack.enter_async_context(await Peer.open(server.ws_url))
        joiner = await stack.enter_async_context(await Peer.open(server.ws_url))
        async with httpx.AsyncClient(trust_env=False, timeout=0.75) as http:
            # 分别在创建和加入的实际INSERT上持有外部写锁，不能阻塞ASGI事件循环。
            for peer, action, nickname in (
                (creator, "create_room", "锁内创建"),
                (joiner, "join_room", "锁内加入"),
            ):
                room_id = None if action == "create_room" else creator.snapshot["room_id"]
                with sqlite3.connect(server.database, isolation_level=None) as external:
                    external.execute("BEGIN IMMEDIATE")
                    request = peer.envelope(action, {"nickname": nickname}, room_id=room_id)
                    blocked = asyncio.create_task(peer.send(request))
                    try:
                        async with asyncio.timeout(1):
                            while request["request_id"] not in peer.pending:
                                await asyncio.sleep(0)
                        # 轮询健康并发送另一真实连接的心跳，同时给服务端处理写请求的机会。
                        deadline = asyncio.get_running_loop().time() + 0.25
                        probes = 0
                        while asyncio.get_running_loop().time() < deadline:
                            response = await http.get(f"http://127.0.0.1:{server.port}/health")
                            assert response.status_code == 200
                            assert response.json()["connections"] == 3
                            heartbeat = await asyncio.wait_for(observer.action("heartbeat"), 0.75)
                            accepted(heartbeat)
                            assert not blocked.done(), "外部写锁未释放时入房动作不应提交"
                            probes += 1
                            await asyncio.sleep(0.025)
                        assert probes >= 2
                    finally:
                        external.execute("ROLLBACK")
                        result = await asyncio.wait_for(blocked, 5)
                    accepted(result)
            snapshots = await synchronize([creator, joiner])
            players = snapshots[0]["players"]
            assert [player["nickname"] for player in players if player] == ["锁内创建", "锁内加入"]
            assert sum(player is not None for player in players) == 2
            assert snapshots[0]["you_seat"] == 0 and snapshots[1]["you_seat"] == 1
            assert observer.snapshot is None
            await joiner.close()
            snapshot = await creator.wait_snapshot(lambda state: state["players"][1] is None)
            assert sum(player is not None for player in snapshot["players"]) == 1
            await creator.close()
            # 两次受阻动作释放后均只有绑定连接的成员；连接关闭不能遗留幽灵座位。
            heartbeat = accepted(await observer.action("heartbeat"))
            assert heartbeat["snapshot"] is None
        with sqlite3.connect(server.database) as connection:
            assert connection.execute("SELECT count(*) FROM scores").fetchone() == (2,)
            assert connection.execute("SELECT count(*) FROM applied_rounds").fetchone() == (0,)


async def test_idle_server_exits_despite_heartbeats_from_unjoined_connection(
    tmp_path: Path,
) -> None:
    async with LiveServer(tmp_path, idle_timeout=1) as server, AsyncExitStack() as stack:
        peer = await stack.enter_async_context(await Peer.open(server.ws_url))
        accepted(await peer.action("heartbeat"))
        assert peer.snapshot is None
        peer.keep_alive(0.1)
        assert server.process is not None
        # 活跃但从未入房的连接不是成员，不能延长空服生命周期。
        returncode = await asyncio.wait_for(asyncio.to_thread(server.process.wait, 5), 6)
        assert returncode == 0
        await asyncio.wait_for(peer.closed.wait(), 2)
        assert peer.closed.is_set()


async def test_disconnect_while_sqlite_blocks_join_cannot_leave_ghost_member(
    tmp_path: Path,
) -> None:
    async with LiveServer(tmp_path) as server, AsyncExitStack() as stack:
        host = await stack.enter_async_context(await Peer.open(server.ws_url))
        joiner = await stack.enter_async_context(await Peer.open(server.ws_url))
        accepted(await host.action("create_room", {"nickname": "仍在线房主"}))
        original_version = host.snapshot["state_version"]
        with sqlite3.connect(server.database, isolation_level=None) as external:
            external.execute("BEGIN IMMEDIATE")
            blocked = asyncio.create_task(
                joiner.action(
                    "join_room", {"nickname": "途中断线"}, room_id=host.snapshot["room_id"]
                )
            )
            try:
                async with asyncio.timeout(1):
                    while not joiner.pending:
                        await asyncio.sleep(0)
                await asyncio.sleep(0.1)
                assert not blocked.done()
                # 直接中断TCP，令连接在实际SQLite操作等待期间消失。
                joiner.websocket.transport.abort()
                await asyncio.wait_for(joiner.closed.wait(), 2)
                with pytest.raises(ConnectionError):
                    await blocked
            finally:
                external.execute("ROLLBACK")
                await asyncio.gather(blocked, return_exceptions=True)
        async with asyncio.timeout(5):
            while True:
                snapshot = await host.sync()
                if snapshot["state_version"] >= original_version + 2:
                    break
                await asyncio.sleep(0.025)
        assert snapshot["players"][1:] == [None, None]
        assert snapshot["host_seat"] == 0
        # 同昵称换一条真实连接能够重新占座，证明旧membership已经清理。
        replacement = await stack.enter_async_context(await Peer.open(server.ws_url))
        accepted(
            await replacement.action(
                "join_room", {"nickname": "途中断线"}, room_id=host.snapshot["room_id"]
            )
        )
        snapshots = await synchronize([host, replacement])
        assert snapshots[1]["you_seat"] == 1
        assert snapshots[0]["players"][2] is None
