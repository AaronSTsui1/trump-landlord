"""直接验证Windows打包EXE的真实服务、探测、随机牌局与SQLite。

独立运行，不依赖pytest，不修改产品，也不向产品增加自动玩家。
三条WebSocket仅是本机验收夹具，不能代表三机真人或无Python干净机器验证。
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import ctypes
import hashlib
import importlib.metadata
import json
import os
import platform
import socket
import sqlite3
import struct
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator, Callable
from uuid import uuid4

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed


def require(condition: object, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def checked_at() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def clean_environment() -> dict[str, str]:
    """只清理子进程字典，不改调用者或系统环境。"""
    removed = {"PYTHONPATH", "PYTHONHOME", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH"}
    return {key: value for key, value in os.environ.items() if key.upper() not in removed}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def windows_file_version(path: Path) -> str | None:
    """直接读取EXE版本资源，不以源码版本或目录名冒充文件实际版本。"""
    if os.name != "nt":
        return None
    version = ctypes.WinDLL("version", use_last_error=True)
    version.GetFileVersionInfoSizeW.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32)]
    version.GetFileVersionInfoSizeW.restype = ctypes.c_uint32
    version.GetFileVersionInfoW.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_void_p,
    ]
    version.GetFileVersionInfoW.restype = ctypes.c_int
    version.VerQueryValueW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_uint32),
    ]
    version.VerQueryValueW.restype = ctypes.c_int
    unused = ctypes.c_uint32()
    size = version.GetFileVersionInfoSizeW(str(path), ctypes.byref(unused))
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    require(version.GetFileVersionInfoW(str(path), 0, size, data), "无法读取EXE版本资源")
    pointer, length = ctypes.c_void_p(), ctypes.c_uint32()
    require(
        version.VerQueryValueW(data, "\\", ctypes.byref(pointer), ctypes.byref(length)),
        "EXE缺少固定版本资源",
    )
    require(length.value >= 52, "EXE版本资源不完整")
    fields = struct.unpack("<13I", ctypes.string_at(pointer, 52))
    require(fields[0] == 0xFEEF04BD, "EXE版本签名无效")
    return ".".join(
        str(value)
        for value in (fields[2] >> 16, fields[2] & 65535, fields[3] >> 16, fields[3] & 65535)
    )


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def fetch_health(port: int) -> dict[str, Any]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/health", timeout=0.5) as response:
        return json.loads(response.read(65536))


class Evidence:
    def __init__(self, release: Path, output: Path) -> None:
        self.path = output / "release-verification.json"
        self.report: dict[str, Any] = {
            "started_at": checked_at(),
            "scope": "single_development_machine_frozen_server_probe_three_real_websockets",
            "three_pc_human_test": "not_executed",
            "clean_machine_without_python_test": "not_executed",
            "frozen_client_visual_test": "not_executed_by_this_script",
            "release_directory": str(release),
            "output_directory": str(output),
            "release_version_from_directory": release.name,
            "host": {"platform": platform.platform(), "python": sys.version},
            "harness_websockets_version": importlib.metadata.version("websockets"),
            "child_environment_removed": [
                "PYTHONPATH",
                "PYTHONHOME",
                "QT_PLUGIN_PATH",
                "QT_QPA_PLATFORM_PLUGIN_PATH",
            ],
            "steps": [],
            "passed": False,
        }

    def write(self) -> None:
        self.path.write_text(
            json.dumps(self.report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    @asynccontextmanager
    async def step(self, name: str) -> AsyncIterator[dict[str, Any]]:
        entry: dict[str, Any] = {"name": name, "started_at": checked_at(), "status": "running"}
        self.report["steps"].append(entry)
        self.write()
        started = time.monotonic()
        try:
            yield entry
        except BaseException as exc:
            entry.update(status="failed", error_type=type(exc).__name__, error=str(exc))
            raise
        else:
            entry["status"] = "passed"
        finally:
            entry["elapsed_seconds"] = round(time.monotonic() - started, 3)
            self.write()


class FrozenServer:
    def __init__(self, release: Path, working: Path) -> None:
        self.executable = release / "TrumpServer.exe"
        self.working = working
        self.database = working / "验收 积分.sqlite3"
        self.port = free_port()
        self.process: subprocess.Popen[bytes] | None = None
        self.log: Any = None
        self.health: dict[str, Any] = {}

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/ws"

    async def __aenter__(self) -> FrozenServer:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop()

    async def start(self) -> None:
        self.log = (self.working / "frozen-server.log").open("ab")
        self.process = subprocess.Popen(
            [
                str(self.executable),
                "--host",
                "127.0.0.1",
                "--port",
                str(self.port),
                "--database",
                str(self.database),
                "--log-directory",
                str(self.working / "日志 logs"),
                "--discovery-port",
                "0",
                "--idle-timeout",
                "0",
            ],
            cwd=self.working,
            env=clean_environment(),
            stdin=subprocess.DEVNULL,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        try:
            async with asyncio.timeout(30):
                while True:
                    if self.process.poll() is not None:
                        raise RuntimeError(
                            f"打包服务器启动失败，见{self.working / 'frozen-server.log'}"
                        )
                    try:
                        health = await asyncio.to_thread(fetch_health, self.port)
                        require(
                            health["status"] == "ok" and health["protocol_version"] == 1,
                            "健康接口无效",
                        )
                        require(health["pid"] == self.process.pid, "健康PID与本次启动进程不符")
                        self.health = health
                        break
                    except (OSError, ValueError, urllib.error.URLError):
                        await asyncio.sleep(0.05)
        except BaseException:
            await self.stop()
            raise

    async def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                await asyncio.to_thread(self.process.wait, 5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                await asyncio.to_thread(self.process.wait, 5)
        if self.log is not None:
            self.log.close()
            self.log = None


class Peer:
    """直接使用公开JSON协议，不导入产品规则或pytest夹具。"""

    def __init__(self, socket_: ClientConnection, welcome: dict[str, Any]) -> None:
        self.socket = socket_
        self.welcome = welcome
        self.snapshot: dict[str, Any] | None = None
        self.next_seq = 1
        self.pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.lock = asyncio.Lock()
        self.changed = asyncio.Condition()
        self.closed = asyncio.Event()
        self.reader = asyncio.create_task(self._read())

    @classmethod
    async def open(cls, url: str) -> Peer:
        socket_ = await connect(url, proxy=None, open_timeout=10, close_timeout=1)
        welcome = json.loads(await asyncio.wait_for(socket_.recv(), 10))
        require(
            welcome.get("type") == "welcome" and welcome.get("protocol_version") == 1,
            "欢迎协议错误",
        )
        return cls(socket_, welcome)

    async def __aenter__(self) -> Peer:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _read(self) -> None:
        try:
            async for raw in self.socket:
                message = json.loads(raw)
                snapshot = message.get("snapshot")
                if isinstance(snapshot, dict):
                    if (
                        self.snapshot is None
                        or snapshot["state_version"] >= self.snapshot["state_version"]
                    ):
                        self.snapshot = snapshot
                    async with self.changed:
                        self.changed.notify_all()
                if message.get("type") == "reply":
                    future = self.pending.get(message.get("request_id"))
                    if future is not None and not future.done():
                        future.set_result(message)
        except ConnectionClosed:
            pass
        finally:
            self.closed.set()
            for future in self.pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("服务器连接已断开"))
            async with self.changed:
                self.changed.notify_all()

    def request(self, action: str, payload: dict[str, Any] | None = None, **context: Any) -> dict:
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
            **context,
        }

    async def send(self, request: dict[str, Any]) -> dict[str, Any]:
        async with self.lock:
            future = asyncio.get_running_loop().create_future()
            request_id = request["request_id"]
            self.pending[request_id] = future
            try:
                await self.socket.send(json.dumps(request, ensure_ascii=False))
                reply = await asyncio.wait_for(future, 10)
                self.next_seq = max(self.next_seq, reply["next_client_seq"])
                require(
                    reply["accepted"], f"操作被拒绝: {request['action']}/{reply.get('error_code')}"
                )
                return reply
            finally:
                self.pending.pop(request_id, None)
                if future.done() and not future.cancelled():
                    future.exception()
                elif not future.done():
                    future.cancel()

    async def action(
        self, action: str, payload: dict[str, Any] | None = None, **context: Any
    ) -> dict:
        return await self.send(self.request(action, payload, **context))

    async def sync(self) -> dict[str, Any]:
        await self.action("sync")
        require(self.snapshot is not None, "同步未返回房间快照")
        return self.snapshot  # type: ignore[return-value]

    async def wait_for(self, predicate: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        async with asyncio.timeout(10):
            async with self.changed:
                while self.snapshot is None or not predicate(self.snapshot):
                    if self.closed.is_set():
                        raise ConnectionError("等待状态时连接关闭")
                    await self.changed.wait()
                return self.snapshot

    async def close(self) -> None:
        await self.socket.close()
        await asyncio.gather(self.reader, return_exceptions=True)


def public(snapshot: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(snapshot)
    result.pop("you_seat")
    if result["game"] is not None:
        result["game"].pop("seat")
        result["game"].pop("hand")
    return result


async def sync_three(peers: list[Peer]) -> list[dict[str, Any]]:
    snapshots = list(await asyncio.gather(*(peer.sync() for peer in peers)))
    require(
        all(public(snapshot) == public(snapshots[0]) for snapshot in snapshots), "三端公共状态不同"
    )
    return snapshots


async def make_room(stack: AsyncExitStack, url: str) -> list[Peer]:
    peers = [await stack.enter_async_context(await Peer.open(url)) for _ in range(3)]
    require(len({peer.welcome["session_id"] for peer in peers}) == 3, "临时连接身份重复")
    await peers[0].action("create_room", {"nickname": "打包房主"})
    require(peers[0].snapshot is not None, "创建后缺少快照")
    room_id = peers[0].snapshot["room_id"]
    for peer, nickname in zip(peers[1:], ("打包玩家乙", "打包玩家丙"), strict=True):
        await peer.action("join_room", {"nickname": nickname}, room_id=room_id)
    snapshots = await sync_three(peers)
    require([snapshot["you_seat"] for snapshot in snapshots] == [0, 1, 2], "座位分配错误")
    return peers


async def start_and_bid(peers: list[Peer]) -> tuple[int, list[dict[str, Any]]]:
    for peer in peers:
        await peer.sync()
        await peer.action("ready", {"ready": True})
    await peers[0].sync()
    await peers[0].action("start_round")
    snapshots = await sync_three(peers)
    require(all(snapshot["phase"] == "bidding" for snapshot in snapshots), "没有进入叫分")
    hands = [{card["card_id"] for card in snapshot["game"]["hand"]} for snapshot in snapshots]
    require(all(len(hand) == 17 for hand in hands), "发牌不是17张")
    require(
        not hands[0] & hands[1] and not hands[1] & hands[2] and not hands[0] & hands[2], "手牌重复"
    )
    require(all(snapshot["game"]["bottom"] == [] for snapshot in snapshots), "叫分前底牌泄漏")
    require(all("hands" not in snapshot["game"] for snapshot in snapshots), "快照泄漏对手手牌")
    landlord = snapshots[0]["game"]["current_seat"]
    await peers[landlord].action("bid", {"score": 3})
    snapshots = await sync_three(peers)
    bottom = snapshots[0]["game"]["bottom"]
    require(len(bottom) == 3, "公开底牌不是3张")
    require(all(snapshot["game"]["bottom"] == bottom for snapshot in snapshots), "公开底牌不同步")
    require(snapshots[0]["game"]["hand_counts"][landlord] == 20, "地主不是20张")
    require(
        {card["card_id"] for card in bottom}.issubset(
            card["card_id"] for card in snapshots[landlord]["game"]["hand"]
        ),
        "底牌没有加入地主手牌",
    )
    return landlord, snapshots


async def run_probe(release: Path, server: FrozenServer, output: Path) -> dict[str, Any]:
    saved = output / "frozen-probe.json"
    result = await asyncio.to_thread(
        subprocess.run,
        [
            str(release / "TrumpProbe.exe"),
            "--host",
            "127.0.0.1",
            "--port",
            str(server.port),
            "--output",
            str(saved),
        ],
        cwd=server.working,
        env=clean_environment(),
        capture_output=True,
        timeout=20,
        check=False,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    require(
        result.returncode == 0,
        f"TrumpProbe.exe退出码{result.returncode}: {result.stderr.decode(errors='replace')}",
    )
    report = json.loads(saved.read_text(encoding="utf-8"))
    require(report["ok"], "Probe报告失败")
    require(
        report["http"]["health"]["instance_id"] == server.health["instance_id"], "Probe探测实例错误"
    )
    health = await asyncio.to_thread(fetch_health, server.port)
    require(health["connections"] == 0, "Probe占用了玩家连接")
    return report


@asynccontextmanager
async def running_server(
    server: FrozenServer, evidence: Evidence, step_name: str
) -> AsyncIterator[FrozenServer]:
    """启动失败也写入对应步骤；任何失败都在finally清理本次进程。"""
    try:
        async with evidence.step(step_name) as step:
            await server.start()
            step["health"] = server.health
        yield server
    finally:
        await server.stop()


async def verify(release: Path, output: Path, evidence: Evidence) -> None:
    async with evidence.step("release_files_and_hashes") as step:
        files = {}
        for name in ("TrumpClient.exe", "TrumpServer.exe", "TrumpProbe.exe"):
            path = release / name
            require(path.is_file(), f"缺少{name}")
            files[name] = {
                "sha256": sha256(path),
                "size_bytes": path.stat().st_size,
                "windows_file_version": windows_file_version(path),
            }
        require((release / "_internal").is_dir(), "缺少共享_internal目录")
        step["files"] = files
        manifests = {}
        for path in release.glob("*.json"):
            if path.stat().st_size <= 1024 * 1024:
                try:
                    manifests[path.name] = json.loads(path.read_text(encoding="utf-8-sig"))
                except (ValueError, UnicodeError):
                    pass
        build_info = release.parent / "build-info.json"
        if build_info.is_file() and build_info.stat().st_size <= 1024 * 1024:
            manifests["../build-info.json"] = json.loads(build_info.read_text(encoding="utf-8"))
        evidence.report["release_manifests"] = manifests
    working = output / "中文 空格运行目录" / f"run-{uuid4().hex[:12]}"
    working.mkdir(parents=True, exist_ok=True)
    evidence.report["executable_working_directory"] = str(working)
    server = FrozenServer(release, working)
    totals: dict[str, int] = {}
    async with running_server(server, evidence, "launch_frozen_server"):
        async with evidence.step("frozen_server_start_health_clean_environment") as step:
            step["health"] = server.health
            step["database"] = str(server.database)
        async with evidence.step("frozen_probe_exe_no_player_session") as step:
            step["probe"] = await run_probe(release, server, output)
        async with AsyncExitStack() as stack:
            async with evidence.step("three_real_websocket_room_and_private_deal") as step:
                peers = await make_room(stack, server.url)
                landlord, snapshots = await start_and_bid(peers)
                step.update(
                    room_id=snapshots[0]["room_id"],
                    round_id=snapshots[0]["round_id"],
                    landlord_seat=landlord,
                )
            async with evidence.step(
                "random_deal_full_spring_settlement_and_winning_request_replay"
            ) as step:
                leader = peers[landlord]
                for remaining in range(20, 0, -1):
                    snapshot = await leader.sync()
                    card_id = snapshot["game"]["hand"][0]["card_id"]
                    request = leader.request("play", {"card_ids": [card_id]})
                    reply = await leader.send(request)
                    if remaining > 1:
                        for offset in (1, 2):
                            follower = peers[(landlord + offset) % 3]
                            await follower.sync()
                            await follower.action("pass")
                        snapshot = await leader.sync()
                        require(snapshot["game"]["current_seat"] == landlord, "两次不要没有还权")
                        require(snapshot["game"]["table_pattern"] is None, "两次不要未清空跟牌目标")
                    else:
                        require(await leader.send(request) == reply, "致胜重放没有返回原回复")
                        require(await leader.send(request) == reply, "第二次致胜重放没有返回原回复")
                snapshots = await sync_three(peers)
                snapshot = snapshots[0]
                result = snapshot["last_result"]
                require(
                    snapshot["phase"] == "lobby" and result["status"] == "finished",
                    "终局没有回大厅",
                )
                require(
                    result["spring"] and not result["anti_spring"] and result["multiplier"] == 2,
                    "春天倍数错误",
                )
                require(
                    result["base_score"] == 3 and sorted(result["deltas"]) == [-6, -6, 12],
                    "结算分差错误",
                )
                require(sum(result["deltas"]) == 0, "积分不是零和")
                require(
                    all(not player["ready"] for player in snapshot["players"]), "结算后准备没有清零"
                )
                totals = {
                    player["nickname"]: player["total_score"] for player in snapshot["players"]
                }
                with sqlite3.connect(server.database) as database:
                    require(
                        dict(database.execute("SELECT display_nickname,total_score FROM scores"))
                        == totals,
                        "数据库积分不同步",
                    )
                    require(
                        database.execute("SELECT count(*) FROM applied_rounds").fetchone() == (1,),
                        "单局重复记分",
                    )
                step["result"] = result
                step["total_scores_by_nickname"] = totals
    server.port = free_port()
    async with (
        running_server(server, evidence, "restart_frozen_server"),
        AsyncExitStack() as stack,
    ):
        async with evidence.step("restart_same_sqlite_retains_scores") as step:
            peers = await make_room(stack, server.url)
            snapshots = await sync_three(peers)
            actual = {
                player["nickname"]: player["total_score"] for player in snapshots[0]["players"]
            }
            require(actual == totals, "服务器重启后累计分丢失")
            require(
                snapshots[0]["round_id"] is None and snapshots[0]["last_result"] is None,
                "重启恢复了旧牌局",
            )
            step["health"] = server.health
            step["total_scores_by_nickname"] = actual
        async with evidence.step("disconnect_aborts_unfinished_round_without_new_score") as step:
            await start_and_bid(peers)
            interrupted_id = peers[0].snapshot["round_id"]
            await peers[2].close()
            for peer in peers[:2]:
                snapshot = await peer.wait_for(lambda state: state["phase"] == "lobby")
                require(snapshot["last_result"]["status"] == "aborted", "断线未中止")
                require(snapshot["players"][2] is None, "断线成员未移除")
                require(
                    all(
                        player["total_score"] == totals[player["nickname"]]
                        for player in snapshot["players"]
                        if player
                    ),
                    "断线改变积分",
                )
            with sqlite3.connect(server.database) as database:
                require(
                    dict(database.execute("SELECT display_nickname,total_score FROM scores"))
                    == totals,
                    "断线局改变数据库积分",
                )
                require(
                    database.execute("SELECT count(*) FROM applied_rounds").fetchone() == (1,),
                    "断线局落盘结算",
                )
            step["interrupted_round_id"] = interrupted_id
            step["status"] = "passed"
    async with evidence.step("owned_server_processes_cleanup") as step:
        require(
            server.process is not None and server.process.poll() is not None, "验收子进程未清理"
        )
        step["last_pid"] = server.process.pid
        step["terminated"] = True


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--release", type=Path, required=True, help="含三个EXE和_internal的发行目录"
    )
    parser.add_argument("--output", type=Path, required=True, help="证据与临时验收数据库保存目录")
    args = parser.parse_args()
    release, output = args.release.resolve(), args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    evidence = Evidence(release, output)
    try:
        asyncio.run(verify(release, output, evidence))
    except BaseException as exc:
        evidence.report.update(
            error_type=type(exc).__name__, error=str(exc), traceback=traceback.format_exc()
        )
        evidence.report["finished_at"] = checked_at()
        evidence.write()
        print(f"打包验证失败：{exc}；证据：{evidence.path}", file=sys.stderr)
        return 1
    evidence.report.update(passed=True, finished_at=checked_at())
    evidence.write()
    print(f"打包服务器/Probe验证通过，{len(evidence.report['steps'])}步；证据：{evidence.path}")
    print("本机开发环境自动化，不代表三机真人、无Python干净机器或EXE客户端视觉验收。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
