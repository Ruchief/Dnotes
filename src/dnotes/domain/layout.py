"""Coordinate rules for shared free/grid placement and automatic rows."""

from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from dnotes.domain.document import Block

GRID_SIZE = 16
AUTO_WIDTH = 1024
AUTO_COLUMN_WIDTH = 320
AUTO_GAP = 16


@dataclass(frozen=True)
class Placement:
    block_id: UUID
    x: float
    y: float
    width: float
    height: float
    order_index: int


def snap_delta(anchor: float, delta: float, spacing: int = GRID_SIZE) -> float:
    return round((anchor + delta) / spacing) * spacing - anchor


def auto_layout(
    blocks: "dict[UUID, Block]", order: tuple[UUID, ...], width: int = AUTO_WIDTH,
    column_width: int = AUTO_COLUMN_WIDTH, gap: int = AUTO_GAP,
) -> tuple[Placement, ...]:
    columns = max(1, (width + gap) // (column_width + gap))
    col = 0
    y = 0.0
    row_height = 0.0
    placements = []
    for index, block_id in enumerate(order):
        block = blocks[block_id]
        card_width, card_height = block.width, block.height
        if block.image is not None and card_width > column_width:
            card_height *= column_width / card_width
            card_width = column_width
        if card_width > column_width:
            if col:
                y += row_height + gap
                col, row_height = 0, 0
            placements.append(Placement(block_id, 0, y, card_width, card_height, index))
            y += card_height + gap
            continue
        x = col * (column_width + gap)
        placements.append(Placement(block_id, x, y, card_width, card_height, index))
        row_height = max(row_height, card_height)
        col += 1
        if col == columns:
            y += row_height + gap
            col, row_height = 0, 0
    return tuple(placements)
