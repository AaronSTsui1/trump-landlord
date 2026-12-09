"""房主独立服务器启动；不阻塞Qt事件循环，也不终止仍有成员的服务。"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, QProcess, QTimer, QUrl, Signal
from PySide6.QtNetwork import (
    QAbstractSocket,
    QNetworkAccessManager,
    QNetworkInterface,
    QNetworkProxy,
    QNetworkReply,
    QNetworkRequest,
)

from trump_game.common.runtime import executable_directory, user_data_root


class LocalServer(QObject):
    """只接受本次新启动进程的健康回复，端口已占用时不连接未知服务。"""

    ready = Signal(str, int)
    error = Signal(str)
    starting_changed = Signal(bool)

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        data_directory: str | Path | None = None,
        idle_timeout: float = 60,
    ) -> None:
        super().__init__(parent)
        self.data_directory = (
            Path(data_directory) if data_directory is not None else user_data_root() / "server"
        )
        self.idle_timeout = idle_timeout
        self.is_starting = False
        self.lan_addresses = self._lan_addresses()
        self.pid: int | None = None
        self.instance_id: str | None = None
        self.port: int | None = None
        self._generation = 0
        self._deadline = 0.0
        self._network = QNetworkAccessManager(self)
        self._network.setProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
        self._reply: QNetworkReply | None = None
        self._launch_file: Path | None = None
        self._launch_token: str | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._poll_health)

    @staticmethod
    def _lan_addresses() -> list[str]:
        addresses = {
            entry.toString()
            for entry in QNetworkInterface.allAddresses()
            if entry.protocol() == QAbstractSocket.NetworkLayerProtocol.IPv4Protocol
            and not entry.isLoopback()
        }
        return sorted(addresses) or ["127.0.0.1"]

    def _set_starting(self, value: bool) -> None:
        if self.is_starting != value:
            self.is_starting = value
            self.starting_changed.emit(value)

    def start(self, port: int = 8765) -> None:
        """启动窗口外独立服务，父QObject销毁后进程仍按空服策略自行退出。"""
        if self.is_starting:
            self.error.emit("服务器正在启动，请稍候。")
            return
        if type(port) is not int or not 1 <= port <= 65535:
            self.error.emit("服务器端口必须为1～65535。")
            return
        # Windows的Qt默认地址复用可能让listen探测误通过；独占绑定仅做即时本地端口检查。
        availability = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if os.name == "nt":
                availability.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            availability.bind(("0.0.0.0", port))
        except OSError:
            self.error.emit("服务器端口已占用，请更换端口；不会连接未知的已有服务。")
            return
        finally:
            availability.close()
        try:
            self.data_directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.error.emit(f"无法创建服务器数据目录：{exc}")
            return
        self._generation += 1
        self.port, self.pid, self.instance_id = port, None, None
        server_arguments = []
        server_arguments.extend(
            [
                "--host",
                "0.0.0.0",
                "--port",
                str(port),
                "--database",
                str(self.data_directory / "scores.sqlite3"),
                "--log-directory",
                str(self.data_directory / "logs"),
                "--idle-timeout",
                str(self.idle_timeout),
            ]
        )
        executable = sys.executable
        # Windows使用pythonw作为解释器可避免创建控制台；冻结GUI入口自身即无控制台。
        pythonw = Path(executable).with_name("pythonw.exe")
        if os.name == "nt" and not getattr(sys, "frozen", False) and pythonw.exists():
            executable = str(pythonw)
        frozen = bool(getattr(sys, "frozen", False))
        if frozen:
            sibling = executable_directory() / "TrumpServer.exe"
            if sibling.is_file():
                executable, arguments = str(sibling), server_arguments
            else:
                arguments = ["--server", *server_arguments]
            self._launch_file = self._launch_token = None
        else:
            # Windows venv redirector的启动PID与实际Python进程不同；随机凭证文件绑定本次启动。
            self._launch_token = uuid4().hex
            self._launch_file = self.data_directory / f".launch-{self._launch_token}.json"
            code = (
                "import json,os,pathlib,runpy,sys;"
                f"sys.stdout=open({str(self.data_directory / 'server-console.log')!r},'a',encoding='utf-8');"
                "sys.stderr=sys.stdout;"
                f"pathlib.Path({str(self._launch_file)!r}).write_text("
                f"json.dumps({{'token':{self._launch_token!r},'pid':os.getpid()}}),encoding='utf-8');"
                "sys.argv=['trump_game.server',*sys.argv[1:]];"
                "runpy.run_module('trump_game.server',run_name='__main__')"
            )
            arguments = ["-c", code, *server_arguments]
        self._set_starting(True)
        if frozen:
            # console服务器从GUI启动时也必须隐藏窗口；Popen不会随父QObject销毁而终止子进程。
            try:
                with (self.data_directory / "server-console.log").open("ab") as output:
                    process = subprocess.Popen(
                        [executable, *arguments],
                        cwd=executable_directory(),
                        stdin=subprocess.DEVNULL,
                        stdout=output,
                        stderr=subprocess.STDOUT,
                        creationflags=(
                            subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
                            if os.name == "nt"
                            else 0
                        ),
                    )
                success, pid = True, process.pid
            except OSError:
                success, pid = False, 0
        else:
            # 当前PySide6实例重载仅返回bool，静态重载才返回可核验的PID。
            success, pid = QProcess.startDetached(
                executable, arguments, str(executable_directory())
            )
        if not success:
            self._set_starting(False)
            self.error.emit("服务器进程启动失败，请检查数据目录中的日志。")
            return
        self.pid = int(pid)
        self._deadline = time.monotonic() + 12
        self._timer.start()
        self._poll_health()

    def _poll_health(self) -> None:
        if not self.is_starting or self.port is None:
            return
        if time.monotonic() >= self._deadline:
            self._fail("服务器启动超时，请检查数据目录中的server-console.log。")
            return
        if self._reply is not None:
            return
        if self._launch_file is not None:
            try:
                record = json.loads(self._launch_file.read_text(encoding="utf-8"))
                if record.get("token") != self._launch_token or type(record.get("pid")) is not int:
                    return
                self.pid = record["pid"]
            except (OSError, ValueError, AttributeError):
                return
        generation = self._generation
        request = QNetworkRequest(QUrl(f"http://127.0.0.1:{self.port}/health"))
        request.setTransferTimeout(700)
        reply = self._network.get(request)
        self._reply = reply
        reply.finished.connect(lambda: self._health_finished(generation, reply))

    def _health_finished(self, generation: int, reply: QNetworkReply) -> None:
        if reply is self._reply:
            self._reply = None
        data = bytes(reply.readAll())
        successful = reply.error() == QNetworkReply.NetworkError.NoError
        reply.deleteLater()
        if generation != self._generation or not self.is_starting or not successful:
            return
        try:
            result = json.loads(data)
            valid = (
                isinstance(result, dict)
                and result.get("status") == "ok"
                and type(result.get("protocol_version")) is int
                and result["protocol_version"] == 1
                and result.get("pid") == self.pid
                and result.get("port") == self.port
                and isinstance(result.get("instance_id"), str)
                and bool(result["instance_id"])
            )
        except (ValueError, TypeError):
            valid = False
        if not valid:
            self._fail("端口响应不是本次启动的游戏服务器，已停止连接。")
            return
        self.instance_id = result["instance_id"]
        self._clear_launch_record()
        self._timer.stop()
        self._set_starting(False)
        self.ready.emit("127.0.0.1", self.port)

    def _fail(self, message: str) -> None:
        self._timer.stop()
        self._set_starting(False)
        self._clear_launch_record()
        self.error.emit(message)

    def _clear_launch_record(self) -> None:
        if self._launch_file is not None:
            try:
                self._launch_file.unlink(missing_ok=True)
            except OSError:
                pass
            self._launch_file = None
            self._launch_token = None
