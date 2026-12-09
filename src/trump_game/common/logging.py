"""服务端统一日志，不记录原始消息、手牌或临时会话凭据。"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path


def configure_server_logging(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("trump_game")
    logger.setLevel(logging.INFO)
    target = str((directory / "server.log").resolve())
    if not any(getattr(handler, "baseFilename", None) == target for handler in logger.handlers):
        handler = RotatingFileHandler(target, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger.addHandler(handler)
