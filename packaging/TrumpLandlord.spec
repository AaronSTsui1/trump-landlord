# -*- mode: python ; coding: utf-8 -*-
"""三个启动程序共享同一分析和_internal依赖，保留独立入口和console模式。"""

from pathlib import Path

root = Path(SPECPATH).parent
entries = ['client_entry.py', 'server_entry.py', 'probe_entry.py']
a = Analysis(
    [str(root / 'packaging' / name) for name in entries],
    pathex=[str(root / 'src'), str(root / 'scripts')],
    binaries=[],
    datas=[(str(root / 'assets' / 'app.ico'), 'assets')],
    hiddenimports=[
        'uvicorn.logging', 'uvicorn.loops.asyncio',
        'uvicorn.protocols.http.h11_impl', 'uvicorn.protocols.websockets.websockets_impl',
        'uvicorn.lifespan.on', 'websockets.legacy.server',
    ],
    hookspath=[], hooksconfig={}, runtime_hooks=[],
    excludes=[
        'tkinter', 'pytest', 'ruff', 'PySide6.QtWebEngineCore',
        'PySide6.QtWebEngineWidgets', 'PySide6.QtMultimedia', 'PySide6.QtQml',
        'PySide6.QtQuick', 'PySide6.QtPdf', 'PySide6.QtTest',
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)
entry_toc = {Path(item[1]).name: item for item in a.scripts if Path(item[1]).name in entries}
assert set(entry_toc) == set(entries), entry_toc
runtime_scripts = [item for item in a.scripts if Path(item[1]).name not in entries]
programs = []
for entry, name, console in (
    ('client_entry.py', 'TrumpClient', False),
    ('server_entry.py', 'TrumpServer', True),
    ('probe_entry.py', 'TrumpProbe', True),
):
    programs.append(EXE(
        pyz, runtime_scripts + [entry_toc[entry]], [], exclude_binaries=True,
        name=name, debug=False, bootloader_ignore_signals=False, strip=False, upx=False,
        console=console, disable_windowed_traceback=False,
        icon=str(root / 'assets' / 'app.ico'),
        version=str(root / 'packaging' / 'windows_version.txt'),
        contents_directory='_internal',
    ))
COLLECT(
    *programs, a.binaries, a.datas, strip=False, upx=False,
    name='TrumpLandlord-1.0.0-rc1-Windows-x64',
)
