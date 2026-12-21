"""Sizing calculations use the geometry at mouse-down, never the last preview."""

from dataclasses import dataclass, replace
from uuid import UUID

from PySide6.QtCore import Qt

from dnotes.blocks.table import row_heights
from dnotes.domain.document import Block
from dnotes.domain.table import MIN_COLUMN_WIDTH


@dataclass(frozen=True)
class FrameGrip:
    block_id: UUID
    edge: str
    divider: int | None = None
    heights: tuple[float, ...] = ()

    @property
    def cursor(self):
        if self.edge in ("left", "right", "column"):
            return Qt.CursorShape.SizeHorCursor
        if self.edge in ("top", "bottom", "row"):
            return Qt.CursorShape.SizeVerCursor
        if self.edge in ("top-left", "bottom-right"):
            return Qt.CursorShape.SizeFDiagCursor
        return Qt.CursorShape.SizeBDiagCursor

    def dimensions(self, block, delta):
        dx = -delta.x() if "left" in self.edge else delta.x() if "right" in self.edge else 0
        dy = -delta.y() if "top" in self.edge else delta.y() if "bottom" in self.edge else 0
        return block.width + dx, block.height + dy


def distribute(lengths, minimums, total):
    """Scale proportionally, redistributing space from tracks at their minimum."""
    if total <= sum(minimums):
        return minimums
    result = list(minimums)
    remaining = sum(lengths)
    for i in sorted(range(len(lengths)), key=lambda i: minimums[i] / lengths[i], reverse=True):
        result[i] = max(minimums[i], lengths[i] * total / remaining)
        remaining -= lengths[i]
        total -= result[i]
    return tuple(result)


def resize_table(block: Block, grip: FrameGrip, delta) -> tuple[Block, tuple[float, ...]]:
    width, height = grip.dimensions(block, delta)
    widths = block.column_widths
    minima = block.row_min_heights
    i = grip.divider
    if grip.edge == "column":
        value = max(MIN_COLUMN_WIDTH, widths[i] + delta.x())
        widths = widths[:i] + (value,) + widths[i + 1:]
    elif width != block.width:
        widths = distribute(widths, (MIN_COLUMN_WIDTH,) * len(widths), width)

    natural = row_heights(block.table_rows, widths, block.cell_styles)
    if grip.edge == "row":
        minima = list(minima or (0,) * len(natural))
        requested = grip.heights[i] + delta.y()
        minima[i] = requested if requested > natural[i] else 0
        minima = tuple(minima)
    elif height != block.height:
        sizes = distribute(grip.heights, natural, height)
        minima = tuple(value if value > floor else 0 for value, floor in zip(sizes, natural))
    if not any(minima):
        minima = ()
    heights = tuple(map(max, natural, minima)) if minima else natural
    updated = replace(block, width=sum(widths), height=sum(heights), column_widths=widths,
                      row_min_heights=minima)
    return updated, heights
