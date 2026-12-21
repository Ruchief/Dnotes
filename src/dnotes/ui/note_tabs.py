"""Tab ordering within a window and dragging a tab to another window."""

from PySide6.QtCore import QPoint, QSize, Qt, Signal
from PySide6.QtWidgets import QApplication, QTabBar, QToolButton

from dnotes.ui.appearance import line_icon


class NoteTabs(QTabBar):
    drop_outside = Signal(object, QPoint)

    def __init__(self):
        super().__init__()
        self.setMovable(True)
        self.setMinimumHeight(32)
        self._pressed = None
        self._origin = QPoint()
        self._outside = False

    def tabInserted(self, index: int) -> None:
        super().tabInserted(index)
        close = QToolButton(self)
        close.setObjectName("tabClose")
        close.setFixedSize(18, 18)
        close.setIconSize(QSize(14, 14))
        close.setIcon(line_icon("close"))
        close.setToolTip("关闭页签")
        close.setAccessibleName("关闭页签")
        close.clicked.connect(self._close_tab)
        self.setTabButton(index, QTabBar.ButtonPosition.RightSide, close)

    def _close_tab(self) -> None:
        button = self.sender()
        for index in range(self.count()):
            if self.tabButton(index, QTabBar.ButtonPosition.RightSide) is button:
                self.tabCloseRequested.emit(index)
                return

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._origin = event.position().toPoint()
            index = self.tabAt(self._origin)
            self._pressed = self.tabData(index) if index >= 0 else None
            self._outside = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        point = event.position().toPoint()
        self._outside = bool(
            self._pressed is not None and event.buttons() & Qt.MouseButton.LeftButton
            and (point - self._origin).manhattanLength() >= QApplication.startDragDistance()
            and not self.rect().adjusted(-8, -8, 8, 8).contains(point)
        )
        if self._outside:
            self.setCursor(Qt.CursorShape.DragMoveCursor)
            event.accept()
        else:
            self.unsetCursor()
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        note_id, self._pressed = self._pressed, None
        outside, self._outside = self._outside, False
        self.unsetCursor()
        super().mouseReleaseEvent(event)
        if outside and note_id is not None:
            self.drop_outside.emit(note_id, event.globalPosition().toPoint())
