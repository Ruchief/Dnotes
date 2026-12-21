"""Compact list formatting for the canvas rich-text editor."""

from math import ceil

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QFontMetricsF, QPainter, QPen, QPolygonF, QTextBlockFormat,
    QTextCursor, QTextListFormat,
)

Marker = QTextBlockFormat.MarkerType
Style = QTextListFormat.Style
# Qt normally reserves 40 px per list level. Use a single marker gutter, also for old notes.
LIST_CSS = """
    p, ol, ul, li { margin-top: 0; margin-bottom: 0; }
    p, li { white-space: pre-wrap; }
    ul, ol { -qt-list-indent: 0; }
    ul li { margin-left: 10px; }
    ol li { margin-left: 18px; }
    li.checked, li.unchecked { margin-left: 16px; }
"""


def _selected_blocks(cursor):
    """Isolate a partial selection because QTextList always formats whole paragraphs."""
    doc = cursor.document()
    if not cursor.hasSelection():
        return [cursor.block()]
    reverse = cursor.position() < cursor.anchor()
    start, end = cursor.selectionStart(), cursor.selectionEnd()
    # A pasted <br> is a soft break, not a paragraph. Promote breaks within the
    # range and at its edges without adding lines or shifting UTF-16 positions.
    split = QTextCursor(doc)
    split.setPosition(max(0, start - 1))
    split.setPosition(min(doc.characterCount() - 1, end + 1), QTextCursor.MoveMode.KeepAnchor)
    if "\u2028" in split.selectedText():
        split.setPosition(max(0, start - 1))
        while True:
            match = doc.find("\u2028", split)
            if match.isNull() or match.selectionStart() > end:
                break
            match.insertBlock()
            split = match
    if doc.characterAt(end - 1) == "\u2029":
        end -= 1
    if end > start:
        split.setPosition(end)
        if not split.atBlockEnd():
            split.insertBlock()
        split.setPosition(start)
        if not split.atBlockStart():
            split.insertBlock()
            start += 1
            end += 1
    cursor.setPosition(end if reverse else start)
    cursor.setPosition(start if reverse else end, QTextCursor.MoveMode.KeepAnchor)
    block = doc.findBlock(start)
    blocks = [block]
    while block.next().isValid() and block.next().position() <= end:
        block = block.next()
        blocks.append(block)
    return blocks


def _matches(block, style, checklist):
    listing = block.textList()
    return (listing is not None and listing.format().style() == style
            and (block.blockFormat().marker() != Marker.NoMarker) == checklist)


def apply_list(cursor, style, checklist):
    cursor.beginEditBlock()
    try:
        blocks = _selected_blocks(cursor)
        remove = all(_matches(block, style, checklist) for block in blocks)
        if not remove:
            formatting = QTextListFormat()
            formatting.setStyle(style)
            formatting.setIndent(0)
            listing = QTextCursor(blocks[0]).createList(formatting)
            for block in blocks[1:]:
                listing.add(block)
        margin = 16 if checklist else 10
        if not remove and style == Style.ListDecimal:
            metrics = QFontMetricsF(blocks[0].charFormat().font())
            margin = max(16, ceil(metrics.horizontalAdvance(f"{len(blocks)}. ")) + 2)
        for block in blocks:
            if remove:
                block.textList().remove(block)
            fmt = block.blockFormat()
            fmt.setIndent(0)
            fmt.setTextIndent(0)
            fmt.setLeftMargin(0 if remove else margin)
            if remove or not checklist:
                fmt.setMarker(Marker.NoMarker)
            elif fmt.marker() != Marker.Checked:
                fmt.setMarker(Marker.Unchecked)
            QTextCursor(block).setBlockFormat(fmt)
    finally:
        cursor.endEditBlock()


def toggle_marker(block):
    fmt = block.blockFormat()
    if fmt.marker() == Marker.NoMarker:
        return
    fmt.setMarker(Marker.Unchecked if fmt.marker() == Marker.Checked else Marker.Checked)
    QTextCursor(block).setBlockFormat(fmt)


def _checkbox_area(block):
    line = block.layout().lineAt(0)
    rect = line.naturalTextRect().translated(block.layout().position())
    return QRectF(rect.left() - 16, rect.top(), 16, rect.height())


def checkbox_at(document, point):
    # Qt's blockWithMarkerAt assumes left alignment even for centered paragraphs.
    pos = document.documentLayout().hitTest(point, Qt.HitTestAccuracy.FuzzyHit)
    block = document.findBlock(pos)
    if (block.isValid() and block.blockFormat().marker() != Marker.NoMarker
            and block.layout().lineCount() and _checkbox_area(block).contains(point)):
        return block
    return None


def checkbox_rects(document, exposed):
    """Find visible checkboxes using Qt's laid-out first line, including wrapped items."""
    layout = document.documentLayout()
    start = layout.hitTest(exposed.topLeft(), Qt.HitTestAccuracy.FuzzyHit)
    block = document.findBlock(max(0, start))
    while block.isValid():
        bounds = layout.blockBoundingRect(block)
        if bounds.top() > exposed.bottom():
            break
        marker = block.blockFormat().marker()
        if marker != Marker.NoMarker and block.layout().lineCount():
            yield _checkbox_area(block), marker
        block = block.next()


def paint_checkboxes(painter, boxes, color):
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for area, marker in boxes:
        center = QPointF(area.right() - 9, area.center().y())
        painter.setPen(QPen(color, 1))
        painter.drawRect(QRectF(center.x() - 4.5, center.y() - 4.5, 9, 9))
        if marker == Marker.Checked:
            painter.setPen(QPen(color, 1.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawPolyline(QPolygonF([center + QPointF(-3, 0), center + QPointF(-1, 2.5),
                                           center + QPointF(5.5, -4.5)]))
