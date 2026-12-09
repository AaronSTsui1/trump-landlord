"""局域网UDP房间发现，只返回连接所需的公共信息。"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable

DISCOVERY_TAG = "trump-landlord-v1"


class DiscoveryProtocol(asyncio.DatagramProtocol):
    def __init__(self, instance_id: str, tcp_port: int, has_room: Callable[[str], bool]) -> None:
        self.instance_id = instance_id
        self.tcp_port = tcp_port
        self.has_room = has_room
        self.transport: asyncio.DatagramTransport | None = None
        self.recent: dict[str, float] = {}

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) > 512:
            return
        now = time.monotonic()
        if now - self.recent.get(addr[0], 0) < 0.1:
            return
        try:
            request = json.loads(data)
            if not isinstance(request, dict) or set(request) != {"service", "room_id"}:
                return
            room_id = request["room_id"]
            if request["service"] != DISCOVERY_TAG or not isinstance(room_id, str):
                return
            if len(room_id) != 6 or not room_id.isascii() or not room_id.isdecimal():
                return
        except (ValueError, UnicodeError):
            return
        if len(self.recent) > 1024:
            self.recent = {host: seen for host, seen in self.recent.items() if now - seen < 10}
        self.recent[addr[0]] = now
        if self.transport is not None:
            self.transport.sendto(
                json.dumps(
                    {
                        "service": DISCOVERY_TAG,
                        "protocol_version": 1,
                        "instance_id": self.instance_id,
                        "room_id": room_id,
                        "exists": self.has_room(room_id),
                        "port": self.tcp_port,
                    }
                ).encode("utf-8"),
                addr,
            )
