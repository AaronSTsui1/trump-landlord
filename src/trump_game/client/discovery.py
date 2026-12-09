"""Qt异步局域网房号发现；不发送昵称或玩家凭据。"""

from __future__ import annotations

import json

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QHostAddress, QNetworkInterface, QUdpSocket

DISCOVERY_TAG = "trump-landlord-v1"


class Discovery(QObject):
    found = Signal(str, int, str)
    finished = Signal()
    error = Signal(str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._room_id: str | None = None
        self._seen: set[tuple[str, int, str]] = set()
        self._socket: QUdpSocket | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._finish)

    def search(self, room_id: str) -> None:
        if (
            not isinstance(room_id, str)
            or len(room_id) != 6
            or not room_id.isascii()
            or not room_id.isdecimal()
        ):
            self.error.emit("房间号必须为6位数字。")
            self.finished.emit()
            return
        self._timer.stop()
        if self._socket is not None:
            self._socket.close()
            self._socket.deleteLater()
        socket = QUdpSocket(self)
        self._socket = socket
        if not socket.bind(QHostAddress.SpecialAddress.AnyIPv4, 0):
            self.error.emit("无法启动局域网发现，请手填房主IP和端口。")
            self._finish()
            return
        self._room_id, self._seen = room_id, set()
        socket.readyRead.connect(lambda: self._receive(socket))
        request = json.dumps({"service": DISCOVERY_TAG, "room_id": room_id}).encode("utf-8")
        targets = {"255.255.255.255", "127.0.0.1"}
        for interface in QNetworkInterface.allInterfaces():
            for entry in interface.addressEntries():
                if not entry.broadcast().isNull():
                    targets.add(entry.broadcast().toString())
        for target in targets:
            socket.writeDatagram(request, QHostAddress(target), 18765)
        self._timer.start()

    def _receive(self, socket: QUdpSocket) -> None:
        if socket is not self._socket:
            return
        while socket.hasPendingDatagrams():
            datagram = socket.receiveDatagram()
            if len(datagram.data()) > 1024:
                continue
            try:
                response = json.loads(bytes(datagram.data()))
                valid = (
                    isinstance(response, dict)
                    and response.get("service") == DISCOVERY_TAG
                    and type(response.get("protocol_version")) is int
                    and response["protocol_version"] == 1
                    and response.get("room_id") == self._room_id
                    and response.get("exists") is True
                    and type(response.get("port")) is int
                    and 1 <= response["port"] <= 65535
                    and isinstance(response.get("instance_id"), str)
                    and 1 <= len(response["instance_id"]) <= 64
                )
            except (ValueError, TypeError):
                continue
            if not valid:
                continue
            address = datagram.senderAddress().toString()
            result = (address, response["port"], response["instance_id"])
            if result not in self._seen:
                self._seen.add(result)
                self.found.emit(*result)

    def _finish(self) -> None:
        self._timer.stop()
        if self._socket is not None:
            self._socket.close()
            self._socket.deleteLater()
            self._socket = None
        self.finished.emit()
