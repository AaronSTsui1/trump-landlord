"""源码与Windows冻结程序的路径、日志及无控制台启动适配。"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import TracebackType


def user_data_root() -> Path:
    """每位Windows用户的可写目录；不在安装目录或PyInstaller资源目录写数据。"""
    local = os.environ.get("LOCALAPPDATA")
    base = Path(local) if local else Path.home() / "AppData" / "Local"
    return base / "TrumpLandlord"


def executable_directory() -> Path:
    """冻结程序返回EXE所在目录，源码返回项目根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def resource_path(relative: str | Path) -> Path:
    """只读资源从打包资源根目录读取，与用户可写数据路径分离。"""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[3])).resolve()
    candidate = (base / relative).resolve()
    if not candidate.is_relative_to(base):
        raise ValueError("资源路径不能离开程序资源目录。")
    return candidate


def ensure_standard_streams(directory: str | Path, filename: str = "console.log") -> Path:
    """windowed启动时sys.stdout/stderr可能为None，为uvicorn和异常输出提供安全流。"""
    target = Path(directory)
    target.mkdir(parents=True, exist_ok=True)
    output = target / filename
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None or getattr(stream, "closed", False):
            setattr(
                sys,
                name,
                output.open("a", encoding="utf-8", errors="backslashreplace", buffering=1),
            )
    return output


def _install_file_logging(directory: Path, filename: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    target = (directory / filename).resolve()
    logger = logging.getLogger("trump_game")
    logger.setLevel(logging.INFO)
    if not any(
        getattr(handler, "baseFilename", None) == str(target) for handler in logger.handlers
    ):
        handler = RotatingFileHandler(target, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logger.addHandler(handler)
    return target


def configure_gui_logging(directory: str | Path | None = None) -> Path:
    """统一桌面启动日志；只记录错误位置，不记录完整消息、手牌或临时会话。"""
    target = Path(directory) if directory is not None else user_data_root() / "client" / "logs"
    ensure_standard_streams(target, "client-console.log")
    logfile = _install_file_logging(target, "client.log")

    def handle_uncaught(
        exception_type: type[BaseException],
        exception: BaseException,
        traceback: TracebackType | None,
    ) -> None:
        logging.getLogger("trump_game.client").error(
            "桌面程序发生未处理异常", exc_info=(exception_type, exception, traceback)
        )

    sys.excepthook = handle_uncaught
    return logfile


def report_startup_failure(component: str) -> None:
    """仅启动失败时显示中文说明；详细堆栈留本地日志，不弹出技术内容。"""
    location: Path | None = None
    try:
        location = configure_gui_logging()
        logging.getLogger("trump_game.startup").exception("%s启动失败", component)
    except Exception:
        pass
    message = f"{component}启动失败。请检查程序文件和数据目录权限。"
    if location is not None:
        message += f"\n诊断日志：{location}"
    if os.name == "nt":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "三人斗地主 · 启动失败", 0x10)
    elif sys.stderr is not None:
        print(message, file=sys.stderr)
