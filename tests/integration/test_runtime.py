"""源码/冻结入口的真实路径与无控制台运行回归，不改变任何游戏规则。"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from trump_game.common.runtime import (
    configure_gui_logging,
    ensure_standard_streams,
    executable_directory,
    resource_path,
    user_data_root,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.integration


def test_user_data_and_resources_are_separate_in_frozen_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    local = tmp_path / "用户 配置"
    executable = tmp_path / "只读 安装目录" / "TrumpClient.exe"
    bundled = executable.parent / "_internal"
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundled), raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    assert user_data_root() == local / "TrumpLandlord"
    assert executable_directory() == executable.parent
    assert resource_path("assets/cards") == bundled / "assets" / "cards"
    assert not user_data_root().is_relative_to(executable.parent)
    with pytest.raises(ValueError):
        resource_path("../outside")


def test_source_paths_and_missing_localappdata_have_predictable_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert executable_directory() == PROJECT_ROOT
    assert resource_path("assets") == PROJECT_ROOT / "assets"
    assert user_data_root() == Path.home() / "AppData" / "Local" / "TrumpLandlord"


def test_missing_standard_streams_are_real_utf8_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with monkeypatch.context() as environment:
        environment.setattr(sys, "stdout", None)
        environment.setattr(sys, "stderr", None)
        target = ensure_standard_streams(tmp_path / "中文 日志", "runtime.log")
        stdout, stderr = sys.stdout, sys.stderr
        try:
            assert stdout is not None and stderr is not None
            assert not stdout.isatty() and not stderr.isatty()
            print("中文正常输出", file=stdout, flush=True)
            print("stderr仍可用", file=stderr, flush=True)
            ensure_standard_streams(tmp_path / "中文 日志", "runtime.log")
            assert sys.stdout is stdout and sys.stderr is stderr
        finally:
            stdout.close()
            stderr.close()
    contents = target.read_text(encoding="utf-8")
    assert "中文正常输出" in contents and "stderr仍可用" in contents


def test_gui_logging_is_idempotent_and_keeps_console_streams(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import logging

    before = sys.stdout, sys.stderr
    previous_hook = sys.excepthook
    try:
        first = configure_gui_logging(tmp_path)
        assert configure_gui_logging(tmp_path) == first
        handlers = [
            handler
            for handler in logging.getLogger("trump_game").handlers
            if getattr(handler, "baseFilename", None) == str(first)
        ]
        assert len(handlers) == 1
        assert (sys.stdout, sys.stderr) == before
        logging.getLogger("trump_game.client").info("runtime startup test")
        handlers[0].flush()
        assert "runtime startup test" in first.read_text(encoding="utf-8")
    finally:
        sys.excepthook = previous_hook
        for handler in list(logging.getLogger("trump_game").handlers):
            if getattr(handler, "baseFilename", None) == str(tmp_path / "client.log"):
                logging.getLogger("trump_game").removeHandler(handler)
                handler.close()


def run_isolated(
    code: str, directory: Path, *, timeout: float = 15
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=directory,
        env={**os.environ, "LOCALAPPDATA": str(directory / "本地 数据"), "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=False,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )


def test_client_version_with_none_stdio_does_not_load_qt(tmp_path: Path) -> None:
    code = (
        "import sys,pathlib,json;sys.stdout=sys.stderr=None;sys.argv=['TrumpClient.exe','--version'];"
        "from trump_game.client.__main__ import main;main();"
        "assert 'PySide6' not in sys.modules;"
    )
    result = run_isolated(code, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    log = tmp_path / "本地 数据" / "TrumpLandlord" / "client" / "logs" / "client-console.log"
    from trump_game import __version__

    assert log.read_text(encoding="utf-8").strip() == __version__


def test_real_frozen_server_defaults_and_none_stdio_are_safe(tmp_path: Path) -> None:
    with socket.socket() as allocation:
        allocation.bind(("127.0.0.1", 0))
        port = allocation.getsockname()[1]
    code = (
        "import sys;sys.frozen=True;sys.stdout=sys.stderr=None;"
        f"sys.argv=['TrumpServer.exe','--host','127.0.0.1','--port',{str(port)!r},"
        "'--discovery-port','0','--idle-timeout','0.3'];"
        "from trump_game.server.__main__ import main;main()"
    )
    result = run_isolated(code, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    data = tmp_path / "本地 数据" / "TrumpLandlord" / "server"
    assert (data / "scores.sqlite3").is_file()
    assert not (tmp_path / "data" / "scores.sqlite3").exists()
    console = (data / "logs" / "server-console.log").read_text(encoding="utf-8")
    assert "Finished server process" in console
    assert "Traceback (most recent call last)" not in console


def test_windowed_client_server_fallback_runs_without_qt(tmp_path: Path) -> None:
    with socket.socket() as allocation:
        allocation.bind(("127.0.0.1", 0))
        port = allocation.getsockname()[1]
    code = (
        "import sys;sys.frozen=True;sys.stdout=sys.stderr=None;"
        f"sys.argv=['TrumpClient.exe','--server','--host','127.0.0.1','--port',{str(port)!r},"
        "'--discovery-port','0','--idle-timeout','0.3'];"
        "from trump_game.client.__main__ import main;main();assert 'PySide6' not in sys.modules"
    )
    result = run_isolated(code, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    data = tmp_path / "本地 数据" / "TrumpLandlord" / "server"
    assert (data / "scores.sqlite3").is_file()
    assert "Finished server process" in (data / "logs" / "server-console.log").read_text(
        encoding="utf-8"
    )
