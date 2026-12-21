"""Draw table cells directly in the scene."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF
from PySide6.QtWidgets import QApplication, QGraphicsItem

from dnotes.blocks.text import TextEditor
from dnotes.domain.table import Cell, CellStyle

_PADDING = 6
_FLAGS = Qt.AlignmentFlag.AlignLeft.value | Qt.AlignmentFlag.AlignTop.value | Qt.TextFlag.TextWrapAnywhere.value


def cell_font(style: CellStyle | None) -> QFont:
    font = QApplication.font()
    if style:
        if style.family:
            font.setFamily(style.family)
        if style.size:
            font.setPointSizeF(style.size)
        font.setBold(style.bold)
        font.setItalic(style.italic)
        font.setUnderline(style.underline)
    return font


def row_heights(rows, widths, styles=(), minima=()) -> tuple[float, ...]:
    default = QFontMetricsF(cell_font(None))
    metrics = {s.cell: QFontMetricsF(cell_font(s)) for s in styles}
    blank_height = default.boundingRect(" ").height() + 2 * _PADDING
    heights = []
    for r, row in enumerate(rows):
        height = minima[r] if minima else 0
        for c, (cell, width) in enumerate(zip(row, widths)):
            if not cell and (r, c) not in metrics:
                height = max(height, blank_height)
            else:
                size = metrics.get((r, c), default).boundingRect(
                    QRectF(0, 0, width - 2 * _PADDING, 1_000_000), _FLAGS, cell or " ",
                )
                height = max(height, size.height() + 2 * _PADDING)
        heights.append(height)
    return tuple(heights)


class CellEditor(TextEditor):
    """Keep wrapped input legible until the row is resized on commit."""

    def paint(self, painter, option, widget=None):
        painter.fillRect(self.boundingRect(), QColor("white"))
        super().paint(painter, option, widget)


class TableItem(QGraphicsItem):
    def __init__(self, parent) -> None:
        super().__init__(parent)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemUsesExtendedStyleOption)
        self._rows: tuple[tuple[str, ...], ...] = ()
        self._widths: tuple[float, ...] = ()
        self._heights: tuple[float, ...] = ()
        self._minima: tuple[float, ...] = ()
        self._bounds = QRectF()
        self.styles: dict[Cell, CellStyle] = {}
        self.selected_cells: set[Cell] = set()
        self.editing_cell: Cell | None = None

    def set_cells(self, rows, widths, styles=(), minima=(), *, measured=None) -> None:
        if (rows, widths, styles, minima) == (self._rows, self._widths, tuple(self.styles.values()), self._minima):
            return
        self.prepareGeometryChange()
        if len(rows) != len(self._rows) or len(widths) != len(self._widths):
            self.selected_cells.clear()
        self._rows, self._widths = rows, widths
        self.styles = {s.cell: s for s in styles}
        self._minima = minima
        self._heights = measured or row_heights(rows, widths, styles, minima)
        self._bounds = QRectF(0, 0, sum(widths), sum(self._heights))
        self.update()

    def boundingRect(self) -> QRectF:
        return self._bounds

    @property
    def heights(self):
        return self._heights

    def divider_at(self, point, tolerance):
        local = self.mapFromScene(point)
        for axis, offset, lengths in (("column", local.x(), self._widths), ("row", local.y(), self._heights)):
            for i, length in enumerate(lengths):
                offset -= length
                if abs(offset) <= min(tolerance, length / 4):
                    return axis, i
                if offset < 0:
                    break
        return None

    def cell_at(self, scene_point) -> Cell | None:
        point = self.mapFromScene(scene_point)
        if not self._bounds.contains(point):
            return None

        def index(offset, lengths):
            for i, length in enumerate(lengths):
                offset -= length
                if offset < 0:
                    return i
            return len(lengths) - 1

        return index(point.y(), self._heights), index(point.x(), self._widths)

    def cell_rect(self, cell: Cell) -> QRectF:
        r, c = cell
        return QRectF(sum(self._widths[:c]), sum(self._heights[:r]), self._widths[c], self._heights[r])

    def select_cells(self, cells):
        self.selected_cells = cells
        self.update()

    def paint(self, painter, option, widget=None) -> None:
        y = 0.0
        default_font = cell_font(None)
        for r, (row, height) in enumerate(zip(self._rows, self._heights)):
            if y > option.exposedRect.bottom():
                break
            if y + height < option.exposedRect.top():
                y += height
                continue
            x = 0.0
            for c, (cell, width) in enumerate(zip(row, self._widths)):
                rect = QRectF(x, y, width, height)
                if rect.intersects(option.exposedRect):
                    key = r, c
                    if key in self.selected_cells:
                        painter.fillRect(rect, QColor(6, 127, 124, 55))
                    painter.setPen(QColor("#067f7c" if key == self.editing_cell else "#b4b6b2"))
                    painter.drawRect(rect)
                    if key != self.editing_cell:
                        style = self.styles.get(key)
                        painter.setFont(cell_font(style) if style else default_font)
                        painter.setPen(QColor(style.color if style and style.color else "#20242b"))
                        painter.drawText(rect.adjusted(_PADDING, _PADDING, -_PADDING, -_PADDING), _FLAGS, cell)
                x += width
            y += height
