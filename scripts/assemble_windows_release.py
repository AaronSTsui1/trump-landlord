"""将已验证的EXE目录装配成可发送候选包，附文档/许可/文件哈希。"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import shutil
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDES = (
    "windows-deployment.md",
    "startup-guide.md",
    "troubleshooting.md",
    "lan-acceptance.md",
    "rules.md",
    "release-notes.md",
    "final-test-report.md",
    "stage1-test-report.md",
    "stage2-test-report.md",
    "server-protocol.md",
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path)
    parser.add_argument("--zip", required=True, type=Path)
    args = parser.parse_args()
    release, archive = args.release.resolve(), args.zip.resolve()
    if archive.exists() or (release / "release-manifest.json").exists():
        parser.error("交付包或清单已存在，请指定新输出，不覆盖原候选包")
    for name in ("TrumpClient.exe", "TrumpServer.exe", "TrumpProbe.exe", "_internal/python312.dll"):
        if not (release / name).is_file():
            parser.error(f"缺少打包文件：{name}")
    docs = release / "docs"
    docs.mkdir(exist_ok=True)
    for name in GUIDES:
        shutil.copy2(ROOT / "docs" / name, docs / name)
    for name in ("stage1-pytest.xml", "stage2-pytest.xml", "stage2-core-baseline.json"):
        shutil.copy2(ROOT / "docs" / name, docs / name)
    scripts = release / "scripts"
    scripts.mkdir(exist_ok=True)
    shutil.copy2(ROOT / "scripts/audit_patterns.py", scripts / "audit_patterns.py")
    shutil.copy2(ROOT / "scripts/lan_probe.py", scripts / "lan_probe.py")
    shutil.copy2(ROOT / "requirements-lock.txt", release / "requirements-lock.txt")
    shutil.copy2(release.parent / "build-info.json", release / "build-info.json")
    (release / "先看这里.txt").write_text(
        "三人斗地主 1.0.0-rc1 候选版\n\n"
        "发给另外两人：发送同一份完整ZIP；全部解压，保留_internal，再双击TrumpClient.exe。\n"
        "房主：创建房间，提供大厅选中的局域网IP、端口、6位房号。\n"
        "其他两人：各自不同昵称，输入房号搜索或手填房主IP/端口加入。\n"
        "三人准备后房主开始。通常不需要另外双击TrumpServer.exe。\n\n"
        "详细教程：docs/startup-guide.md、windows-deployment.md、troubleshooting.md。\n"
        "只读诊断：TrumpProbe.exe --help。\n"
        "数据：%LOCALAPPDATA%\\TrumpLandlord；更新勿覆盖积分库。\n\n"
        "这是供现场试用的候选版：本机验证通过，三机真人及无Python干净机未测，用户稍后验收。\n"
        "无代码签名；不声明SmartScreen信誉或安全产品认证。\n",
        encoding="utf-8-sig",
    )
    licenses = release / "licenses"
    licenses.mkdir(exist_ok=True)
    inventory = []
    for distribution in sorted(
        importlib.metadata.distributions(), key=lambda d: d.metadata["Name"].lower()
    ):
        name, version = distribution.metadata["Name"], distribution.version
        if name == "trump-landlord":
            continue
        copied = []
        for file in distribution.files or ():
            value = str(file)
            if not any(
                token in Path(value).name.casefold() for token in ("license", "copying", "notice")
            ):
                continue
            source = Path(distribution.locate_file(file))
            if source.is_file():
                target = licenses / f"{name}-{version}" / value.replace("..", "parent")
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                copied.append(str(target.relative_to(release)).replace("\\", "/"))
        inventory.append(
            {
                "name": name,
                "version": version,
                "license_expression": distribution.metadata.get("License-Expression")
                or distribution.metadata.get("License"),
                "license_files": copied,
            }
        )
    python_license = Path(sys.base_prefix) / "LICENSE.txt"
    shutil.copy2(python_license, licenses / "Python-3.12-LICENSE.txt")
    (release / "dependency-inventory.json").write_text(
        json.dumps(
            {
                "scope": "complete_locked_build_environment_including_tools_not_all_are_runtime_components",
                "python": sys.version,
                "packages": inventory,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (licenses / "README.txt").write_text(
        "这里保留构建环境中发行包随附的许可文件及Python许可。清单包含开发和构建工具，并不表示全部都在运行时加载。\n"
        "Qt/PySide6使用动态DLL；原始源码和许可说明：https://code.qt.io/pyside/pyside-setup.git/ 及 https://www.qt.io/licensing/ 。\n"
        "本项目未选择额外公开源码许可；源代码快照随候选包供本项目审阅、重建和现场排障，不把第三方许可转授为项目许可。\n",
        encoding="utf-8",
    )
    with zipfile.ZipFile(release / "project-source.zip", "w", zipfile.ZIP_DEFLATED) as source_zip:
        for area in ("src", "scripts", "packaging", "assets", "tests"):
            for file in sorted((ROOT / area).rglob("*")):
                if file.is_file() and "__pycache__" not in file.parts and file.suffix != ".pyc":
                    source_zip.write(file, file.relative_to(ROOT))
        for filename in ("AGENTS.md", "pyproject.toml", "requirements-lock.txt"):
            source_zip.write(ROOT / filename, filename)
        for file in sorted((ROOT / "docs").glob("*.md")):
            source_zip.write(file, file.relative_to(ROOT))
    manifest = {
        "version": "1.0.0-rc1",
        "platform": "Windows-x64",
        "status": "candidate_for_user_three_pc_test",
        "assembled_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "three_pc_human_test": "not_executed",
        "clean_machine_without_python_test": "not_executed",
        "files": {
            str(file.relative_to(release)).replace("\\", "/"): {
                "sha256": digest(file),
                "bytes": file.stat().st_size,
            }
            for file in sorted(release.rglob("*"))
            if file.is_file()
        },
    }
    (release / "release-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as bundle:
        for file in sorted(release.rglob("*")):
            if file.is_file():
                bundle.write(file, Path(release.name) / file.relative_to(release))
    checksum = digest(archive)
    archive.with_suffix(archive.suffix + ".sha256").write_text(
        f"{checksum}  {archive.name}\n", encoding="ascii"
    )
    print(
        json.dumps(
            {"zip": str(archive), "bytes": archive.stat().st_size, "sha256": checksum},
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
