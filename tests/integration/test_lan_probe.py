"""实际CLI服务器与纯标准库只读局域网探测，不创建产品模拟玩家。"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from websockets.sync.client import connect

PROJECT_ROOT = Path(__file__).resolve().parents[2]
PROBE = PROJECT_ROOT / "scripts" / "lan_probe.py"
pytestmark = pytest.mark.integration


def available_port(kind: socket.SocketKind) -> int:
    with socket.socket(socket.AF_INET, kind) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def run_probe(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-S", str(PROBE), *arguments],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=10,
        check=False,
        env={**os.environ, "PYTHONUTF8": "1"},
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def test_probe_help_and_invalid_arguments() -> None:
    help_result = run_probe("--help")
    assert help_result.returncode == 0
    assert "--host" in help_result.stdout and "--room" in help_result.stdout
    for arguments in (
        ("--host", "127.0.0.1", "--room", "123"),
        ("--host", "127.0.0.1", "--port", "0"),
        ("--host", "127.0.0.1", "--timeout", "0"),
    ):
        assert run_probe(*arguments).returncode == 2


def test_probe_unreachable_tcp_http_and_udp_reports_errors(tmp_path: Path) -> None:
    tcp_port, udp_port = available_port(socket.SOCK_STREAM), available_port(socket.SOCK_DGRAM)
    output = tmp_path / "unreachable.json"
    result = run_probe(
        "--host",
        "127.0.0.1",
        "--port",
        str(tcp_port),
        "--room",
        "000000",
        "--discovery-port",
        str(udp_port),
        "--timeout",
        "0.2",
        "--output",
        str(output),
    )
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report == json.loads(output.read_text(encoding="utf-8"))
    assert report["dns"]["ok"]
    assert not report["tcp"]["ok"] and not report["http"]["ok"] and not report["udp"]["ok"]
    assert all(report[check]["error"] for check in ("tcp", "http", "udp"))


def test_probe_real_server_health_existing_missing_room_and_no_player_connection(
    tmp_path: Path,
) -> None:
    tcp_port, udp_port = available_port(socket.SOCK_STREAM), available_port(socket.SOCK_DGRAM)
    server_log = tmp_path / "probe-server.log"
    with server_log.open("wb") as output:
        process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "trump_game.server",
                "--host",
                "127.0.0.1",
                "--port",
                str(tcp_port),
                "--database",
                str(tmp_path / "probe.sqlite3"),
                "--log-directory",
                str(tmp_path / "logs"),
                "--discovery-port",
                str(udp_port),
                "--idle-timeout",
                "0",
            ],
            cwd=PROJECT_ROOT,
            stdout=output,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "PYTHONUTF8": "1"},
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            deadline = time.monotonic() + 15
            with httpx.Client(trust_env=False, timeout=0.3) as client:
                health_url = f"http://127.0.0.1:{tcp_port}/health"
                while True:
                    if process.poll() is not None:
                        pytest.fail(server_log.read_text(encoding="utf-8"))
                    try:
                        if client.get(health_url).status_code == 200:
                            break
                    except httpx.HTTPError:
                        pass
                    if time.monotonic() >= deadline:
                        pytest.fail("探测测试服务启动超时")
                    time.sleep(0.025)
                target = ("--host", "127.0.0.1", "--port", str(tcp_port))
                health_only = run_probe(*target)
                assert health_only.returncode == 0, health_only.stdout
                report = json.loads(health_only.stdout)
                assert report["dns"]["selected_ip"] == "127.0.0.1"
                assert report["tcp"]["ok"] and report["http"]["health"]["protocol_version"] == 1
                assert report["udp"]["skipped"]
                # Probe本身只TCP/HTTP/UDP，没有建立WebSocket或占用玩家座位。
                assert client.get(health_url).json()["connections"] == 0
                with connect(f"ws://127.0.0.1:{tcp_port}/ws", proxy=None) as websocket:
                    welcome = json.loads(websocket.recv())
                    assert welcome["type"] == "welcome"
                    websocket.send(
                        json.dumps(
                            {
                                "protocol_version": 1,
                                "request_id": "probe-room-fixture",
                                "client_seq": 1,
                                "room_id": None,
                                "round_id": None,
                                "expected_state_version": None,
                                "action": "create_room",
                                "payload": {"nickname": "探测验收"},
                            }
                        )
                    )
                    snapshot: dict[str, Any] | None = None
                    while snapshot is None:
                        message = json.loads(websocket.recv())
                        if message.get("type") == "reply":
                            assert message["accepted"], message
                            snapshot = message["snapshot"]
                    room_id = snapshot["room_id"]
                    saved = tmp_path / "existing-room.json"
                    existing = run_probe(
                        *target,
                        "--room",
                        room_id,
                        "--discovery-port",
                        str(udp_port),
                        "--output",
                        str(saved),
                    )
                    assert existing.returncode == 0, existing.stdout
                    report = json.loads(existing.stdout)
                    assert report == json.loads(saved.read_text(encoding="utf-8"))
                    assert report["udp"]["exists"]
                    assert report["udp"]["source_ip"] == "127.0.0.1"
                    assert report["udp"]["source_port"] == udp_port
                    assert report["udp"]["tcp_port"] == tcp_port
                    assert report["udp"]["instance_id"] == report["http"]["health"]["instance_id"]
                    missing_room = "999999" if room_id != "999999" else "000000"
                    missing = run_probe(
                        *target,
                        "--room",
                        missing_room,
                        "--discovery-port",
                        str(udp_port),
                    )
                    assert missing.returncode == 1
                    report = json.loads(missing.stdout)
                    assert report["tcp"]["ok"] and report["http"]["ok"]
                    assert report["udp"]["exists"] is False
                    assert "不存在" in report["udp"]["error"]
                    assert client.get(health_url).json()["connections"] == 1
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
