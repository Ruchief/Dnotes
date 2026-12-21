"""Selection against the displayed rectangular bounds of visible blocks."""

from PySide6.QtCore import QRectF

from dnotes.domain.document import Block


def intersects_block(selection: QRectF, block: Block) -> bool:
    rect = selection.normalized()
    width = min(rect.right(), block.x + block.width) - max(rect.left(), block.x)
    height = min(rect.bottom(), block.y + block.height) - max(rect.top(), block.y)
    return width > 0 and height > 0
