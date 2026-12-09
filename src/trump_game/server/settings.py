"""服务器启动配置；不向客户端暴露测试牌序或裁判开关。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class ServerSettings:
    host: str = "0.0.0.0"
    port: int = 8765
    database: Path = Path("data/scores.sqlite3")
    log_directory: Path = Path("logs")
    discovery_port: int = 18765
    heartbeat_interval: float = 5.0
    heartbeat_timeout: float = 15.0
    idle_timeout: float = 0.0
    max_message_bytes: int = 16 * 1024
    send_queue_size: int = 128
    replay_cache_size: int = 128
    max_messages_per_second: int = 120

    def __post_init__(self) -> None:
        if (
            not isinstance(self.host, str)
            or not self.host
            or type(self.port) is not int
            or not 1 <= self.port <= 65535
        ):
            raise ValueError("服务器地址或端口无效")
        if type(self.discovery_port) is not int or not 0 <= self.discovery_port <= 65535:
            raise ValueError("发现端口必须是0（禁用）或有效UDP端口")
        if any(
            type(value) not in (int, float) or not math.isfinite(value)
            for value in (self.heartbeat_interval, self.heartbeat_timeout, self.idle_timeout)
        ):
            raise ValueError("心跳和空服时间必须是有限数值")
        if self.heartbeat_interval <= 0 or self.heartbeat_timeout <= 0 or self.idle_timeout < 0:
            raise ValueError("心跳须为正数，空服退出时间不能为负数")
        limits = (
            self.max_message_bytes,
            self.send_queue_size,
            self.replay_cache_size,
            self.max_messages_per_second,
        )
        if any(type(value) is not int or value < 1 for value in limits):
            raise ValueError("消息、队列、缓存及频率上限必须为正数")
