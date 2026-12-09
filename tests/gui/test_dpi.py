"""隔离Qt进程模拟DPI比例；布局检查不等于物理高DPI显示器真人实测。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.gui

PROBE = r"""
import json
import sys
from pathlib import Path
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QLabel, QLineEdit, QPushButton, QSpinBox, QWidget,
)
from trump_game.client.window import MainWindow

destination = Path(sys.argv[1])
destination.mkdir(parents=True, exist_ok=True)
app = QApplication([])
window = MainWindow(data_directory=destination / 'client-data')
window.show()
app.processEvents()
assert (window.width(), window.height()) == (1280, 800)
assert window.minimumSize() == window.maximumSize()
pages = {}
violations = []
for name, page in window.pages.items():
    window.stack.setCurrentWidget(page)
    app.processEvents()
    controls = []
    for widget in page.findChildren(QWidget):
        if not widget.isVisible() or not isinstance(widget, (QPushButton, QLineEdit, QLabel, QSpinBox, QComboBox, QCheckBox)):
            continue
        parent = widget.parentWidget()
        rect = widget.geometry()
        controls.append({'class': type(widget).__name__, 'name': widget.objectName(), 'rect': [rect.x(), rect.y(), rect.width(), rect.height()]})
        if parent is not None and not parent.rect().contains(rect):
            violations.append({'page': name, 'class': type(widget).__name__, 'name': widget.objectName(), 'rect': [rect.x(), rect.y(), rect.width(), rect.height()], 'parent': [parent.width(), parent.height()]})
    pixmap = window.grab()
    assert not pixmap.isNull()
    assert pixmap.save(str(destination / f'{name}.png'))
    pages[name] = {'controls': controls, 'page_size': [page.width(), page.height()], 'image_size': [pixmap.width(), pixmap.height()], 'device_pixel_ratio': pixmap.devicePixelRatio()}
report = {'logical_size': [window.width(),window.height()], 'scale': sys.argv[2], 'mode': 'QT_SCALE_FACTOR simulation, not physical monitor validation', 'pages': pages, 'violations': violations}
(destination / 'layout.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
window.close()
app.processEvents()
print(json.dumps(report, ensure_ascii=True))
raise SystemExit(1 if violations else 0)
"""


@pytest.mark.parametrize("scale", ("1", "1.25", "1.5", "2"))
def test_fixed_window_all_page_layout_at_simulated_dpi(tmp_path: Path, scale: str) -> None:
    """各子进程创建真实控件，但不连接服务，也不构造任何演示牌局快照。"""
    evidence = Path(os.environ.get("TRUMP_DPI_EVIDENCE_DIR", str(tmp_path / "dpi")))
    destination = evidence / f"scale-{scale}"
    result = subprocess.run(
        [sys.executable, "-c", PROBE, str(destination), scale],
        cwd=PROJECT_ROOT,
        env={
            **os.environ,
            "QT_SCALE_FACTOR": scale,
            "QT_QPA_PLATFORM": "offscreen",
            "PYTHONUTF8": "1",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report["logical_size"] == [1280, 800]
    assert set(report["pages"]) == {
        "main_menu",
        "nickname",
        "create_room",
        "join_room",
        "lobby",
        "table",
        "result",
    }
    assert not report["violations"]
    for page in report["pages"].values():
        assert page["device_pixel_ratio"] == float(scale)
        assert page["image_size"] == [int(1280 * float(scale)), int(800 * float(scale))]
