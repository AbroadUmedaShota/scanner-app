"""Shared native widgets, colors and original line art for the operator screens."""
import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QFontDatabase, QIcon, QPainter, QPalette, QColor, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QFrame, QLabel, QPushButton

BLUE = "#1559CC"
MUTED = "#52647B"

_PATHS = {
    "scanner": "M5 10 3 14v5a1 1 0 0 0 1 1h16a1 1 0 0 0 1-1v-5l-2-4M3 14h18M7 17h1M7 10V3h10v7M10 6h4M10 9h4",
    "new": "M12 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9l-6-6h-2M14 3v6h6M12 11v6M9 14h6",
    "history": "M3 5v5h5M3 10a9 9 0 1 1 2 8M12 7v5l4 2",
    "folder": "M3 7V5a1 1 0 0 1 1-1h6l2 3h8a1 1 0 0 1 1 1v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7ZM3 10h18",
    "work": "M9 5V3h6v2M8 6H5a1 1 0 0 0-1 1v13a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1V7a1 1 0 0 0-1-1h-3M8 5h8v3H8ZM8 12h8M8 16h6",
    "refresh": "M20 4v5h-5M4 20v-5h5M20 9a8.5 8.5 0 0 0-16 0M4 15a8.5 8.5 0 0 0 16 0",
    "play": "M7 4v16l13-8Z",
    "check": "M4 13l5 5L20 6",
    "stop": "M5 5h14v14H5Z",
    "eye": "M2 12Q12 -3 22 12Q12 27 2 12ZM15 12a3 3 0 1 0-6 0a3 3 0 1 0 6 0",
}


def icon(name, color=BLUE, size=18):
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
           f'<path d="{_PATHS[name]}" fill="none" stroke="{color}" stroke-width="1.9" '
           'stroke-linecap="round" stroke-linejoin="round"/></svg>')
    pixmap = QPixmap(size * 2, size * 2)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


def set_kind(widget, kind):
    if widget.property("kind") != kind:
        widget.setProperty("kind", kind)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.updateGeometry()


def label(text, kind="", parent=None):
    widget = QLabel(parent)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setText(text)
    if kind:
        widget.setProperty("kind", kind)
    return widget


def button(text, kind="", parent=None):
    widget = QPushButton(text, parent)
    widget.setAutoDefault(False)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    if kind:
        widget.setProperty("kind", kind)
    return widget


def card(parent=None):
    widget = QFrame(parent)
    widget.setProperty("kind", "card")
    return widget


def apply_theme(app):
    app.setStyle("Fusion")
    # Qt's offscreen platform does not enumerate installed fonts on Windows.
    if os.name == "nt" and app.platformName() == "offscreen" and not QFontDatabase.families():
        folder = Path(os.environ["WINDIR"]) / "Fonts"
        for name in ("YuGothM.ttc", "YuGothB.ttc", "meiryo.ttc", "meiryob.ttc", "segoeui.ttf", "segoeuib.ttf"):
            QFontDatabase.addApplicationFont(str(folder / name))
    palette = app.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor("#F3F6FA"))
    app.setPalette(palette)
    font = QFont()
    font.setFamilies(["Yu Gothic UI", "Meiryo UI", "Segoe UI"])
    font.setPixelSize(14)
    app.setFont(font)
    app.setWindowIcon(icon("scanner", size=32))
    app.setStyleSheet("""
    QWidget { color: #172D4C; }
    QMainWindow, QDialog, QStackedWidget, QScrollArea { background: #F3F6FA; }
    QScrollArea { border: none; }
    QFrame[kind="card"] { border: 1px solid #DCE3EC; border-radius: 11px; background: white; }
    QFrame#topBar { background: white; border-bottom: 1px solid #DCE3EC; }
    QFrame#divider { background: #E5EBF3; }
    QLabel { background: transparent; }
    QLabel[kind="title"] { font-size: 24px; font-weight: 700; color: #122A4D; }
    QLabel[kind="heading"] { font-size: 16px; font-weight: 700; }
    QLabel[kind="muted"] { color: #52647B; font-size: 13px; }
    QLabel[kind="field"] { font-weight: 600; color: #394F6C; font-size: 13px; }
    QLabel[kind="number"] { color: #1559CC; font-size: 26px; font-weight: 700; }
    QLabel[kind="badge"], QLabel[kind="warning"], QLabel[kind="success"], QLabel[kind="danger"] {
        background: #EBF2FF; color: #1559CC; font-size: 13px; font-weight: 600;
        border-radius: 6px; padding: 5px 10px;
    }
    QLabel[kind="success"] { background: #DEF6F0; color: #086656; }
    QLabel[kind="warning"] { background: #FFF2D9; color: #8B4F05; }
    QLabel[kind="danger"] { background: #FDE9EB; color: #AD2936; }
    QLineEdit, QComboBox, QTextEdit, QPlainTextEdit, QSpinBox {
        border: 1px solid #C9D5E4; background: white; border-radius: 6px;
        selection-background-color: #1559CC; padding: 7px 10px; min-height: 19px;
    }
    QLineEdit:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus, QSpinBox:focus {
        border-color: #1559CC;
    }
    QComboBox QAbstractItemView { background: white; selection-background-color: #E2EDFF;
        selection-color: #134EB4; padding: 3px; outline: none; }
    QPushButton {
        border: 1px solid #CBDAEB; border-radius: 7px; background: white;
        color: #244266; font-weight: 600; padding: 7px 14px;
    }
    QPushButton:focus { border-color: #1559CC; }
    QPushButton:hover, QPushButton:checked { background: #EBF2FF; color: #1251BA; border-color: #99BAEC; }
    QPushButton:pressed { background: #DCE9FF; }
    QPushButton[kind="ghost"] { border-color: transparent; background: transparent; color: #1559CC; }
    QPushButton[kind="ghost"]:hover, QPushButton[kind="ghost"]:focus { background: #EBF2FF; }
    QPushButton[kind="primary"] { color: white; background: #1559CC; border-color: #1559CC; }
    QPushButton[kind="primary"]:hover { background: #0B49AE; }
    QPushButton[kind="primary"]:focus { border-color: #003077; }
    QPushButton[kind="primary"]:pressed { background: #103E8C; }
    QPushButton[kind="danger"] { background: #FFF7F7; color: #B02938; border-color: #E4B9BE; }
    QPushButton[kind="danger"]:hover { background: #FFE9EB; }
    QPushButton[kind="nav"] { border: none; border-bottom: 3px solid transparent;
        border-radius: 0; padding: 0 18px; background: white; color: #52647B; }
    QPushButton[kind="nav"]:hover, QPushButton[kind="nav"]:focus { background: #F2F7FF; }
    QPushButton[kind="nav"]:checked { color: #1559CC; border-bottom-color: #1559CC; }
    QPushButton:disabled, QPushButton[kind="primary"]:disabled, QPushButton[kind="danger"]:disabled {
        color: #8393A9; background: #EDF1F7; border-color: #DCE3EC;
    }
    QProgressBar { background: #E5ECF6; border: none; border-radius: 4px; }
    QProgressBar::chunk { background: #1559CC; border-radius: 4px; }
    QTableWidget { background: white; border: none; gridline-color: #E6EBF2;
        selection-background-color: #EBF2FF; selection-color: #1559CC; }
    QHeaderView::section { background: #F3F6FA; color: #52647B; padding: 7px;
        border: none; font-size: 13px; font-weight: 600; }
    QToolTip { color: white; background: #172D4C; padding: 4px; border: none; }
    """)
