"""FastAPI真实WebSocket服务：连接身份、去重、顺序及存活检测。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import OrderedDict, deque
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from trump_game.common.logging import configure_server_logging
from trump_game.core.errors import RuleError
from trump_game.protocol.messages import parse_request
from trump_game.server.discovery import DiscoveryProtocol
from trump_game.server.rooms import RoomService
from trump_game.server.settings import ServerSettings
from trump_game.storage.scores import ScoreRepository, StorageError

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class Connection:
    socket: WebSocket
    session_id: str
    outgoing: asyncio.Queue[dict[str, Any]]
    next_seq: int = 1
    seen_at: float = field(default_factory=time.monotonic)
    recent_messages: deque[float] = field(default_factory=deque)
    cache: OrderedDict[str, tuple[str, dict[str, Any]]] = field(default_factory=OrderedDict)
    closed: bool = False
    processing: asyncio.Task[Any] | None = None
    writer: asyncio.Task[None] | None = None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("重复JSON字段")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("非法JSON数值")


def create_app(settings: ServerSettings | None = None) -> FastAPI:
    """应用工厂；测试和正式启动走同一网络实现。"""
    config = settings or ServerSettings()
    connections: dict[str, Connection] = {}
    background: set[asyncio.Task[Any]] = set()
    instance_id = str(uuid4())
    rooms: RoomService

    def spawn(coroutine: Any) -> None:
        task = asyncio.create_task(coroutine)
        background.add(task)
        task.add_done_callback(background.discard)

    async def drop(connection: Connection, reason: str) -> None:
        if connection.closed:
            return
        # 先让权威房间中止，再关闭网络；关闭失败也不能让牌局继续。
        connection.closed = True
        connections.pop(connection.session_id, None)
        # 等待已接收动作提交/回滚，再移除成员；防止异步读库后的入房成为幽灵座位。
        processing = connection.processing
        if processing is not None and processing is not asyncio.current_task():
            await asyncio.gather(asyncio.shield(processing), return_exceptions=True)
        await rooms.disconnect(connection.session_id, reason)
        if connection.writer is not None and connection.writer is not asyncio.current_task():
            connection.writer.cancel()
        with suppress(Exception):
            await asyncio.wait_for(connection.socket.close(code=1001, reason=reason), timeout=2)

    def emit(session_id: str, message: dict[str, Any]) -> None:
        connection = connections.get(session_id)
        if connection is None or connection.closed:
            return
        try:
            connection.outgoing.put_nowait(message)
        except asyncio.QueueFull:
            # 慢接收者不能阻塞其他两人，也不能无限积累过期快照。
            spawn(drop(connection, "客户端接收消息过慢，连接中止"))

    async def writer(connection: Connection) -> None:
        try:
            while not connection.closed:
                message = await connection.outgoing.get()
                await asyncio.wait_for(connection.socket.send_json(message), timeout=5)
        except (Exception, asyncio.CancelledError):
            if not connection.closed:
                await drop(connection, "发送消息失败，玩家断线")

    async def monitor() -> None:
        interval = min(config.heartbeat_interval, config.heartbeat_timeout / 3)
        last_ping = 0.0
        while True:
            await asyncio.sleep(interval)
            now = time.monotonic()
            for connection in list(connections.values()):
                if now - connection.seen_at >= config.heartbeat_timeout:
                    spawn(drop(connection, "心跳超时，玩家断线"))
                elif now - last_ping >= config.heartbeat_interval:
                    emit(connection.session_id, {"type": "heartbeat", "protocol_version": 1})
            if now - last_ping >= config.heartbeat_interval:
                last_ping = now

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        nonlocal rooms
        configure_server_logging(config.log_directory)
        repository = ScoreRepository(config.database)
        rooms = RoomService(repository, emit)
        app.state.rooms = rooms
        app.state.repository = repository
        app.state.connections = connections
        discovery = None
        if config.discovery_port:
            try:
                discovery, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                    lambda: DiscoveryProtocol(instance_id, config.port, rooms.has_room),
                    local_addr=("0.0.0.0", config.discovery_port),
                    allow_broadcast=True,
                )
            except OSError:
                logger.warning("UDP发现端口不可用，可手填服务器地址加入")
        heartbeat_task = asyncio.create_task(monitor())
        logger.info("server_started instance=%s port=%s", instance_id, config.port)
        try:
            yield
        finally:
            heartbeat_task.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat_task
            if discovery is not None:
                discovery.close()
            for connection in list(connections.values()):
                await drop(connection, "服务器正在停止")
            # 已入锁的持久化必须完成再关仓库，停服不能取消半途的断线清理。
            if background:
                await asyncio.gather(*list(background), return_exceptions=True)
            close = getattr(repository, "close", None)
            if close is not None:
                close()

    app = FastAPI(title="Trump LAN Server", lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "protocol_version": 1,
            "instance_id": instance_id,
            "pid": os.getpid(),
            "port": config.port,
            "connections": len(connections),
        }

    def reply(
        connection: Connection,
        request_id: Any = None,
        client_seq: Any = None,
        *,
        accepted: bool = False,
        code: str | None = None,
        message: str = "操作已接受",
        snapshot: Any = None,
    ) -> dict[str, Any]:
        return {
            "type": "reply",
            "request_id": request_id if isinstance(request_id, str) else None,
            "client_seq": client_seq if type(client_seq) is int else None,
            "accepted": accepted,
            "error_code": code,
            "message": message,
            "next_client_seq": connection.next_seq,
            "snapshot": snapshot,
        }

    async def process(connection: Connection, raw_text: str) -> None:
        if connection.closed:
            return
        if len(raw_text.encode("utf-8")) > config.max_message_bytes:
            emit(
                connection.session_id,
                reply(connection, code="MESSAGE_TOO_LARGE", message="消息过大"),
            )
            return
        now = time.monotonic()
        while connection.recent_messages and now - connection.recent_messages[0] > 1:
            connection.recent_messages.popleft()
        connection.recent_messages.append(now)
        if len(connection.recent_messages) > config.max_messages_per_second:
            emit(
                connection.session_id,
                reply(connection, code="RATE_LIMITED", message="操作过于频繁"),
            )
            return
        raw: dict[str, Any] = {}
        try:
            decoded = json.loads(
                raw_text, object_pairs_hook=_unique_object, parse_constant=_reject_constant
            )
            if not isinstance(decoded, dict):
                raise ValueError("请求必须是对象")
            raw = decoded
            fingerprint = json.dumps(raw, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
            request_id = raw.get("request_id")
            if isinstance(request_id, str) and request_id in connection.cache:
                original, cached = connection.cache[request_id]
                if original == fingerprint:
                    emit(connection.session_id, cached)
                else:
                    emit(
                        connection.session_id,
                        reply(
                            connection,
                            request_id,
                            raw.get("client_seq"),
                            code="REQUEST_ID_CONFLICT",
                            message="请求标识不能用于不同操作",
                            snapshot=rooms.snapshot(connection.session_id),
                        ),
                    )
                return
            request = parse_request(raw)
        except (ValueError, TypeError, ValidationError, RecursionError):
            emit(
                connection.session_id,
                reply(
                    connection,
                    raw.get("request_id"),
                    raw.get("client_seq"),
                    code="VALIDATION_ERROR",
                    message="消息格式或字段无效，请检查协议",
                ),
            )
            return
        if request.client_seq != connection.next_seq:
            emit(
                connection.session_id,
                reply(
                    connection,
                    request.request_id,
                    request.client_seq,
                    code="OUT_OF_ORDER",
                    message="请求序号不连续，请按下一序号重新提交",
                    snapshot=rooms.snapshot(connection.session_id),
                ),
            )
            return
        connection.next_seq += 1
        connection.seen_at = now
        try:
            # 心跳只确认连接存活，不等待数据库或房间动作锁，也不读取未提交状态。
            snapshot = (
                None
                if request.action == "heartbeat"
                else await rooms.handle(connection.session_id, request)
            )
            result = reply(
                connection, request.request_id, request.client_seq, accepted=True, snapshot=snapshot
            )
        except RuleError as exc:
            result = reply(
                connection,
                request.request_id,
                request.client_seq,
                code=exc.code,
                message=exc.message,
                snapshot=rooms.snapshot(connection.session_id),
            )
        except StorageError:
            logger.exception(
                "storage_error room=%s request=%s", request.room_id, request.request_id
            )
            result = reply(
                connection,
                request.request_id,
                request.client_seq,
                code="STORAGE_ERROR",
                message="积分存储不可用，请检查服务器磁盘",
                snapshot=rooms.snapshot(connection.session_id),
            )
        except Exception:
            logger.exception("action_error room=%s request=%s", request.room_id, request.request_id)
            await rooms.disconnect(connection.session_id, "服务器内部错误，本局中止")
            result = reply(
                connection,
                request.request_id,
                request.client_seq,
                code="INTERNAL_ERROR",
                message="服务器处理异常，本局已中止",
                snapshot=rooms.snapshot(connection.session_id),
            )
        connection.cache[request.request_id] = (fingerprint, result)
        while len(connection.cache) > config.replay_cache_size:
            connection.cache.popitem(last=False)
        emit(connection.session_id, result)
        logger.info(
            "action room=%s round=%s request=%s action=%s accepted=%s code=%s",
            request.room_id,
            request.round_id,
            request.request_id,
            request.action,
            result["accepted"],
            result["error_code"],
        )

    @app.websocket("/ws")
    async def websocket_endpoint(socket: WebSocket) -> None:
        await socket.accept()
        session_id = str(uuid4())
        connection = Connection(socket, session_id, asyncio.Queue(config.send_queue_size))
        connections[session_id] = connection
        connection.writer = asyncio.create_task(writer(connection))
        emit(
            session_id,
            {
                "type": "welcome",
                "session_id": session_id,
                "protocol_version": 1,
                "heartbeat_interval": config.heartbeat_interval,
                "heartbeat_timeout": config.heartbeat_timeout,
            },
        )
        try:
            while not connection.closed:
                message = await socket.receive()
                # 心跳清理可在receive等待期间完成，旧包不得重新创建无连接成员。
                if connection.closed:
                    break
                if message["type"] == "websocket.disconnect":
                    break
                if "text" not in message or message["text"] is None:
                    emit(
                        session_id,
                        reply(connection, code="VALIDATION_ERROR", message="请发送JSON文本"),
                    )
                    continue
                processing = asyncio.create_task(process(connection, message["text"]))
                connection.processing = processing
                try:
                    await processing
                finally:
                    connection.processing = None
        except WebSocketDisconnect:
            pass
        except Exception:
            logger.exception("websocket_error")
        finally:
            await drop(connection, "玩家连接断开，本局中止")
            if connection.writer is not None:
                await asyncio.gather(connection.writer, return_exceptions=True)

    return app
