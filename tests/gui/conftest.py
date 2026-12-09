"""GUI测试共享真实Qt应用，不启动产品自动玩家。"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from PySide6.QtWidgets import QApplication


@pytest.fixture(scope="session")
def qapp() -> Iterator[QApplication]:
    """尊重调用方的QT_QPA_PLATFORM；Windows默认使用原生窗口插件。"""
    application = QApplication.instance()
    if application is None:
        application = QApplication([])
    application.setQuitOnLastWindowClosed(False)
    yield application
    application.processEvents()
