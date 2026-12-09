"""python -m trump_game.server：Windows局域网服务器入口。"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

import uvicorn

from trump_game import __version__
from trump_game.common.runtime import ensure_standard_streams, user_data_root
from trump_game.server.app import create_app
from trump_game.server.settings import ServerSettings


def main() -> None:
    frozen = bool(getattr(sys, "frozen", False))
    data_directory = user_data_root() / "server" if frozen else Path("data")
    log_directory = data_directory / "logs" if frozen else Path("logs")
    # windowed fallback可能没有stdio；必须先补安全流，再让argparse/uvicorn配置日志。
    ensure_standard_streams(log_directory, "server-console.log")
    parser = argparse.ArgumentParser(description="中国传统三人斗地主局域网服务器")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--database", type=Path, default=data_directory / "scores.sqlite3")
    parser.add_argument("--log-directory", type=Path, default=log_directory)
    parser.add_argument("--discovery-port", type=int, default=18765, help="0禁用UDP发现")
    parser.add_argument("--heartbeat-interval", type=float, default=5)
    parser.add_argument("--heartbeat-timeout", type=float, default=15)
    parser.add_argument("--idle-timeout", type=float, default=0, help="空服退出秒数，0为持续运行")
    args = parser.parse_args()
    settings = ServerSettings(**vars(args))
    application = create_app(settings)
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host=settings.host,
            port=settings.port,
            workers=1,
            ws_max_size=64 * 1024,
            log_level="info",
            access_log=False,
        )
    )

    async def run() -> None:
        async def idle_monitor() -> None:
            last_occupied = time.monotonic()
            while not server.should_exit:
                await asyncio.sleep(0.5)
                if not hasattr(application.state, "rooms") or application.state.rooms.member_count:
                    last_occupied = time.monotonic()
                elif time.monotonic() - last_occupied >= settings.idle_timeout:
                    server.should_exit = True

        idle = asyncio.create_task(idle_monitor()) if settings.idle_timeout else None
        try:
            await server.serve()
        finally:
            if idle is not None:
                idle.cancel()
                await asyncio.gather(idle, return_exceptions=True)

    asyncio.run(run())


if __name__ == "__main__":
    main()
