"""Viewport input, layout navigation, and coordinate mapping."""

import math

from PySide6.QtCore import QEvent, QLineF, QPoint, QPointF, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QRegion
from PySide6.QtWidgets import (
    QApplication, QColorDialog, QFontDialog, QGraphicsScene, QGraphicsView, QMenu, QMessageBox, QRubberBand,
)

from dnotes.blocks.table import cell_font
from dnotes.canvas.controller import CANVAS_LIMIT, CanvasController
from dnotes.canvas.resize import FrameGrip
from dnotes.domain.document import NoteSnapshot
from dnotes.domain.layout import AUTO_COLUMN_WIDTH, GRID_SIZE
from dnotes.domain.table import CellStyle, parse_tsv, to_tsv
from dnotes.ui.table_editor import TableEditor
from dnotes.ui.shortcuts import matches

PAN_BUTTONS = Qt.MouseButton.LeftButton | Qt.MouseButton.RightButton


class CanvasView(QGraphicsView):
    image_context = Signal(object, object)
    text_context = Signal(object)
    def __init__(self, parent=None, snapshot: NoteSnapshot | None = None) -> None:
        scene = QGraphicsScene()
        scene.setSceneRect(-1024, -1024, 2048, 2048)
        super().__init__(scene, parent)
        # Let the owning window handle note archives, including drops over a graphics item.
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)
        scene.setParent(self)
        self.controller = CanvasController(scene, snapshot)
        self.controller.selection_changed.connect(self.viewport().update)
        self.setBackgroundBrush(QColor("#fff8e5"))
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.NoAnchor)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setMouseTracking(True)
        self._show_grid = False
        self._layout = "free"
        self._free_center = QPointF()
        self._auto_center = QPointF(120, 20)
        self.controller.history.indexChanged.connect(self._layout_changed)

        self._gesture: str | None = None
        self._gesture_button = Qt.MouseButton.NoButton
        self._origin = QPoint()
        self._last_pan = QPoint()
        self._suppress_context = False
        self._selection_before_press = set()
        self._space_held = False
        self._pan_key = None
        self._moved = False
        self._initial_selection = set()
        self._cell_drag = None
        self._cell_menu = None
        self._resize = None
        self._frame_drag = None
        self._rubber_band = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())
        if snapshot is not None:
            self._layout_changed()

    def set_grid_visible(self, visible: bool) -> None:
        self._show_grid = visible
        self.viewport().update()

    @property
    def grid_visible(self) -> bool:
        return self._show_grid

    def _layout_changed(self) -> None:
        new_layout = self.controller.document.layout_mode
        if self._layout != "auto" and new_layout == "auto":
            self._free_center = self.mapToScene(self.viewport().rect().center())
            self.centerOn(self._auto_center)
        elif self._layout == "auto" and new_layout != "auto":
            self._auto_center = self.mapToScene(self.viewport().rect().center())
            self.centerOn(self._free_center)
        self._layout = new_layout
        self.viewport().update()

    def drawBackground(self, painter, rect: QRectF) -> None:
        super().drawBackground(painter, rect)
        if not self._show_grid:
            return
        pen = QPen(QColor("#dfd2ae"))
        pen.setCosmetic(True)
        painter.setPen(pen)
        step = GRID_SIZE
        scale = max(abs(self.transform().m11()), 0.1)
        while step * scale < 7:
            step *= 2
        left = math.floor(rect.left() / step) * step
        top = math.floor(rect.top() / step) * step
        lines = [
            QLineF(x, rect.top(), x, rect.bottom())
            for x in range(left, math.ceil(rect.right()) + step, step)
        ]
        lines.extend(
            QLineF(rect.left(), y, rect.right(), y)
            for y in range(top, math.ceil(rect.bottom()) + step, step)
        )
        if lines:
            painter.drawLines(lines)

    def _picture_handles(self):
        block_id = self.controller.selected_picture()
        if block_id is None:
            return None, ()
        item = self.controller.items[block_id]
        bounds = item.mapRectToScene(item.rect())
        return block_id, (bounds.topLeft(), bounds.topRight(), bounds.bottomRight(), bounds.bottomLeft())

    def _picture_handle_at(self, position):
        block_id, corners = self._picture_handles()
        for index, corner in enumerate(corners):
            point = self.mapFromScene(corner)
            if abs(position.x() - point.x()) <= 5 and abs(position.y() - point.y()) <= 5:
                return block_id, index, corners
        return None

    def _frame_handles(self):
        controller = self.controller
        if len(controller.selection) != 1 or controller.editing is not None:
            return None, {}
        block_id = next(iter(controller.selection))
        if controller.document.blocks[block_id].kind not in ("code", "table"):
            return None, {}
        item = controller.items[block_id]
        bounds = item.mapRectToScene(item.rect())
        corners = {
            "top-left": bounds.topLeft(), "top-right": bounds.topRight(),
            "bottom-right": bounds.bottomRight(), "bottom-left": bounds.bottomLeft(),
        }
        if bounds.width() * self.transform().m11() > 24:
            corners["top"] = QPointF(bounds.center().x(), bounds.top())
            corners["bottom"] = QPointF(bounds.center().x(), bounds.bottom())
        if bounds.height() * self.transform().m11() > 24:
            corners["left"] = QPointF(bounds.left(), bounds.center().y())
            corners["right"] = QPointF(bounds.right(), bounds.center().y())
        return block_id, corners

    def _frame_grip_at(self, position):
        controller = self.controller
        if controller.editing is not None:
            return None
        selected, handles = self._frame_handles()
        for edge, handle in handles.items():
            offset = self.mapFromScene(handle) - position
            if max(abs(offset.x()), abs(offset.y())) <= 5:
                table = controller.table_item(selected)
                return FrameGrip(selected, edge, heights=table.heights if table else ())
        point = self.mapToScene(position)
        block_id = controller.block_at(point)
        if block_id is None or (len(controller.selection) > 1 and block_id in controller.selection):
            return None
        table = controller.table_item(block_id)
        tolerance = 4 / self.transform().m11()
        if table:
            divider = table.divider_at(point, tolerance)
            if divider:
                return FrameGrip(block_id, *divider, table.heights)
        if block_id == selected:
            item = controller.items[block_id]
            rect = item.mapRectToScene(item.rect())
            for edge, offset in (("left", point.x() - rect.left()), ("right", rect.right() - point.x()),
                                 ("top", point.y() - rect.top()), ("bottom", rect.bottom() - point.y())):
                if offset <= tolerance:
                    return FrameGrip(block_id, edge, heights=table.heights if table else ())
        return None

    def _block_region(self, block_id) -> QRegion:
        item = self.controller.items[block_id]
        rect = self.mapFromScene(item.mapRectToScene(item.rect())).boundingRect()
        return QRegion(rect.adjusted(-6, -6, 6, 6))

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        _, corners = self._picture_handles()
        if not corners:
            corners = self._frame_handles()[1].values()
        if corners:
            painter = QPainter(self.viewport())
            painter.setPen(QColor("#2563eb"))
            painter.setBrush(QColor("#ffffff"))
            for corner in corners:
                point = self.mapFromScene(corner)
                painter.drawRect(QRect(point.x() - 4, point.y() - 4, 8, 8))
            painter.end()

    def _picture_size_at(self, position: QPoint) -> QRectF:
        block_id, corner, corners = self._resize
        fixed, moving = corners[(corner + 2) % 4], corners[corner]
        block = self.controller.document.blocks[block_id]
        width, height = block.image_size or (block.width, block.height)
        direction = QPointF(1 if moving.x() >= fixed.x() else -1,
                            height / width if moving.y() >= fixed.y() else -height / width)
        delta = self.mapToScene(position) - self.mapToScene(self._origin)
        extent = QPointF.dotProduct(moving + delta - fixed, direction) / QPointF.dotProduct(direction, direction)
        limit_x = CANVAS_LIMIT - fixed.x() if direction.x() > 0 else CANVAS_LIMIT + fixed.x()
        limit_y = CANVAS_LIMIT - fixed.y() if direction.y() > 0 else CANVAS_LIMIT + fixed.y()
        maximum = min(limit_x, limit_y / abs(direction.y()), CANVAS_LIMIT / max(1, abs(direction.y())))
        if self._layout == "auto":
            maximum = min(maximum, AUTO_COLUMN_WIDTH)
        extent = min(maximum, max(8, extent))
        return QRectF(fixed, fixed + direction * extent).normalized()

    def _selection_rect(self, position: QPoint) -> QRectF:
        return QRectF(self.mapToScene(self._origin), self.mapToScene(position)).normalized()

    def _pan(self, position: QPoint) -> None:
        if position == self._last_pan:
            return
        delta = self.mapToScene(self._last_pan) - self.mapToScene(position)
        visible = self.mapToScene(self.viewport().rect()).boundingRect().translated(delta)
        self._grow_to(visible)
        self.centerOn(visible.center())
        self._last_pan = position

    def _grow_to(self, visible: QRectF) -> None:
        scene_bounds = QRectF(-CANVAS_LIMIT, -CANVAS_LIMIT, 2 * CANVAS_LIMIT, 2 * CANVAS_LIMIT)
        scene = self.scene()
        scene.setSceneRect(scene.sceneRect().united(visible).intersected(scene_bounds))

    def mousePressEvent(self, event) -> None:
        position = event.position().toPoint()
        controller = self.controller
        if event.buttons() & PAN_BUTTONS == PAN_BUTTONS:
            if self._gesture == "move":
                controller.preview_move(QPointF())
            elif self._gesture == "cells":
                table, _, previous = self._cell_drag
                table.select_cells(previous)
            self._reset_gesture()
            grabber = self.scene().mouseGrabberItem()
            if grabber is not None:
                grabber.ungrabMouse()
            controller.set_selection(self._selection_before_press.intersection(controller.items))
            self._suppress_context = True
            self._start_pan(position, PAN_BUTTONS)
            event.accept()
            return
        if self._gesture is not None:
            event.accept()
            return
        self._suppress_context = False
        self._selection_before_press = controller.selection.copy()
        point = self.mapToScene(position)
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return
        block_id = controller.block_at(point)
        editing = controller.editing
        if editing is not None:
            table = controller.table_item(editing)
            if block_id == editing and (table is None or (
                table.cell_at(point) == table.editing_cell
                and not event.modifiers() & Qt.KeyboardModifier.ControlModifier
            )):
                editor = controller.editors[editing]
                if event.button() == Qt.MouseButton.LeftButton and editor.on_checkbox(editor.mapFromScene(point)):
                    self._gesture = "checkbox"
                    self._gesture_button = event.button()
                    self._origin = position
                    self._moved = False
                    event.accept()
                    return
                super().mousePressEvent(event)
                return
            controller.editors[editing].finish_edit(True)
            block_id = controller.block_at(point)

        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and self._space_held
        ):
            self._start_pan(position, event.button())
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return

        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self._origin = position
        self._moved = False
        self._gesture_button = event.button()
        additive = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        table = controller.table_item(block_id)
        cell = table.cell_at(point) if table is not None else None
        if additive and cell is not None:
            controller.set_selection({block_id})
            self._gesture = "cells"
            self._cell_drag = table, cell, table.selected_cells.copy()
            self._select_cells(point)
            event.accept()
            return
        self._clear_cells()
        self._resize = None if additive else self._picture_handle_at(position)
        self._frame_drag = None if additive or self._resize else self._frame_grip_at(position)
        if self._frame_drag:
            controller.set_selection({self._frame_drag.block_id})
            self._gesture = "resize"
        elif self._resize:
            self._gesture = "resize"
        elif block_id is None:
            self._gesture = "select"
            self._initial_selection = controller.selection.copy() if additive else set()
            controller.set_selection(self._initial_selection)
        elif additive:
            controller.set_selection(controller.selection ^ {block_id})
            self._gesture = None
        else:
            if block_id not in controller.selection:
                controller.set_selection({block_id})
            self._gesture = "move"
        event.accept()

    def _clear_cells(self):
        for block_id in self.controller.selection:
            table = self.controller.table_item(block_id)
            if table is not None and table.selected_cells:
                table.select_cells(set())

    def _select_cells(self, point):
        table, first, previous = self._cell_drag
        last = table.cell_at(point)
        if last is None:
            return
        if first == last:
            table.select_cells(previous ^ {first})
            return
        top, bottom = sorted((first[0], last[0]))
        left, right = sorted((first[1], last[1]))
        table.select_cells(previous | {(r, c) for r in range(top, bottom + 1) for c in range(left, right + 1)})

    def _start_pan(self, position: QPoint, buttons: Qt.MouseButton) -> None:
        self._gesture = "pan"
        self._gesture_button = buttons
        self._last_pan = position
        self.viewport().setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event) -> None:
        position = event.position().toPoint()
        if self._gesture == "pan":
            self._pan(position)
        elif self._gesture == "checkbox":
            if (position - self._origin).manhattanLength() >= QApplication.startDragDistance():
                self._moved = True
        elif self._gesture == "cells":
            self._select_cells(self.mapToScene(position))
        elif self._frame_drag:
            if position != self._origin:
                self._moved = True
            if self._moved:
                delta = self.mapToScene(position) - self.mapToScene(self._origin)
                self.controller.preview_frame(self._frame_drag, delta)
                self.viewport().update()
        elif self._resize:
            if (position - self._origin).manhattanLength() >= QApplication.startDragDistance():
                self._moved = True
            if self._moved:
                self.controller.preview_picture_size(self._resize[0], self._picture_size_at(position))
                self.viewport().update()
        elif self._gesture in ("select", "move"):
            picture = self.controller.selected_picture() if self._gesture == "move" else None
            threshold = 1 if picture is not None else QApplication.startDragDistance()
            if (position - self._origin).manhattanLength() >= threshold:
                self._moved = True
            if self._moved and self._gesture == "select":
                self._rubber_band.setGeometry(QRect(self._origin, position).normalized())
                self._rubber_band.show()
                hits = self.controller.select_rect(self._selection_rect(position))
                self.controller.set_selection(self._initial_selection | hits)
            elif self._moved:
                delta = self.mapToScene(position) - self.mapToScene(self._origin)
                frame = picture or self._frame_handles()[0]
                if frame is None:
                    self.controller.preview_move(delta)
                else:
                    previous = self._block_region(frame)
                    self.controller.preview_move(delta)
                    # Paint the block and handles together before processing the next move.
                    self.viewport().repaint(previous | self._block_region(frame))
        else:
            handle = self._picture_handle_at(position)
            grip = None if handle else self._frame_grip_at(position)
            if handle:
                self.viewport().setCursor(Qt.CursorShape.SizeFDiagCursor if handle[1] % 2 == 0
                                          else Qt.CursorShape.SizeBDiagCursor)
            elif grip:
                self.viewport().setCursor(grip.cursor)
            else:
                self.viewport().unsetCursor()
            super().mouseMoveEvent(event)
            return
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if self._suppress_context and event.button() & PAN_BUTTONS:
            if self._gesture == "pan":
                self._pan(event.position().toPoint())
                self._reset_gesture()
            event.accept()
            return
        if self._gesture is None:
            super().mouseReleaseEvent(event)
            return
        if event.button() != self._gesture_button:
            return
        position = event.position().toPoint()
        if self._gesture == "pan":
            self._pan(position)
        elif self._gesture == "cells":
            self._select_cells(self.mapToScene(position))
        elif self._frame_drag and (self._moved or position != self._origin):
            grip, self._frame_drag = self._frame_drag, None
            self.controller.commit_frame(grip, self.mapToScene(position) - self.mapToScene(self._origin))
        elif self._resize and self._moved:
            block_id = self._resize[0]
            rect = self._picture_size_at(position)
            self._resize = None
            self.controller.commit_picture_size(block_id, rect)
        elif self._moved and self._gesture == "move":
            delta = self.mapToScene(position) - self.mapToScene(self._origin)
            self.controller.move_selection(delta, self.mapToScene(position))
        elif self._gesture in ("move", "checkbox"):
            if not self._moved:
                self.controller.click_checkbox(self.mapToScene(self._origin), self.mapToScene(position))
        elif self._moved:
            hits = self.controller.select_rect(self._selection_rect(position))
            self.controller.set_selection(self._initial_selection | hits)
        self._reset_gesture()
        event.accept()

    def _reset_gesture(self) -> None:
        self._cell_drag = None
        if self._frame_drag:
            if self._moved:
                self.controller.preview_frame(self._frame_drag, QPointF())
            self._frame_drag = None
        if self._resize:
            self.controller.preview_picture_size(self._resize[0], None)
            self._resize = None
        self._gesture = None
        self._gesture_button = Qt.MouseButton.NoButton
        self._rubber_band.hide()
        self.viewport().unsetCursor()
        self.viewport().update()

    def mouseDoubleClickEvent(self, event) -> None:
        if (
            event.button() != Qt.MouseButton.LeftButton
            or self._gesture == "pan"
            or self.controller.editing is not None
        ):
            super().mouseDoubleClickEvent(event)
            return
        self._reset_gesture()
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        point = self.mapToScene(event.position().toPoint())
        block_id = self.controller.block_at(point)
        if block_id is None:
            block_id = self.controller.add_text(self._free_position(point), adaptive=True, provisional=True)
        elif self.controller.document.blocks[block_id].kind == "table":
            cell = self.controller.table_item(block_id).cell_at(point)
            if cell is not None:
                self._clear_cells()
                self.controller.begin_cell(block_id, cell)
            event.accept()
            return
        self.controller.begin_text(block_id)
        event.accept()

    def edit_table(self, block_id=None) -> None:
        controller = self.controller
        controller.commit_edit()
        rows = (("", ""), ("", "")) if block_id is None else controller.document.blocks[block_id].table_rows
        if block_id is not None:
            controller.set_selection({block_id})
        anchor = self.insertion_point()
        editor = TableEditor(rows, self, creating=block_id is None)
        if block_id is not None:
            editor.track_structure(controller.document.blocks[block_id])
        if editor.exec():
            if block_id is None:
                controller.add_table(anchor, editor.rows())
            else:
                self._clear_cells()
                controller.update_table(block_id, editor.rows(), editor.styles(), editor.dimensions_after_edit())

    def _show_cell_menu(self, block_id, cell, position):
        controller = self.controller
        controller.commit_edit()
        controller.set_selection({block_id})
        table = controller.table_item(block_id)
        if cell not in table.selected_cells:
            table.select_cells({cell})
        cells = frozenset(table.selected_cells)
        style = table.styles.get(cell, CellStyle(*cell))

        def choose_font():
            accepted, font = QFontDialog.getFont(cell_font(style), self, "字体和字号")
            if accepted:
                if not 0 < font.pointSizeF() <= 512:
                    QMessageBox.warning(self, "无效字号", "字号应大于 0 且不超过 512 磅。")
                    return
                controller.style_cells(block_id, cells, family=font.family(), size=font.pointSizeF(),
                                       bold=font.bold(), italic=font.italic(), underline=font.underline())

        def choose_color():
            color = QColorDialog.getColor(QColor(style.color or "#20242b"), self, "文字颜色")
            if color.isValid():
                controller.style_cells(block_id, cells, color=color.name())

        menu = self._cell_menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.addAction("字体和字号…", choose_font)
        menu.addAction("文字颜色…", choose_color)
        for label, name in (("加粗", "bold"), ("斜体", "italic"), ("下划线", "underline")):
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(all(getattr(table.styles.get(key), name, False) for key in cells))
            action.triggered.connect(lambda checked, key=name: controller.style_cells(block_id, cells, **{key: checked}))
        menu.addSeparator()
        menu.addAction("置于文字底部", lambda: controller.place_table_behind_text(block_id))
        menu.addAction("编辑表格结构…", lambda: self.edit_table(block_id))
        menu.popup(position)

    def viewportEvent(self, event) -> bool:
        if event.type() == QEvent.Type.ContextMenu and self._show_context(event):
            return True
        return super().viewportEvent(event)

    def contextMenuEvent(self, event) -> None:
        if not self._show_context(event):
            super().contextMenuEvent(event)

    def _show_context(self, event) -> bool:
        if self._suppress_context and event.reason() == event.Reason.Mouse:
            event.accept()
            return True
        block_id = (self.controller.editing if event.reason() == event.Reason.Keyboard
                    else self.controller.block_at(self.mapToScene(event.pos())))
        if block_id is None and event.reason() == event.Reason.Keyboard:
            blocks = self.controller.selected_text_blocks()
            if blocks:
                block_id = blocks[0].id
        table = self.controller.table_item(block_id)
        if table is not None:
            cell = (table.editing_cell if event.reason() == event.Reason.Keyboard else
                    table.cell_at(self.mapToScene(event.pos())))
            if cell is not None:
                self._show_cell_menu(block_id, cell, event.globalPos())
                event.accept()
                return True
        if block_id is not None and self.controller.document.blocks[block_id].kind == "text":
            if len(self.controller.selection) > 1 and block_id in self.controller.selection:
                self.text_context.emit(event.globalPos())
                event.accept()
                return True
            self.controller.begin_text(block_id)
            editor = self.controller.editors[block_id]
            cursor = editor.textCursor()
            if not cursor.hasSelection() and event.reason() == event.Reason.Mouse:
                point = editor.mapFromScene(self.mapToScene(event.pos()))
                position = editor.document().documentLayout().hitTest(point, Qt.HitTestAccuracy.FuzzyHit)
                cursor.setPosition(max(0, position))
                editor.setTextCursor(cursor)
            self.text_context.emit(event.globalPos())
            event.accept()
            return True
        if block_id is not None and self.controller.document.blocks[block_id].image is not None:
            self.image_context.emit(block_id, event.globalPos())
            event.accept()
            return True
        return False

    def wheelEvent(self, event) -> None:
        if not event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            super().wheelEvent(event)
            return
        if self._gesture is None:
            position = event.position().toPoint()
            anchor = self.mapToScene(position)
            scale = self.transform().m11()
            target = min(4.0, max(0.1, scale * 1.15 ** (event.angleDelta().y() / 120)))
            self.scale(target / scale, target / scale)
            visible = self.mapToScene(self.viewport().rect()).boundingRect()
            self._grow_to(visible.translated(anchor - self.mapToScene(position)))
            offset = (self.mapToScene(position) - anchor) * target
            horizontal = self.horizontalScrollBar()
            vertical = self.verticalScrollBar()
            horizontal.setValue(horizontal.value() - round(offset.x()))
            vertical.setValue(vertical.value() - round(offset.y()))
        event.accept()

    def keyPressEvent(self, event) -> None:
        if (self._resize or self._frame_drag) and event.key() != Qt.Key.Key_Escape:
            event.accept()
            return
        if self.controller.editing is not None:
            editor = self.controller.editors[self.controller.editing]
            enter_cell = (self.controller.table_item(self.controller.editing) is not None
                          and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                          and not event.modifiers())
            if enter_cell or event.key() == Qt.Key.Key_Escape or matches(self, "text.commit", event):
                editor.finish_edit(event.key() != Qt.Key.Key_Escape)
            elif matches(self, "canvas.undo", event):
                self.controller.undo()
            elif matches(self, "canvas.redo", event):
                self.controller.redo()
            elif matches(self, "canvas.copy", event):
                editor.copy_selection()
            elif matches(self, "canvas.paste", event):
                editor.paste_selection()
            else:
                # Keep Qt's native editing shortcuts, except for the Dnotes commit command.
                if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    event.accept()
                    return
                super().keyPressEvent(event)
                return
            event.accept()
        elif matches(self, "canvas.pan", event):
            self._space_held = True
            self._pan_key = event.key()
            event.accept()
        elif event.key() == Qt.Key.Key_Escape:
            if self._gesture == "move":
                self.controller.preview_move(QPointF())
            self.controller.set_selection(set())
            self._reset_gesture()
            event.accept()
        elif matches(self, "canvas.paste", event):
            self._paste()
            event.accept()
        elif matches(self, "canvas.copy", event):
            self._copy_textual_block()
            event.accept()
        elif matches(self, "canvas.undo", event):
            self.controller.undo()
            event.accept()
        elif matches(self, "canvas.redo", event):
            self.controller.redo()
            event.accept()
        elif matches(self, "canvas.delete", event):
            self.controller.remove_selection()
            event.accept()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event) -> None:
        self._space_held = False
        if self._gesture == "move":
            self.controller.preview_move(QPointF())
        self._reset_gesture()
        super().focusOutEvent(event)

    def keyReleaseEvent(self, event) -> None:
        if event.key() == self._pan_key and self._space_held:
            if not event.isAutoRepeat():
                self._space_held = False
                self._pan_key = None
            event.accept()
        else:
            super().keyReleaseEvent(event)

    def insertion_point(self) -> QPointF:
        position = self.viewport().mapFromGlobal(self.cursor().pos())
        if not self.viewport().rect().contains(position):
            position = self.viewport().rect().center()
        return self._free_position(self.mapToScene(position))

    def _free_position(self, scene_point: QPointF) -> QPointF:
        if self._layout == "auto":
            center = self.mapToScene(self.viewport().rect().center())
            return self._free_center + (scene_point - center)
        return scene_point

    def _paste(self) -> None:
        data = QApplication.clipboard().mimeData()
        if data is None:
            return
        position = self.insertion_point()
        try:
            if data.hasImage():
                self.controller.add_image(position, QApplication.clipboard().image())
            elif data.hasText() and "\t" in data.text():
                self.controller.add_table(position, parse_tsv(data.text()))
            elif data.hasHtml():
                self.controller.add_text(position, data.text(), rich_html=data.html(), adaptive=True)
            elif data.hasText() and data.text():
                self.controller.add_text(position, data.text(), adaptive=True)
        except ValueError as error:
            QMessageBox.warning(self, "无法粘贴", str(error))

    def _copy_textual_block(self) -> None:
        if len(self.controller.selection) != 1:
            return
        block = self.controller.document.blocks[next(iter(self.controller.selection))]
        if block.table_rows is not None:
            QApplication.clipboard().setText(to_tsv(block.table_rows))
        elif block.image is None:
            QApplication.clipboard().setText(block.text)
