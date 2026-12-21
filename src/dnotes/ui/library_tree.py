"""Library drag targets. The repository owns each move, including folder validation."""

from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, QTimer, Qt, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QDrag, QPainter, QPen
from PySide6.QtWidgets import QLabel, QTreeWidget

ROLE = Qt.ItemDataRole.UserRole


def dropped_notes(event):
    """Accept local note archives only, and never ask Explorer to move the originals."""
    if not event.possibleActions() & Qt.DropAction.CopyAction:
        return ()
    paths = []
    for url in event.mimeData().urls():
        if not url.isLocalFile() or url.host():
            return ()
        path = Path(url.toLocalFile())
        if not path.is_absolute() or path.drive.startswith("\\\\") or path.suffix.lower() not in (".dnote", ".dnotes"):
            return ()
        paths.append(path)
    return tuple(paths)


def accept_copy(event):
    event.setDropAction(Qt.DropAction.CopyAction)
    event.accept()


class RootDropArea(QLabel):
    def __init__(self, tree):
        super().__init__("移到根目录")
        self.tree = tree
        self.setAcceptDrops(True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedHeight(36)
        self.setStyleSheet("background: #e0f1ef; color: #086564; border: 1px dashed #067f7c; border-radius: 6px")
        self.hide()

    def dragEnterEvent(self, event):
        if event.source() is self.tree and self.tree.can_move_to(None):
            event.acceptProposedAction()

    def dropEvent(self, event):
        if event.source() is self.tree and self.tree.can_move_to(None):
            self.tree.destination = (None, self.tree.topLevelItemCount())
            event.acceptProposedAction()


class LibraryTree(QTreeWidget):
    move_requested = Signal(str, object, object, int)
    files_dropped = Signal(object, object, int)
    rename_requested = Signal(object)

    def __init__(self):
        super().__init__()
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setExpandsOnDoubleClick(False)
        self._pressed_at = None
        self._renaming = False
        self._line = None
        self.root_drop = RootDropArea(self)
        self.dragged = None
        self.destination = None
        self._hover = None
        self._fade = QVariantAnimation(self)
        self._fade.setDuration(250)
        self._fade.setStartValue(25)
        self._fade.setEndValue(75)
        self._fade.valueChanged.connect(lambda _: self.viewport().update())
        self._expand = QTimer(self)
        self._expand.setSingleShot(True)
        self._expand.timeout.connect(self._expand_target)
        self._scroll = QTimer(self)
        self._scroll.setInterval(85)
        self._scroll.timeout.connect(self._scroll_step)
        self._drag_point = QPoint()

    def mousePressEvent(self, event):
        self._renaming = False
        self._pressed_at = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._renaming and event.button() == Qt.MouseButton.LeftButton:
            self._renaming = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        point = event.position().toPoint()
        item = self.itemAt(point)
        if (item and event.button() == Qt.MouseButton.LeftButton
                and self.visualItemRect(item).contains(point)):
            self._renaming = True
            self.rename_requested.emit(item)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def drawRow(self, painter, option, index):
        if self.dragged is None or self.itemFromIndex(index) is not self.dragged:
            super().drawRow(painter, option, index)

    def startDrag(self, supported_actions):
        item = self.currentItem()
        if item is None:
            return
        kind, item_id = item.data(0, ROLE)
        self.destination = None
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData("application/x-dnotes-tree-item", item_id.bytes)
        drag.setMimeData(mime)
        rect = self.visualItemRect(item)
        drag.setPixmap(self.viewport().grab(rect))
        if self._pressed_at is not None:
            drag.setHotSpot(self._pressed_at - rect.topLeft())
        expanded = item.isExpanded()
        self.dragged = item
        item.setExpanded(False)
        self.viewport().repaint()
        self.root_drop.setVisible(item.parent() is not None)
        try:
            result = drag.exec(Qt.DropAction.MoveAction)
        finally:
            self._scroll.stop()
            self._highlight(None)
            self.root_drop.hide()
            self.dragged = None
            item.setExpanded(expanded)
            self.viewport().update()
            drag.deleteLater()
        if result == Qt.DropAction.MoveAction and self.destination is not None:
            self.move_requested.emit(kind, item_id, *self.destination)
        else:
            self.scrollToItem(item)

    def can_move_to(self, target) -> bool:
        source = self.dragged
        if source is None or target is source.parent():
            return False
        if target is not None and target.data(0, ROLE)[0] != "folder":
            return False
        while target is not None:
            if target is source:
                return False
            target = target.parent()
        return True

    def _destination_at(self, point):
        """A folder centre receives children. Row edges insert between siblings."""
        if not self.viewport().rect().contains(point):
            return None
        target = self.itemAt(point)
        source = self.dragged
        if target is not None and target is source:
            return None
        hover = line = None
        if target is None:
            parent = None
            index = self.topLevelItemCount()
            line = (4, max(2, point.y()))
        else:
            rect = self.visualItemRect(target)
            inset = max(4, rect.height() // 4)
            if target.data(0, ROLE)[0] == "folder" and rect.top() + inset <= point.y() <= rect.bottom() - inset:
                hover = parent = target
                index = target.childCount()
            else:
                parent = target.parent()
                siblings = parent or self.invisibleRootItem()
                after = point.y() > rect.center().y()
                index = siblings.indexOfChild(target) + int(after)
                last = target
                while after and last.isExpanded() and last.childCount():
                    last = last.child(last.childCount() - 1)
                line = (rect.left(), self.visualItemRect(last).bottom() if after else max(1, rect.top()))
        if source is not None:
            if parent is source.parent():
                old = (parent or self.invisibleRootItem()).indexOfChild(source)
                if old < index:
                    index -= 1
                if old == index:
                    return None
            elif not self.can_move_to(parent):
                return None
        self._highlight(hover, line)
        return (parent.data(0, ROLE)[1] if parent else None), index

    def dragEnterEvent(self, event):
        if event.source() is self and self.dragged is not None:
            event.acceptProposedAction()
        elif dropped_notes(event):
            accept_copy(event)
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        internal = event.source() is self and self.dragged is not None
        self._drag_point = event.position().toPoint()
        if self._drag_point.y() < 16 or self._drag_point.y() >= self.viewport().height() - 16:
            if not self._scroll.isActive():
                self._scroll.start()
        else:
            self._scroll.stop()
        if (internal or dropped_notes(event)) and self._destination_at(self._drag_point) is not None:
            if internal:
                event.acceptProposedAction()
            else:
                accept_copy(event)
        else:
            self._highlight(None)
            event.ignore()

    def _scroll_step(self):
        bar = self.verticalScrollBar()
        prior = bar.value()
        bar.setValue(prior + (-1 if self._drag_point.y() < 16 else 1))
        if bar.value() == prior:
            self._scroll.stop()
        elif self._destination_at(self._drag_point) is None:
            self._highlight(None)

    def dragLeaveEvent(self, event):
        self._scroll.stop()
        self._highlight(None)
        event.accept()

    def dropEvent(self, event):
        self._scroll.stop()
        internal = event.source() is self and self.dragged is not None
        paths = () if internal else dropped_notes(event)
        destination = self._destination_at(event.position().toPoint()) if internal or paths else None
        self._highlight(None)
        if destination is None:
            event.ignore()
        elif internal:
            self.destination = destination
            event.acceptProposedAction()
        else:
            accept_copy(event)
            self.files_dropped.emit(paths, *destination)

    def _highlight(self, target, line=None):
        if target is self._hover and self._line == line:
            return
        self._line = line
        self._fade.stop()
        self._expand.stop()
        self._hover = target
        if target is not None:
            self._fade.start()
            self._expand.start(600)
        self.viewport().update()

    def _expand_target(self):
        if self._hover is not None:
            self._hover.setExpanded(True)

    def paintEvent(self, event):
        super().paintEvent(event)
        if self._line is not None:
            x, y = self._line
            painter = QPainter(self.viewport())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor("#067f7c"), 2))
            painter.drawLine(x + 4, y, self.viewport().width() - 4, y)
            painter.drawEllipse(QPoint(x + 3, y), 2, 2)
            painter.end()
        if self._hover is not None:
            rect = self.visualItemRect(self._hover).adjusted(1, 1, -1, -1)
            painter = QPainter(self.viewport())
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QColor("#067f7c"))
            painter.setBrush(QColor(6, 127, 124, self._fade.currentValue()))
            painter.drawRoundedRect(rect, 6, 6)
            painter.end()
