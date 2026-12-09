"""只读检查指定斗地主房主的DNS、TCP、HTTP健康及可选UDP房号。

仅探测用户明确指定的单个地址，不扫描网段、不修改防火墙、不建立玩家会话。
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DISCOVERY_TAG = "trump-landlord-v1"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """只读诊断仍限定指定目标，拒绝跳转到其他主机或路径。"""

    def redirect_request(self, *_: Any, **__: Any) -> None:
        raise ValueError("健康接口不应重定向；仅探测指定房主地址")


def port_number(value: str) -> int:
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("端口必须在1～65535之间")
    return port


def room_number(value: str) -> str:
    if len(value) != 6 or not value.isascii() or not value.isdecimal():
        raise argparse.ArgumentTypeError("房间号必须为6位ASCII数字，保留前导零")
    return value


def timeout_seconds(value: str) -> float:
    seconds = float(value)
    if not 0 < seconds <= 30:
        raise argparse.ArgumentTypeError("超时必须大于0且不超过30秒")
    return seconds


def error_result(exc: Exception) -> dict[str, Any]:
    return {"ok": False, "error_type": type(exc).__name__, "error": str(exc)}


def probe_health(address: str, port: int, timeout: float) -> dict[str, Any]:
    """关闭环境代理，定向读取所选地址的公共健康接口。"""
    url = f"http://{address}:{port}/health"
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(url, timeout=timeout) as response:
            body = response.read(65537)
            if len(body) > 65536:
                raise ValueError("健康接口响应超过64KiB")
            health = json.loads(body)
            if (
                not isinstance(health, dict)
                or health.get("status") != "ok"
                or type(health.get("protocol_version")) is not int
                or health["protocol_version"] != 1
                or not isinstance(health.get("instance_id"), str)
                or not health["instance_id"]
                or health.get("port") != port
            ):
                raise ValueError("健康接口不是兼容的斗地主V1服务器")
            return {"ok": True, "url": url, "http_status": response.status, "health": health}
    except (OSError, ValueError, urllib.error.URLError) as exc:
        return {"url": url, **error_result(exc)}


def probe_room(address: str, discovery_port: int, room_id: str, timeout: float) -> dict[str, Any]:
    """向同一指定房主单播UDP，不广播、不探测其他IP。"""
    request = json.dumps({"service": DISCOVERY_TAG, "room_id": room_id}).encode("utf-8")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as datagram:
            datagram.settimeout(timeout)
            datagram.sendto(request, (address, discovery_port))
            deadline = time.monotonic() + timeout
            while True:
                datagram.settimeout(max(0.001, deadline - time.monotonic()))
                raw, source = datagram.recvfrom(4096)
                if source != (address, discovery_port):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("未收到指定房主UDP回复")
                    continue
                response = json.loads(raw)
                if (
                    not isinstance(response, dict)
                    or response.get("service") != DISCOVERY_TAG
                    or type(response.get("protocol_version")) is not int
                    or response["protocol_version"] != 1
                    or response.get("room_id") != room_id
                    or type(response.get("exists")) is not bool
                    or not isinstance(response.get("instance_id"), str)
                    or not response["instance_id"]
                    or type(response.get("port")) is not int
                    or not 1 <= response["port"] <= 65535
                ):
                    raise ValueError("UDP回复的协议、房号或字段无效")
                return {
                    "ok": response["exists"],
                    "room_id": room_id,
                    "exists": response["exists"],
                    "source_ip": source[0],
                    "source_port": source[1],
                    "instance_id": response["instance_id"],
                    "tcp_port": response["port"],
                    **({} if response["exists"] else {"error": "服务器可达，但该房间号不存在"}),
                }
    except (OSError, ValueError) as exc:
        return {"room_id": room_id, **error_result(exc)}


def probe(host: str, port: int, room_id: str | None, discovery_port: int, timeout: float) -> dict:
    """生成可保存的诊断报告，各检查失败保留原始错误类型与说明。"""
    report: dict[str, Any] = {
        "scope": "read_only_single_host_no_player_session",
        "checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "target": {"host": host, "port": port, "discovery_port": discovery_port},
        "timeout_seconds": timeout,
    }
    try:
        addresses = list(
            dict.fromkeys(
                result[4][0]
                for result in socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
            )
        )
        if not addresses:
            raise OSError("地址未解析出IPv4")
        address = addresses[0]
        report["dns"] = {"ok": True, "ipv4_addresses": addresses, "selected_ip": address}
    except OSError as exc:
        report["dns"] = error_result(exc)
        report["tcp"] = {"ok": False, "skipped": "DNS解析失败"}
        report["http"] = {"ok": False, "skipped": "DNS解析失败"}
        report["udp"] = {"ok": False, "skipped": "DNS解析失败"}
        report["ok"] = False
        return report
    try:
        started = time.monotonic()
        with socket.create_connection((address, port), timeout=timeout):
            report["tcp"] = {
                "ok": True,
                "address": address,
                "port": port,
                "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
            }
    except OSError as exc:
        report["tcp"] = error_result(exc)
    report["http"] = probe_health(address, port, timeout)
    if room_id is None:
        report["udp"] = {"ok": True, "skipped": "未提供--room，仅检查服务器可达性"}
    else:
        report["udp"] = probe_room(address, discovery_port, room_id, timeout)
        if report["udp"].get("ok") and report["http"].get("ok"):
            health = report["http"]["health"]
            if (
                report["udp"]["instance_id"] != health["instance_id"]
                or report["udp"]["tcp_port"] != port
            ):
                report["udp"].update(ok=False, error="UDP发现与HTTP健康接口不是同一服务器实例")
    report["ok"] = all(report[check]["ok"] for check in ("dns", "tcp", "http", "udp"))
    return report


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", required=True, help="指定房主IPv4或可解析的主机名")
    parser.add_argument("--port", type=port_number, default=8765, help="服务器TCP端口（默认8765）")
    parser.add_argument("--room", type=room_number, help="可选6位房间号，启用定向UDP检查")
    parser.add_argument("--discovery-port", type=port_number, default=18765)
    parser.add_argument("--timeout", type=timeout_seconds, default=2.0, help="单项网络超时秒数")
    parser.add_argument("--output", type=Path, help="可选JSON报告保存路径")
    args = parser.parse_args()
    report = probe(args.host, args.port, args.room, args.discovery_port, args.timeout)
    output = json.dumps(report, ensure_ascii=False, indent=2)
    print(output)
    if args.output is not None:
        try:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(output + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"无法保存报告：{exc}", file=sys.stderr)
            return 1
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
