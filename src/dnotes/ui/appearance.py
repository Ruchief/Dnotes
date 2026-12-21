"""Light desktop chrome and small, local line icons for Dnotes."""

from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF


@lru_cache(maxsize=16)
def line_icon(name: str) -> QIcon:
    pixmap = QPixmap(48, 48)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(2, 2)
    painter.setPen(QPen(QColor("#464749"), 1.65, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))

    def stroke(*points):
        painter.drawPolyline(QPolygonF([QPointF(x, y) for x, y in points]))

    if name == "note":
        painter.drawRoundedRect(QRectF(4, 2.5, 16, 19), 2.5, 2.5)
        stroke((8, 8), (16, 8))
        stroke((8, 12), (16, 12))
        stroke((8, 16), (12, 16))
    elif name == "folder":
        stroke((3, 8), (3, 5), (9, 5), (12, 8), (21, 8), (21, 19), (3, 19), (3, 8), (12, 8))
    elif name == "new":
        stroke((12, 4), (5, 4), (3, 6), (3, 19), (5, 21), (18, 21), (20, 19), (20, 12))
        stroke((9, 15), (10, 11), (19, 2), (22, 5), (13, 14), (9, 15))
    elif name == "search":
        painter.drawEllipse(QRectF(3, 3, 14, 14))
        stroke((15, 15), (21, 21))
    elif name == "pin":
        stroke((9, 5), (15, 2), (22, 9), (19, 15), (15, 13), (11, 17), (7, 13), (11, 9), (9, 5))
        stroke((9, 15), (3, 21))
    elif name == "region":
        for x, dx in ((3, 5), (21, -5)):
            for y, dy in ((3, 5), (21, -5)):
                stroke((x + dx, y), (x, y), (x, y + dy))
        stroke((9, 12), (15, 12))
        stroke((12, 9), (12, 15))
    elif name == "screen":
        painter.drawRoundedRect(QRectF(2, 4, 20, 13), 2, 2)
        stroke((12, 17), (12, 20))
        stroke((8, 20), (16, 20))
    elif name == "window":
        painter.drawRoundedRect(QRectF(2, 4, 20, 16), 2, 2)
        stroke((2, 9), (22, 9))
        painter.drawPoint(QPointF(6, 6.5))
    elif name == "sticky":
        stroke((4, 3), (20, 3), (20, 14), (13, 21), (4, 21), (4, 3))
        stroke((13, 21), (13, 14), (20, 14))
    elif name == "plus":
        stroke((5, 12), (19, 12))
        stroke((12, 5), (12, 19))
    elif name == "close":
        stroke((6, 6), (18, 18))
        stroke((6, 18), (18, 6))
    painter.end()
    pixmap.setDevicePixelRatio(2)
    return QIcon(pixmap)


WINDOW_STYLE = """
QMainWindow, QMenuBar, QToolBar, QStatusBar, QDialog {
    background: #ffffff; color: #252628;
}
QMenuBar, QMenu, QToolButton, QPushButton, QTabBar, QTreeWidget, QStatusBar, QDialog {
    font-family: "Microsoft YaHei UI"; font-size: 13px;
}
QMenuBar { padding: 4px 8px; border-bottom: 1px solid #eeeeee; }
QMenuBar::item { background: transparent; padding: 5px 10px; border-radius: 6px; }
QToolBar { border: none; border-bottom: 1px solid #e9e9e9; padding: 5px; spacing: 3px; }
QToolBar QToolButton { padding: 5px 9px; }
QToolButton {
    color: #303133; background: transparent; border: none; padding: 6px 9px; border-radius: 7px;
}
QToolButton::menu-button { border: none; width: 15px; }
QToolButton[popupMode="1"] { padding-right: 20px; }
QToolButton:hover, QMenuBar::item:selected, QMenu::item:selected {
    background: #eeeeef; color: #17181a;
}
QToolButton:checked, QToolButton:pressed, QMenuBar::item:pressed { background: #e4e5e7; }
QToolButton:disabled, QMenu::item:disabled, QMenuBar::item:disabled { color: #97989b; }
QMenu {
    background: white; color: #242527; border: 1px solid #dedfe1; padding: 5px;
}
QMenu::item { padding: 7px 24px; border-radius: 5px; }
QMenu::separator { height: 1px; background: #eeeeee; margin: 5px 8px; }
QWidget#library { background: #f7f7f8; }
QLabel#libraryHeading { color: #696b70; font: 12px "Microsoft YaHei UI"; padding-left: 9px; }
QWidget#library QToolButton { text-align: left; padding: 7px 10px; }
QWidget#library QToolButton#addFolder { padding: 4px; }
QTreeWidget#notes {
    border: none; background: transparent; color: #38393c; outline: none;
    selection-background-color: #e6e7e9; selection-color: #18191b;
}
QTreeWidget#notes::item { height: 33px; padding: 0 4px; border-radius: 7px; }
QTreeWidget#notes::item:hover { background: #eeeeef; }
QTreeWidget#notes::item:selected { color: #18191b; background: #e6e7e9; }
QSplitter::handle { background: #e9e9eb; }
QWidget#noteArea, QTabBar { background: #ffffff; }
QTabBar { border: none; }
QTabBar::tab {
    color: #65666a; background: transparent; padding: 2px 8px 2px 11px;
    margin: 2px 2px; border-radius: 6px; min-width: 64px;
}
QToolButton#tabClose { padding: 1px; border-radius: 5px; }
QToolButton#tabClose:hover { background: #dedee0; }
QTabBar::tab:hover { background: #f6f6f7; }
QTabBar::tab:selected { background: #eeeeef; color: #19191b; }
QLineEdit#inlineRename {
    background: #ffffff; color: #252628; border: 1px solid #067f7c; border-radius: 5px;
    padding: 1px 5px; font: 13px "Microsoft YaHei UI";
}
QGraphicsView { border: none; }
QStatusBar { border-top: 1px solid #ededee; color: #686a70; padding: 3px 8px; font-size: 12px; }
QStatusBar::item { border: none; }
QDialog QLabel, QDialog QCheckBox { color: #303135; }
QDialog QScrollArea, QDialog QListWidget, QDialog QTableWidget {
    border: 1px solid #e4e4e6; border-radius: 8px; background: white; color: #242528;
}
QDialog QLineEdit, QDialog QComboBox, QDialog QSpinBox {
    border: 1px solid #dedfe1; background: white; color: #252628; padding: 5px 8px; border-radius: 6px;
}
QDialog QLineEdit:focus { border-color: #777a81; }
QDialog QPushButton {
    background: #f5f5f6; color: #222326; padding: 6px 13px; border: 1px solid #dedfe1; border-radius: 7px;
}
QDialog QPushButton:hover { background: #eaeaec; }
QDialog QPushButton:default { background: #252628; color: white; border-color: #252628; }
QDialog QPushButton:disabled { color: #999b9f; }
QScrollBar:vertical { width: 12px; background: #f8f8f8; }
QScrollBar:horizontal { height: 12px; background: #f8f8f8; }
QScrollBar::handle { background: #cdced0; border-radius: 4px; margin: 2px; min-height: 24px; min-width: 24px; }
QScrollBar::handle:hover { background: #a7a8ab; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
"""
