"""Qt事件驱动WebSocket适配器；只提交意图，不决定任何游戏规则。"""

from __future__ import annotations

import copy
import json
import math
import time
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkProxy
from PySide6.QtWebSockets import QWebSocket


@dataclass(slots=True)
class PendingRequest:
    action: str
    envelope: dict[str, Any]
    serialized: str
    sent_at: float
    internal: bool
    retransmitted: bool = False


class GameConnection(QObject):
    """所有请求单线串行，收到welcome后才允许进入房间流程。"""

    snapshot_changed = Signal(dict)
    connected = Signal()
    disconnected = Signal(str)
    error = Signal(str)
    busy_changed = Signal(bool)
    action_finished = Signal(str, bool, dict)
    reply_received = Signal(dict)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.snapshot: dict[str, Any] | None = None
        self.is_connected = False
        self.busy = False
        self.endpoint = ""
        self._socket: QWebSocket | None = None
        self._generation = 0
        self._next_seq = 1
        self._pending: PendingRequest | None = None
        self._deferred: tuple[str, dict[str, Any], str | None] | None = None
        self._need_sync = False
        self._heartbeat_interval = 5.0
        self._heartbeat_timeout = 15.0
        self._last_received = 0.0
        self._last_sent = 0.0
        self._opened_at = 0.0
        self._request_timeout = 6.0
        self._timer = QTimer(self)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._tick)

    def _set_busy(self, value: bool) -> None:
        if self.busy != value:
            self.busy = value
            self.busy_changed.emit(value)

    def connect_to(self, host: str, port: int) -> None:
        """异步连接，旧socket所有回调经代次过滤，不能污染新会话。"""
        if (
            not isinstance(host, str)
            or not host.strip()
            or type(port) is not int
            or not 1 <= port <= 65535
        ):
            self.error.emit("服务器地址或端口无效。")
            return
        self._dispose_socket()
        self.snapshot = None
        self._next_seq = 1
        self._pending = None
        self._deferred = None
        self._need_sync = False
        self._set_busy(False)
        self.endpoint = f"{host.strip()}:{port}"
        self._opened_at = self._last_received = self._last_sent = time.monotonic()
        generation = self._generation
        socket = QWebSocket(parent=self)
        # 局域网直连不能受系统HTTP代理影响；每次新建连接均显式禁用代理。
        socket.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self._socket = socket
        socket.textMessageReceived.connect(lambda raw: self._on_text(generation, raw))
        socket.disconnected.connect(lambda: self._on_disconnected(generation))
        socket.errorOccurred.connect(lambda _code: self._on_socket_error(generation))
        url = QUrl()
        url.setScheme("ws")
        url.setHost(host.strip())
        url.setPort(port)
        url.setPath("/ws")
        socket.open(url)
        self._timer.start()

    def _dispose_socket(self) -> None:
        self._generation += 1
        self.is_connected = False
        if self._socket is not None:
            old, self._socket = self._socket, None
            old.abort()
            old.deleteLater()
        self._timer.stop()

    def disconnect_from_server(self) -> None:
        self._end_connection("已断开服务器连接。", report_error=False)

    def _end_connection(self, reason: str, *, report_error: bool = True) -> None:
        had_session = self._socket is not None
        self._dispose_socket()
        self._pending = None
        self._deferred = None
        self._need_sync = False
        self.snapshot = None
        self._set_busy(False)
        if report_error:
            self.error.emit(reason)
        if had_session:
            self.disconnected.emit(reason)

    def _on_disconnected(self, generation: int) -> None:
        if generation == self._generation:
            self._end_connection("服务器连接已断开，未完成的牌局已中止。")

    def _on_socket_error(self, generation: int) -> None:
        if generation == self._generation and self._socket is not None:
            self._end_connection(f"无法连接服务器：{self._socket.errorString()}")

    def send_action(
        self, action: str, payload: dict[str, Any] | None = None, *, room_id: str | None = None
    ) -> bool:
        """只允许一项用户意图待确认；心跳先发出时将此意图排队而不抢占序号。"""
        if not self.is_connected or self._socket is None:
            self.error.emit("请先连接服务器。")
            return False
        if self.busy or self._deferred is not None:
            self.error.emit("上一项操作尚未确认，请稍候。")
            return False
        if not isinstance(action, str) or payload is not None and not isinstance(payload, dict):
            self.error.emit("操作参数无效。")
            return False
        if action == "heartbeat":
            if self._pending is not None:
                return False
            self._send_now(action, payload or {}, room_id, internal=True)
            return True
        self._set_busy(True)
        if self._pending is not None:
            self._deferred = (action, copy.deepcopy(payload or {}), room_id)
        else:
            self._send_now(action, payload or {}, room_id, internal=False)
        return True

    def _send_now(
        self, action: str, payload: dict[str, Any], room_id: str | None, *, internal: bool
    ) -> None:
        if self._socket is None:
            return
        snapshot = self.snapshot
        context_room = room_id if room_id is not None else (snapshot or {}).get("room_id")
        envelope = {
            "protocol_version": 1,
            "request_id": str(uuid4()),
            "client_seq": self._next_seq,
            "room_id": context_room,
            "round_id": (snapshot or {}).get("round_id"),
            "expected_state_version": (snapshot or {}).get("state_version"),
            "action": action,
            "payload": copy.deepcopy(payload),
        }
        if action in ("create_room", "join_room", "heartbeat"):
            envelope["round_id"] = envelope["expected_state_version"] = None
            if action != "join_room":
                envelope["room_id"] = None
        raw = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"))
        now = time.monotonic()
        self._pending = PendingRequest(action, envelope, raw, now, internal)
        self._last_sent = now
        self._socket.sendTextMessage(raw)

    def _on_text(self, generation: int, raw: str) -> None:
        if generation != self._generation:
            return
        try:
            message = json.loads(raw)
            if not isinstance(message, dict):
                raise ValueError("不是JSON对象")
        except (ValueError, TypeError):
            self._end_connection("服务器返回了无法解析的消息。")
            return
        self._last_received = time.monotonic()
        kind = message.get("type")
        if kind == "welcome":
            if self.is_connected or message.get("protocol_version") != 1:
                self._end_connection("服务器协议版本不兼容。")
                return
            interval, timeout = message.get("heartbeat_interval"), message.get("heartbeat_timeout")
            if not all(
                type(value) in (int, float) and math.isfinite(value) and value > 0
                for value in (interval, timeout)
            ):
                self._end_connection("服务器心跳参数无效。")
                return
            self._heartbeat_interval = min(float(interval), float(timeout) / 3)
            self._heartbeat_timeout = float(timeout)
            self._request_timeout = min(6.0, self._heartbeat_timeout / 3)
            self.is_connected = True
            self.connected.emit()
        elif not self.is_connected:
            self._end_connection("服务器未完成欢迎握手。")
        elif kind == "state":
            self._apply_snapshot(message.get("snapshot"))
        elif kind == "reply":
            self._on_reply(message)
        elif kind != "heartbeat":
            self._end_connection("服务器返回了未知消息类型。")

    def _on_reply(self, reply: dict[str, Any]) -> None:
        pending = self._pending
        if pending is None or reply.get("request_id") != pending.envelope["request_id"]:
            return
        next_seq = reply.get("next_client_seq")
        if type(next_seq) is not int or next_seq < 1 or type(reply.get("accepted")) is not bool:
            self._end_connection("服务器确认序号无效。")
            return
        self._next_seq = max(self._next_seq, next_seq)
        self._pending = None
        snapshot = reply.get("snapshot")
        if isinstance(snapshot, dict):
            self._apply_snapshot(snapshot, drain=False)
        elif reply["accepted"] and pending.action == "leave_room":
            self.snapshot = None
            self._need_sync = False
            self.snapshot_changed.emit({})
        # 心跳null不是离房，不得擦除当前手牌和牌局。
        self.reply_received.emit(copy.deepcopy(reply))
        if not pending.internal:
            self._set_busy(False)
            self.action_finished.emit(pending.action, reply["accepted"], copy.deepcopy(reply))
            if not reply["accepted"]:
                self.error.emit(str(reply.get("message") or "服务器拒绝了该操作。"))
        self._drain()

    def _apply_snapshot(self, snapshot: object, *, drain: bool = True) -> None:
        if not isinstance(snapshot, dict):
            return
        version = snapshot.get("state_version")
        room = snapshot.get("room_id")
        if type(version) is not int or not isinstance(room, str):
            self._end_connection("服务器牌桌状态无效。")
            return
        if self.snapshot is not None and room == self.snapshot.get("room_id"):
            previous = self.snapshot["state_version"]
            if version < previous:
                return
            if version > previous + 1:
                self._need_sync = True
        self.snapshot = copy.deepcopy(snapshot)
        self.snapshot_changed.emit(copy.deepcopy(snapshot))
        if drain and self._pending is None:
            self._drain()

    def _drain(self) -> None:
        if not self.is_connected or self._pending is not None:
            return
        if self._deferred is not None:
            action, payload, room_id = self._deferred
            self._deferred = None
            self._send_now(action, payload, room_id, internal=False)
        elif self._need_sync:
            self._need_sync = False
            self._send_now("sync", {}, None, internal=True)
        elif time.monotonic() - self._last_sent >= self._heartbeat_interval:
            self._send_now("heartbeat", {}, None, internal=True)

    def _tick(self) -> None:
        now = time.monotonic()
        if not self.is_connected:
            if now - self._opened_at > 8:
                self._end_connection("服务器连接或欢迎握手超时。")
            return
        if now - self._last_received >= self._heartbeat_timeout:
            self._end_connection("服务器长时间无响应，连接已中止。")
            return
        pending = self._pending
        if pending is not None and now - pending.sent_at >= self._request_timeout:
            if not pending.retransmitted and self._socket is not None:
                pending.retransmitted = True
                pending.sent_at = now
                self._socket.sendTextMessage(pending.serialized)
            else:
                self._end_connection("操作确认超时，连接已中止；请重新加入大厅。")
            return
        self._drain()
