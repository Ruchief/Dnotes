"""Apply canvas interactions to the model and project changes into the scene."""

import math
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from PySide6.QtCore import QBuffer, QIODevice, QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFontMetricsF, QImage, QPen, QPixmap, QTextCursor, QTransform, QUndoStack
from PySide6.QtWidgets import QGraphicsPixmapItem, QGraphicsRectItem, QGraphicsScene

from dnotes.blocks.lists import checkbox_at, toggle_marker
from dnotes.blocks.table import CellEditor, TableItem, cell_font, row_heights
from dnotes.blocks.text import TextEditor
from dnotes.canvas.commands import CanvasCommand
from dnotes.canvas.resize import FrameGrip, distribute, resize_table
from dnotes.canvas.selection import intersects_block
from dnotes.domain.document import CODE_LANGUAGES, Block, DocumentModel, DocumentState, NoteSnapshot
from dnotes.domain.layout import GRID_SIZE, auto_layout, snap_delta
from dnotes.domain.table import DEFAULT_COLUMN_WIDTH, MIN_COLUMN_WIDTH, Cell, CellStyle, rectangular_rows

TEXT_WIDTH = 240
TEXT_MIN_HEIGHT = 40
ADAPTIVE_TEXT_MAX_WIDTH = 320
IMAGE_SIZE = 320
CANVAS_LIMIT = 10_000_000
MAX_IMAGE_BYTES = 32 * 1024 * 1024


class CanvasController(QObject):
    draft_changed = Signal()
    image_created = Signal(object)
    selection_changed = Signal()

    def __init__(self, scene: QGraphicsScene, snapshot: NoteSnapshot | None = None) -> None:
        super().__init__(scene)
        self.scene = scene
        self.document = DocumentModel()
        self.history = QUndoStack(scene)
        self.history.setUndoLimit(100)
        self.items: dict[UUID, QGraphicsRectItem] = {}
        self.editors: dict[UUID, TextEditor] = {}
        self._images: dict[UUID, QGraphicsPixmapItem] = {}
        self._tables: dict[UUID, TableItem] = {}
        self._display: dict[UUID, Block] = {}
        self.selection: set[UUID] = set()
        self.editing: UUID | None = None
        self._checkpoint: Block | None = None
        self._before_new_text: DocumentState | None = None
        self._adjusting_text = False
        if snapshot is not None:
            self.document = DocumentModel.from_snapshot(snapshot)
            self._apply(self.document.state())
            self.document.revision = snapshot.revision

    def _project(self, block: Block) -> QGraphicsRectItem:
        item = self.scene.addRect(0, 0, block.width, block.height)
        item.setData(0, block.id)
        item.setPos(block.x, block.y)
        item.setBrush(QBrush(Qt.BrushStyle.NoBrush) if block.kind == "text" else QBrush(QColor("#ffffff")))
        item.setPen(self._selection_pen(False, block.kind))
        self.items[block.id] = item
        if block.kind == "table":
            self._tables[block.id] = TableItem(item)
        elif block.image is None:
            editor = TextEditor(
                block.text, lambda commit: self.finish_text(block.id, commit),
                rich_html=block.rich_html, code_language=block.code_language,
            )
            editor.setParentItem(item)
            editor.document().contentsChanged.connect(self._on_text_change)
            self.editors[block.id] = editor
        else:
            preview = self._image_preview(QImage.fromData(block.image))
            self._images[block.id] = QGraphicsPixmapItem(preview, item)
            self._images[block.id].setShapeMode(QGraphicsPixmapItem.ShapeMode.BoundingRectShape)
        return item

    def _apply(self, state: DocumentState) -> None:
        self.document.apply_state(state)
        self.selection.intersection_update(self.document.blocks)
        for block_id in self.items.keys() - self.document.blocks.keys():
            self.scene.removeItem(self.items.pop(block_id))
            self.editors.pop(block_id, None)
            self._images.pop(block_id, None)
            self._tables.pop(block_id, None)
        display = self.document.blocks.copy()
        if state.layout_mode == "auto":
            display = {
                p.block_id: replace(
                    self.document.blocks[p.block_id], x=p.x, y=p.y, width=p.width, height=p.height,
                )
                for p in self.document.auto_placements()
            }
        for z_index, block in enumerate(state.blocks):
            block_id = block.id
            shown = display[block_id]
            item = self.items.get(block_id)
            if item is None:
                item = self._project(block)
            if item.zValue() != z_index:
                item.setZValue(z_index)
            if self._display.get(block_id) == shown and item.pos() == QPointF(shown.x, shown.y):
                continue
            item.setRect(0, 0, shown.width, shown.height)
            item.setPos(shown.x, shown.y)
            editor = self.editors.get(block_id)
            if editor is not None:
                old = self._display.get(block_id)
                if old is not None and (old.text, old.rich_html) != (shown.text, shown.rich_html) and (
                    editor.toPlainText() != shown.text or editor.rich_fragment() != shown.rich_html
                ):
                    editor.load(shown.text, shown.rich_html)
                if editor.textWidth() != shown.width:
                    editor.setTextWidth(shown.width)
            elif block_id in self._tables:
                self._tables[block_id].set_cells(
                    shown.table_rows, shown.column_widths, shown.cell_styles, shown.row_min_heights,
                )
            else:
                picture = self._images[block_id]
                pixmap = picture.pixmap()
                if not pixmap.isNull():
                    picture.setTransform(QTransform.fromScale(
                        shown.width / pixmap.width(), shown.height / pixmap.height(),
                    ))
            self._grow_scene(item)
        self._display = display

    def _push(self, label: str, after: DocumentState) -> None:
        before = self.document.state()
        if before != after:
            self.history.push(CanvasCommand(label, before, after, self._apply))

    def _add(self, block: Block, *, provisional: bool = False) -> UUID:
        state = self.document.state()
        order = state.auto_order
        if order is not None:
            order += (block.id,)
        added = replace(state, blocks=state.blocks + (block,), auto_order=order)
        if provisional:
            self._before_new_text = state
            self._apply(added)
        else:
            self._push("添加内容块", added)
        self.set_selection({block.id})
        return block.id

    def commit_edit(self) -> None:
        if self.editing is not None:
            self.editors[self.editing].finish_edit(True)

    def _on_text_change(self) -> None:
        if self.editing is not None and not self._adjusting_text:
            block = self.document.blocks[self.editing]
            if block.adaptive_width or block.kind == "code":
                self._adjusting_text = True
                try:
                    editor = self.editors[block.id]
                    if block.kind == "code":
                        if not block.code_fixed_width:
                            self._fit_code(editor)
                        height = max(TEXT_MIN_HEIGHT, block.code_min_height, editor.boundingRect().height())
                    else:
                        self._fit_text(editor)
                        height = editor.boundingRect().height()
                    self.items[block.id].setRect(0, 0, editor.textWidth(), height)
                    if block.kind == "code" and self.document.layout_mode == "auto":
                        self._preview_auto(replace(block, width=editor.textWidth(), height=height))
                    self._grow_scene(self.items[block.id])
                finally:
                    self._adjusting_text = False
            self.draft_changed.emit()

    def _edited_block(self, block: Block, editor: TextEditor) -> Block:
        if block.kind == "table":
            r, c = self._tables[block.id].editing_cell
            rows = list(block.table_rows)
            row = rows[r]
            if row[c] == editor.toPlainText():
                return block
            rows[r] = row[:c] + (editor.toPlainText(),) + row[c + 1:]
            return self._table_with_rows(block, tuple(rows), block.cell_styles)
        if block.kind == "code":
            if editor.toPlainText() == block.text:
                return block
            return replace(block, text=editor.toPlainText(), width=editor.textWidth(),
                           height=max(TEXT_MIN_HEIGHT, block.code_min_height, editor.boundingRect().height()))
        height = editor.boundingRect().height()
        return replace(
            block, text=editor.toPlainText(), width=editor.textWidth() if block.adaptive_width else block.width,
            height=height if block.adaptive_width else max(TEXT_MIN_HEIGHT, height),
            rich_html=editor.rich_fragment(),
        )

    def snapshot(self, note_id: UUID, title: str, folder_id: UUID | None) -> NoteSnapshot:
        draft = None
        if self.editing is not None:
            draft = self._edited_block(self.document.blocks[self.editing], self.editors[self.editing])
            previous = self._checkpoint or self.document.blocks[self.editing]
            if draft != previous:
                self.document.revision += 1
                self._checkpoint = draft
        snapshot = replace(self.document.snapshot(note_id, title), folder_id=folder_id)
        if self._before_new_text is not None and draft is not None and not draft.text:
            before = self._before_new_text
            blocks = {block.id: block for block in before.blocks}
            placements = auto_layout(blocks, before.auto_order or (), self.document.auto_reference_width)
            return replace(snapshot, blocks=before.blocks, auto_placements=placements)
        if draft is None or draft == self.document.blocks[draft.id]:
            return snapshot
        blocks = {**self.document.blocks, draft.id: draft}
        placements = auto_layout(
            blocks, self.document.auto_order or (), self.document.auto_reference_width,
        )
        return replace(snapshot, blocks=tuple(blocks.values()), auto_placements=placements)

    def remove_selection(self) -> None:
        if self.editing is not None or not self.selection:
            return
        state = self.document.state()
        order = state.auto_order
        if order is not None:
            order = tuple(block_id for block_id in order if block_id not in self.selection)
        remaining = tuple(block for block in state.blocks if block.id not in self.selection)
        self._push("删除内容块", replace(state, blocks=remaining, auto_order=order))

    def switch_layout(self, mode: str) -> None:
        if mode not in ("free", "grid", "auto"):
            raise ValueError("Unknown layout mode")
        self.commit_edit()
        state = self.document.state()
        order = state.auto_order
        if mode == "auto" and order is None:
            order = tuple(
                block.id for block in sorted(state.blocks, key=lambda block: (block.y, block.x))
            )
        self._push("切换布局", replace(state, layout_mode=mode, auto_order=order))

    def undo(self) -> None:
        if self.editing is not None:
            self.editors[self.editing].document().undo()
        else:
            self.history.undo()

    def redo(self) -> None:
        if self.editing is not None:
            self.editors[self.editing].document().redo()
        else:
            self.history.redo()

    def _grow_scene(self, item: QGraphicsRectItem) -> None:
        self.scene.setSceneRect(
            self.scene.sceneRect().united(
                item.sceneBoundingRect().adjusted(-512, -512, 512, 512)
            ).intersected(QRectF(-CANVAS_LIMIT, -CANVAS_LIMIT, 2 * CANVAS_LIMIT, 2 * CANVAS_LIMIT))
        )

    @staticmethod
    def _clamp(point: QPointF, bounds: QRectF) -> QPointF:
        return QPointF(
            min(max(point.x(), -CANVAS_LIMIT - bounds.left()), CANVAS_LIMIT - bounds.right()),
            min(max(point.y(), -CANVAS_LIMIT - bounds.top()), CANVAS_LIMIT - bounds.bottom()),
        )

    def add_text(
        self, position: QPointF, text: str = "", *, rich_html: str | None = None,
        code_language: str | None = None, adaptive: bool = False, provisional: bool = False,
    ) -> UUID:
        if code_language is not None and code_language not in CODE_LANGUAGES:
            raise ValueError("不支持该代码高亮语言。")
        self.commit_edit()
        width = TEXT_WIDTH if code_language is None else 320
        editor = self._measure_text(text, width, rich_html, code_language)
        if code_language is not None:
            self._fit_code(editor)
        elif adaptive:
            self._fit_text(editor)
        width = editor.textWidth()
        height = editor.boundingRect().height() if adaptive else max(TEXT_MIN_HEIGHT, editor.boundingRect().height())
        position = self._clamp(position, QRectF(0, 0, width, height))
        return self._add(Block(
            uuid4(), position.x(), position.y(), width, height, text=editor.toPlainText(),
            rich_html=editor.rich_fragment(), code_language=code_language, adaptive_width=adaptive,
        ), provisional=provisional)

    @staticmethod
    def _fit_code(editor: TextEditor) -> None:
        # Measure unwrapped lines without cloning the document or changing its undo stack.
        editor.setTextWidth(-1)
        editor.setTextWidth(min(960, max(160, math.ceil(editor.document().idealWidth()) + 2)))

    @staticmethod
    def _fit_text(editor: TextEditor) -> None:
        document = editor.document()
        minimum = QFontMetricsF(editor.font()).horizontalAdvance("笔" * 4) + document.documentMargin() * 2
        if document.characterCount() > 1:
            natural = document.clone()
            natural.setTextWidth(-1)
            width = min(ADAPTIVE_TEXT_MAX_WIDTH, max(minimum, natural.idealWidth() + 2))
        else:
            width = minimum
        if width != editor.textWidth():
            editor.setTextWidth(width)

    def add_table(self, position: QPointF, rows) -> UUID:
        rows = rectangular_rows(rows)
        self.commit_edit()
        widths = (DEFAULT_COLUMN_WIDTH,) * len(rows[0])
        width, height = sum(widths), sum(row_heights(rows, widths))
        position = self._clamp(position, QRectF(0, 0, width, height))
        return self._add(Block(
            uuid4(), position.x(), position.y(), width, height, table_rows=rows, column_widths=widths,
        ))

    def _table_with_rows(self, block, rows, styles) -> Block:
        count = len(rows[0])
        widths = block.column_widths[:count] + (DEFAULT_COLUMN_WIDTH,) * max(0, count - len(block.column_widths))
        minima = block.row_min_heights
        if minima:
            minima = minima[:len(rows)] + (0,) * max(0, len(rows) - len(minima))
        width, height = sum(widths), sum(row_heights(rows, widths, styles, minima))
        point = self._clamp(QPointF(block.x, block.y), QRectF(0, 0, width, height))
        return replace(block, table_rows=rows, column_widths=widths, cell_styles=styles, row_min_heights=minima,
                       x=point.x(), y=point.y(), width=width, height=height)

    def update_table(self, block_id: UUID, rows, styles=None, dimensions=None) -> None:
        self.commit_edit()
        block = self.document.blocks[block_id]
        if dimensions is not None:
            block = replace(block, column_widths=dimensions[0], row_min_heights=dimensions[1])
        rows = rectangular_rows(rows)
        if styles is None:
            styles = tuple(s for s in block.cell_styles if s.row < len(rows) and s.column < len(rows[0]))
        self._update_block("编辑表格", self._table_with_rows(block, rows, styles))

    def table_item(self, block_id) -> TableItem | None:
        return self._tables.get(block_id)

    def begin_cell(self, block_id: UUID, cell: Cell) -> None:
        self.commit_edit()
        self.set_selection({block_id})
        table = self._tables[block_id]
        r, c = cell
        value = self.document.blocks[block_id].table_rows[r][c]
        editor = CellEditor(value, lambda commit: self.finish_text(block_id, commit), code_language="plain")
        editor.setParentItem(table)
        style = table.styles.get(cell)
        editor.setFont(cell_font(style))
        editor.setDefaultTextColor(QColor(style.color if style and style.color else "#20242b"))
        rect = table.cell_rect(cell).adjusted(2, 2, -2, -2)
        editor.setPos(rect.topLeft())
        editor.setTextWidth(rect.width())
        editor.document().contentsChanged.connect(self._on_text_change)
        self.editors[block_id] = editor
        self.editing = block_id
        table.editing_cell = cell
        self.selection_changed.emit()
        table.update()
        editor.begin()
        cursor = editor.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        editor.setTextCursor(cursor)

    def style_cells(self, block_id: UUID, cells, **changes) -> None:
        self.commit_edit()
        block = self.document.blocks[block_id]
        styles = {s.cell: s for s in block.cell_styles}
        for cell in sorted(cells):
            default = CellStyle(*cell)
            updated = replace(styles.get(cell, default), **changes)
            if updated == default:
                styles.pop(cell, None)
            else:
                styles[cell] = updated
        target = self._table_with_rows(block, block.table_rows, tuple(styles.values()))
        self._update_block("设置单元格文字样式", target)

    def place_table_behind_text(self, block_id: UUID) -> None:
        self.commit_edit()
        state = self.document.state()
        table = self.document.blocks[block_id]
        blocks = list(state.blocks)
        first = next((i for i, b in enumerate(blocks) if b.kind == "text"), len(blocks))
        if table.kind == "table" and blocks.index(table) > first:
            blocks.remove(table)
            blocks.insert(first, table)
            self._push("表格置于文字底部", replace(state, blocks=tuple(blocks)))

    def click_checkbox(self, start: QPointF, end: QPointF) -> None:
        block_id = self.block_at(start)
        if block_id is None or self.document.blocks[block_id].kind != "text":
            return
        editor = self.editors[block_id]
        row = checkbox_at(editor.document(), editor.mapFromScene(start))
        if row is None or row != checkbox_at(editor.document(), editor.mapFromScene(end)):
            return
        if self.editing == block_id:
            toggle_marker(row)
            return
        block = self.document.blocks[block_id]
        draft = self._measure_text(block.text, block.width, block.rich_html, None)
        toggle_marker(draft.document().findBlockByNumber(row.blockNumber()))
        self._update_block("切换勾选框", replace(block, rich_html=draft.rich_fragment()))

    def selected_text_blocks(self) -> tuple[Block, ...]:
        return tuple(block for block in self.document.blocks.values()
                     if block.id in self.selection and block.kind == "text")

    def format_blocks(self, blocks: tuple[Block, ...], operation) -> None:
        updated = {}
        for block in blocks:
            editor = self._measure_text(block.text, block.width, block.rich_html, None)
            cursor = editor.textCursor()
            cursor.select(QTextCursor.SelectionType.Document)
            editor.setTextCursor(cursor)
            operation(editor)
            if block.adaptive_width:
                self._fit_text(editor)
            updated[block.id] = self._edited_block(block, editor)
        state = self.document.state()
        after = tuple(updated.get(block.id, block) for block in state.blocks)
        self._push("设置文字格式", replace(state, blocks=after))

    def text_editor_for_formatting(self) -> TextEditor | None:
        if self.editing is not None:
            editor = self.editors[self.editing]
            return editor if editor.code_language is None else None
        if len(self.selection) != 1:
            return None
        block_id = next(iter(self.selection))
        if self.document.blocks[block_id].kind != "text":
            return None
        self.begin_text(block_id)
        return self.editors[block_id]

    @staticmethod
    def _measure_text(
        text: str, width: float, rich_html: str | None, code_language: str | None,
    ) -> TextEditor:
        editor = TextEditor(text, lambda _: None, rich_html=rich_html, code_language=code_language)
        editor.setTextWidth(width)
        return editor

    def resize_selection(self, width: float) -> None:
        self.commit_edit()
        if len(self.selection) != 1 or not math.isfinite(width) or not 0 < width <= CANVAS_LIMIT:
            return
        block = self.document.blocks[next(iter(self.selection))]
        widths = block.column_widths
        if block.kind == "table":
            widths = distribute(widths, (MIN_COLUMN_WIDTH,) * len(widths), width)
            width = sum(widths)
            height = sum(row_heights(block.table_rows, widths, block.cell_styles, block.row_min_heights))
        elif block.image is None:
            editor = self._measure_text(block.text, width, block.rich_html, block.code_language)
            height = max(TEXT_MIN_HEIGHT, block.code_min_height, editor.boundingRect().height())
        else:
            source_width, source_height = block.image_size or (block.width, block.height)
            height = width * source_height / source_width
        if height > CANVAS_LIMIT:
            return
        position = self._clamp(QPointF(block.x, block.y), QRectF(0, 0, width, height))
        self._update_block(
            "调整内容块大小", replace(
                block, x=position.x(), y=position.y(), width=width, height=height, column_widths=widths,
                adaptive_width=False, code_fixed_width=block.kind == "code",
            ),
        )

    def _update_block(self, label: str, updated: Block) -> None:
        state = self.document.state()
        blocks = tuple(updated if block.id == updated.id else block for block in state.blocks)
        self._push(label, replace(state, blocks=blocks))

    def _preview_auto(self, target: Block) -> None:
        blocks = {**self.document.blocks, target.id: target}
        for p in auto_layout(blocks, self.document.auto_order or (), self.document.auto_reference_width):
            self.items[p.block_id].setPos(p.x, p.y)

    def _show_frame(self, block: Block, heights=None) -> None:
        item = self.items[block.id]
        item.setRect(0, 0, block.width, block.height)
        if block.kind == "table":
            self._tables[block.id].set_cells(block.table_rows, block.column_widths, block.cell_styles,
                                             block.row_min_heights, measured=heights)
        else:
            self.editors[block.id].setTextWidth(block.width)
        if self.document.layout_mode == "auto":
            self._preview_auto(block)
        else:
            item.setPos(block.x, block.y)

    def preview_frame(self, grip: FrameGrip, delta: QPointF) -> Block:
        block = self.document.blocks[grip.block_id]
        if delta.isNull():
            self._show_frame(block, grip.heights)
            return block
        heights = None
        if block.kind == "table":
            target, heights = resize_table(block, grip, delta)
        else:
            width, height = grip.dimensions(block, delta)
            fixed = block.code_fixed_width or width != block.width
            width = max(48, width)
            editor = self.editors[block.id]
            editor.setTextWidth(width)
            natural = max(TEXT_MIN_HEIGHT, editor.boundingRect().height())
            minimum = block.code_min_height
            if height != block.height:
                minimum = height if height > natural else 0
            target = replace(block, width=width, height=max(natural, minimum),
                             code_fixed_width=fixed, code_min_height=minimum)
        if self.document.layout_mode != "auto":
            x = block.x + (block.width - target.width if "left" in grip.edge else 0)
            y = block.y + (block.height - target.height if "top" in grip.edge else 0)
            target = replace(target, x=x, y=y)
        if (target.width > CANVAS_LIMIT or target.height > CANVAS_LIMIT
                or target.x < -CANVAS_LIMIT or target.y < -CANVAS_LIMIT
                or target.x + target.width > CANVAS_LIMIT or target.y + target.height > CANVAS_LIMIT):
            self._show_frame(block, grip.heights)
            return block
        self._show_frame(target, heights)
        return target

    def commit_frame(self, grip: FrameGrip, delta: QPointF) -> None:
        target = self.preview_frame(grip, delta)
        label = {"column": "调整列宽", "row": "调整行高"}.get(grip.edge, "调整内容块大小")
        self._update_block(label, target)

    def import_image(self, position: QPointF, path: str) -> None:
        with Path(path).open("rb") as source:
            data = source.read(MAX_IMAGE_BYTES + 1)
        if len(data) > MAX_IMAGE_BYTES:
            raise ValueError("图片文件超过 32 MiB。")
        image = QImage.fromData(data)
        self.add_image(position, image, data)

    def add_image(self, position: QPointF, image: QImage, original: bytes | None = None) -> UUID:
        if image.isNull():
            raise ValueError("无法读取此图片。")
        if original is None:
            buffer = QBuffer()
            buffer.open(QIODevice.OpenModeFlag.WriteOnly)
            if not image.save(buffer, "PNG"):
                raise ValueError("无法保存剪贴板图片。")
            original = bytes(buffer.data())
        self.commit_edit()
        preview = self._image_preview(image)
        width, height = preview.width(), preview.height()
        position = self._clamp(position, QRectF(0, 0, width, height))
        block = Block(
            uuid4(), position.x(), position.y(), width, height,
            image=original, image_size=(image.width(), image.height()),
        )
        block_id = self._add(block)
        self.image_created.emit(block_id)
        return block_id

    @staticmethod
    def _image_preview(image: QImage) -> QPixmap:
        preview = QImage(image)
        preview.setDevicePixelRatio(1)
        if max(preview.width(), preview.height()) > IMAGE_SIZE:
            ratio = IMAGE_SIZE / max(preview.width(), preview.height())
            preview = preview.scaled(
                max(1, round(preview.width() * ratio)),
                max(1, round(preview.height() * ratio)),
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        return QPixmap.fromImage(preview)

    def begin_text(self, block_id: UUID) -> None:
        editor = self.editors.get(block_id)
        if editor is not None and self.editing != block_id:
            if self.editing is not None:
                self.editors[self.editing].finish_edit(True)
            self.set_selection({block_id})
            self.editing = block_id
            self.selection_changed.emit()
            editor.begin()

    def finish_text(self, block_id: UUID, commit: bool) -> None:
        self.editing = None
        self.selection_changed.emit()
        editor = self.editors[block_id]
        block = self.document.blocks[block_id]
        target = self._edited_block(block, editor) if commit else block
        checkpoint = self._checkpoint
        self._checkpoint = None
        if self._before_new_text is not None:
            before, self._before_new_text = self._before_new_text, None
            if not target.text:
                self._apply(before)
                if checkpoint is not None and checkpoint.text:
                    self.draft_changed.emit()
                return
            after = replace(self.document.state(), blocks=before.blocks + (target,))
            self.history.push(CanvasCommand("添加文字块", before, after, self._apply))
            editor.document().clearUndoRedoStacks()
            return
        if block.kind == "table":
            table = self._tables[block_id]
            table.editing_cell = None
            self.editors.pop(block_id)
            editor.hide()
            editor.deleteLater()
            table.update()
            self._update_block("编辑单元格", target)
        elif commit:
            self._update_block("编辑文字", target)
        else:
            editor.load(block.text, block.rich_html)
        if target == block and (block.adaptive_width or block.kind == "code"):
            shown = self._display[block_id]
            editor.setTextWidth(shown.width)
            self.items[block_id].setRect(0, 0, shown.width, shown.height)
            if block.kind == "code" and self.document.layout_mode == "auto":
                self._preview_auto(block)
        if target == block and checkpoint is not None and checkpoint != block:
            self.document.revision += 1
            self.draft_changed.emit()
        editor.document().clearUndoRedoStacks()

    def block_at(self, point: QPointF) -> UUID | None:
        for item in self.scene.items(point):
            block_id = item.data(0)
            if block_id in self.items:
                if self.items[block_id].mapRectToScene(self.items[block_id].rect()).contains(point):
                    return block_id
        return None

    def select_rect(self, rect: QRectF) -> set[UUID]:
        return {
            block_id for block_id, item in self.items.items()
            if item.isVisible() and intersects_block(rect, self._display[block_id])
        }

    @staticmethod
    def _selection_pen(selected: bool, kind: str) -> QPen:
        if not selected and kind == "text":
            return QPen(Qt.PenStyle.NoPen)
        pen = QPen(QColor("#2563eb" if selected else "#aeb6c3"))
        pen.setCosmetic(True)
        pen.setWidth(2 if selected else 1)
        return pen

    def set_selection(self, selection: set[UUID]) -> None:
        changed = self.selection != selection
        for block_id in self.selection ^ selection:
            if block_id in self._tables:
                self._tables[block_id].select_cells(set())
            self.items[block_id].setPen(self._selection_pen(
                block_id in selection, self.document.blocks[block_id].kind,
            ))
        self.selection = selection
        if changed:
            self.selection_changed.emit()

    def selected_picture(self) -> UUID | None:
        if len(self.selection) == 1:
            block_id = next(iter(self.selection))
            if block_id in self._images and self.items[block_id].isVisible():
                return block_id
        return None

    def preview_picture_size(self, block_id: UUID, rect: QRectF | None) -> None:
        shown = self._display[block_id]
        if rect is None:
            rect = QRectF(shown.x, shown.y, shown.width, shown.height)
        item = self.items[block_id]
        item.setPos(rect.topLeft())
        item.setRect(0, 0, rect.width(), rect.height())
        picture = self._images[block_id]
        pixmap = picture.pixmap()
        if not pixmap.isNull():
            picture.setTransform(QTransform.fromScale(rect.width() / pixmap.width(), rect.height() / pixmap.height()))

    def commit_picture_size(self, block_id: UUID, rect: QRectF) -> None:
        block = self.document.blocks[block_id]
        auto = self.document.layout_mode == "auto"
        width, height = (rect.width(), rect.height())
        x, y = (block.x, block.y) if auto else (rect.x(), rect.y())
        self.preview_picture_size(block_id, None)
        self._update_block("调整图片大小", replace(block, x=x, y=y, width=width, height=height))

    def preview_move(self, delta: QPointF) -> QPointF:
        if not self.selection:
            return QPointF()
        bounds = QRectF()
        for block_id in self.selection:
            block = self._display[block_id]
            bounds = bounds.united(QRectF(block.x, block.y, block.width, block.height))
        if self.document.layout_mode == "grid" and not delta.isNull():
            delta = QPointF(
                self._snap_axis(bounds.left(), bounds.width(), delta.x()),
                self._snap_axis(bounds.top(), bounds.height(), delta.y()),
            )
        else:
            delta = self._clamp(delta, bounds)
        for block_id in self.selection:
            block = self._display[block_id]
            self.items[block_id].setPos(block.x + delta.x(), block.y + delta.y())
        return delta

    @staticmethod
    def _snap_axis(anchor: float, extent: float, delta: float) -> float:
        largest_anchor = math.floor((CANVAS_LIMIT - extent) / GRID_SIZE) * GRID_SIZE
        return max(-CANVAS_LIMIT - anchor, min(snap_delta(anchor, delta), largest_anchor - anchor))

    def move_selection(self, delta: QPointF, drop: QPointF | None = None) -> None:
        if self.document.layout_mode == "auto":
            self.preview_move(QPointF())
            if drop is not None and not delta.isNull():
                self._reorder_auto(drop)
            return
        delta = self.preview_move(delta)
        state = self.document.state()
        moved = tuple(
            replace(block, x=block.x + delta.x(), y=block.y + delta.y())
            if block.id in self.selection else block
            for block in state.blocks
        )
        self._push("移动内容块", replace(state, blocks=moved))

    def _reorder_auto(self, drop: QPointF) -> None:
        state = self.document.state()
        order = state.auto_order or ()
        selected = tuple(block_id for block_id in order if block_id in self.selection)
        remaining = [block_id for block_id in order if block_id not in self.selection]
        if not remaining or not selected:
            return
        if any(
            QRectF(block.x, block.y, block.width, block.height).contains(drop)
            for block in (self._display[block_id] for block_id in selected)
        ):
            return

        def distance(block_id: UUID) -> float:
            block = self._display[block_id]
            dx = drop.x() - (block.x + block.width / 2)
            dy = drop.y() - (block.y + block.height / 2)
            return dx * dx + dy * dy

        target = min(remaining, key=distance)
        block = self._display[target]
        after = drop.y() > block.y + block.height or (
            drop.y() >= block.y and drop.x() >= block.x + block.width / 2
        )
        index = remaining.index(target) + int(after)
        remaining[index:index] = selected
        self._push("调整自动排版顺序", replace(state, auto_order=tuple(remaining)))
