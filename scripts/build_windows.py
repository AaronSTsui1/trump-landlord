"""在Windows x64重建候选版；输出新目录，不删除或覆盖既有发布。"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE_NAME = "TrumpLandlord-1.0.0-rc1-Windows-x64"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="新的构建根目录；默认dist/windows-时间戳")
    args = parser.parse_args()
    if sys.platform != "win32" or platform.architecture()[0] != "64bit":
        parser.error("需要Windows x64构建环境")
    destination = (
        args.output or ROOT / "dist" / datetime.now().strftime("windows-%Y%m%d-%H%M%S")
    ).resolve()
    if destination.exists():
        parser.error(f"输出目录已存在，拒绝覆盖：{destination}")
    destination.mkdir(parents=True)
    log_path = destination / "build.log"
    command = [
        sys.executable,
        "-m",
        "PyInstaller",
        str(ROOT / "packaging/TrumpLandlord.spec"),
        "--distpath",
        str(destination),
        "--workpath",
        str(destination / "work"),
    ]
    with log_path.open("w", encoding="utf-8") as log:
        result = subprocess.run(
            command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=False
        )
    metadata = {
        "built_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "python": sys.version,
        "platform": platform.platform(),
        "pyinstaller": importlib.metadata.version("pyinstaller"),
        "version": "1.0.0rc1",
        "release_name": RELEASE_NAME,
        "command": command,
        "exit_code": result.returncode,
        "source_sha256": {
            str(path.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in sorted((ROOT / "src").rglob("*.py"))
        },
    }
    (destination / "build-info.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "exit_code": result.returncode,
                "release": str(destination / RELEASE_NAME),
                "log": str(log_path),
            },
            ensure_ascii=False,
        )
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
