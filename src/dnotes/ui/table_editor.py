"""Modal cell editor. Canvas tables themselves contain no QWidget cells."""

from dataclasses import replace

from PySide6.QtCore import QPersistentModelIndex
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from dnotes.domain.table import DEFAULT_COLUMN_WIDTH, MAX_COLUMNS, MAX_ROWS, parse_dimensions, parse_tsv, to_tsv


class _CellGrid(QTableWidget):
    def __init__(self, rows, parent=None) -> None:
        super().__init__(len(rows), len(rows[0]), parent)
        for r, row in enumerate(rows):
            for c, cell in enumerate(row):
                if cell:
                    self.setItem(r, c, QTableWidgetItem(cell))
        self.setCurrentCell(0, 0)

    def value(self, row: int, col: int) -> str:
        item = self.item(row, col)
        return item.text() if item else ""

    def keyPressEvent(self, event) -> None:
        if event.matches(QKeySequence.StandardKey.Paste):
            try:
                self.paste(QApplication.clipboard().text())
            except ValueError as error:
                QMessageBox.warning(self, "无法粘贴", str(error))
            event.accept()
        elif event.matches(QKeySequence.StandardKey.Copy):
            selection = self.selectedRanges()
            if selection:
                area = selection[0]
                rows = tuple(
                    tuple(self.value(r, c) for c in range(area.leftColumn(), area.rightColumn() + 1))
                    for r in range(area.topRow(), area.bottomRow() + 1)
                )
                QApplication.clipboard().setText(to_tsv(rows))
            event.accept()
        else:
            super().keyPressEvent(event)

    def paste(self, text: str) -> None:
        if not text:
            return
        # A single-cell paste may contain tabs/newlines quoted by Excel.
        rows = parse_tsv(text) if "\t" in text or "\n" in text or "\r" in text else ((text,),)
        row = max(0, self.currentRow())
        col = max(0, self.currentColumn())
        row_count = max(self.rowCount(), row + len(rows))
        column_count = max(self.columnCount(), col + len(rows[0]))
        if row_count > MAX_ROWS or column_count > MAX_COLUMNS:
            raise ValueError("粘贴范围超出表格大小上限。")
        self.setRowCount(row_count)
        self.setColumnCount(column_count)
        for r, values in enumerate(rows, row):
            for c, value in enumerate(values, col):
                self.setItem(r, c, QTableWidgetItem(value))


class TableEditor(QDialog):
    def __init__(self, rows, parent=None, *, creating=False) -> None:
        super().__init__(parent)
        self.setWindowTitle("插入表格" if creating else "编辑表格")
        self.resize(660, 400)
        self.grid = _CellGrid(rows, self)
        self._styles = []
        self._widths = []
        self._minima = []
        self.dimensions = None
        buttons = QHBoxLayout()
        for label, callback in (
            ("添加行", self._add_row), ("删除行", self._delete_row),
            ("添加列", self._add_column), ("删除列", self._delete_column),
        ):
            button = QPushButton(label)
            button.setAutoDefault(False)
            button.clicked.connect(callback)
            buttons.addWidget(button)
        buttons.addStretch()
        confirm = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        confirm.accepted.connect(self.accept)
        confirm.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        if creating:
            sizes = QHBoxLayout()
            sizes.addWidget(QLabel("行数 × 列数"))
            self.dimensions = QLineEdit()
            self.dimensions.setPlaceholderText("例如 3*5，按回车直接创建")
            self.dimensions.setMaxLength(20)
            sizes.addWidget(self.dimensions)
            apply = QPushButton("调整预览")
            apply.setAutoDefault(False)
            apply.clicked.connect(self._apply_dimensions)
            sizes.addWidget(apply)
            layout.addLayout(sizes)
        layout.addLayout(buttons)
        layout.addWidget(self.grid)
        layout.addWidget(confirm)
        confirm.button(QDialogButtonBox.StandardButton.Ok).setDefault(True)
        if self.dimensions is not None:
            self.dimensions.setFocus()

    def _apply_dimensions(self) -> bool:
        if self.dimensions is None or not self.dimensions.text().strip():
            return True
        try:
            rows, columns = parse_dimensions(self.dimensions.text())
            if any(self.grid.value(r, c) for r in range(self.grid.rowCount())
                   for c in range(self.grid.columnCount()) if r >= rows or c >= columns):
                raise ValueError("调整后的范围外仍有内容，请先清空或移动这些单元格。")
        except ValueError as error:
            QMessageBox.warning(self, "无法调整表格", str(error))
            self.dimensions.setFocus()
            self.dimensions.selectAll()
            return False
        self.grid.setRowCount(rows)
        self.grid.setColumnCount(columns)
        self.dimensions.clear()
        self.grid.setFocus()
        return True

    def accept(self) -> None:
        if self._apply_dimensions():
            super().accept()

    def track_structure(self, block):
        model = self.grid.model()
        self._styles = [(QPersistentModelIndex(model.index(s.row, s.column)), s) for s in block.cell_styles]
        self._widths = list(block.column_widths)
        self._minima = list(block.row_min_heights or (0,) * len(block.table_rows))

        def track(values, inserted, removed, default):
            def insert(_, first, last):
                values[first:first] = [default] * (last - first + 1)

            def remove(_, first, last):
                del values[first:last + 1]

            inserted.connect(insert)
            removed.connect(remove)

        track(self._widths, model.columnsInserted, model.columnsRemoved, DEFAULT_COLUMN_WIDTH)
        track(self._minima, model.rowsInserted, model.rowsRemoved, 0)

    def dimensions_after_edit(self):
        return tuple(self._widths), tuple(self._minima) if any(self._minima) else ()

    def styles(self):
        return tuple(replace(style, row=index.row(), column=index.column())
                     for index, style in self._styles if index.isValid())

    def _add_row(self) -> None:
        if self.grid.rowCount() < MAX_ROWS:
            row = max(0, self.grid.currentRow() + 1)
            self.grid.insertRow(row)
            self.grid.setCurrentCell(row, max(0, self.grid.currentColumn()))

    def _delete_row(self) -> None:
        if self.grid.rowCount() > 1 and self.grid.currentRow() >= 0:
            self.grid.removeRow(self.grid.currentRow())

    def _add_column(self) -> None:
        if self.grid.columnCount() < MAX_COLUMNS:
            col = max(0, self.grid.currentColumn() + 1)
            self.grid.insertColumn(col)
            self.grid.setCurrentCell(max(0, self.grid.currentRow()), col)

    def _delete_column(self) -> None:
        if self.grid.columnCount() > 1 and self.grid.currentColumn() >= 0:
            self.grid.removeColumn(self.grid.currentColumn())

    def rows(self) -> tuple[tuple[str, ...], ...]:
        return tuple(
            tuple(self.grid.value(r, c) for c in range(self.grid.columnCount()))
            for r in range(self.grid.rowCount())
        )
