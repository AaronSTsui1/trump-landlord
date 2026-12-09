"""原生桌面统一色彩；不依赖浏览器或外部样式资源。"""

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

INK = "#183d38"
TEAL = "#164e44"
GOLD = "#d8b56d"
PAPER = "#fffdf7"
MUTED = "#73877f"

APP_STYLE = """
QWidget { font-family: 'Microsoft YaHei UI', 'Microsoft YaHei'; font-size: 14px; }
QMainWindow, QDialog { background: #f4f2e9; color: #183d38; }
QLabel { color: #183d38; background: transparent; }
QPushButton {
    background: #fffdf7; color: #183d38; border: 1px solid #d9ded3;
    border-radius: 10px; padding: 10px 20px; font-weight: 600;
}
QPushButton:hover { background: #e7ede1; border-color: #91aaa0; }
QPushButton:pressed { background: #d9e5d7; }
QPushButton:disabled { background: #e5e8e1; color: #a0aaa1; border-color: #dce0d7; }
QPushButton[primary='true'] { background: #235e50; color: white; border-color: #235e50; }
QPushButton[primary='true']:hover { background: #317360; }
QPushButton[primary='true']:disabled { background: #829b8c; border-color: #829b8c; }
QLineEdit, QSpinBox, QComboBox {
    border: 1px solid #cad6ca; border-radius: 9px; background: #fffdf7;
    color: #183d38; padding: 10px 12px; selection-background-color: #acc9b8;
}
QLineEdit:focus, QSpinBox:focus { border: 1px solid #4c8069; }
QFrame[panel='true'] { background: #fffdf7; border: 1px solid #e1e5da; border-radius: 16px; }
QMessageBox { background: #f4f2e9; }
"""


def apply_theme(application: QApplication) -> None:
    """主窗口创建前设置字体，Qt自动按系统DPI缩放逻辑尺寸。"""
    application.setFont(QFont("Microsoft YaHei UI", 10))
    application.setStyleSheet(APP_STYLE)
