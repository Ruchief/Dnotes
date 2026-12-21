"""Export a stable note snapshot using an atomic destination replacement."""

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from math import ceil
from pathlib import Path
from uuid import UUID

from PySide6.QtCore import QFile, QFileDevice, QIODevice, QMarginsF, QRectF, Qt
from PySide6.QtGui import QImage, QPageLayout, QPageSize, QPainter, QPdfWriter
from PySide6.QtWidgets import QGraphicsScene

from dnotes.canvas.controller import CanvasController
from dnotes.domain.document import NoteSnapshot
from dnotes.domain.ocr import OcrRecord
from dnotes.domain.table import to_tsv


def text_content(snapshot: NoteSnapshot, ocr: tuple[OcrRecord, ...] = ()) -> str:
    """Render text, code and tables in the note's current reading order."""
    if snapshot.layout_mode == "auto":
        order = {placement.block_id: placement.order_index for placement in snapshot.auto_placements}
        blocks = sorted(snapshot.blocks, key=lambda block: (
            order.get(block.id, float("inf")), block.y, block.x, block.id,
        ))
    else:
        blocks = sorted(snapshot.blocks, key=lambda block: (block.y, block.x))

    sections = []
    for block in blocks:
        if block.table_rows is not None:
            sections.append(to_tsv(block.table_rows).removesuffix("\r\n"))
        elif block.image is None:
            sections.append(block.text)
        else:
            digest = sha256(block.image).hexdigest()
            texts = dict.fromkeys(record.text for record in ocr
                                  if record.asset_hash == digest and record.status == "success" and record.text)
            if texts:
                sections.append("[图片 OCR]\n" + "\n".join(texts))
    return "\n\n".join(sections) + ("\n" if sections else "")


@contextmanager
def atomic_destination(destination: Path, overwrite: bool) -> Iterator[Path]:
    if destination.exists() and not overwrite:
        raise FileExistsError("目标文件已存在。")
    path = None
    try:
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False, suffix=".tmp") as file:
            path = Path(file.name)
        yield path
        with path.open("r+b") as file:
            os.fsync(file.fileno())
        if overwrite:
            os.replace(path, destination)
        else:
            # On Windows rename refuses to overwrite a destination created mid-export.
            path.rename(destination)
    finally:
        if path is not None:
            path.unlink(missing_ok=True)


def export_txt(
    snapshot: NoteSnapshot, destination: Path, *, ocr: tuple[OcrRecord, ...] = (), overwrite: bool = False,
) -> None:
    with atomic_destination(destination, overwrite) as path:
        path.write_bytes(text_content(snapshot, ocr).encode("utf-8"))


def _render_scene(
    snapshot: NoteSnapshot, selected: set[UUID] | None,
) -> tuple[QGraphicsScene, QRectF]:
    scene = QGraphicsScene()
    projection = CanvasController(scene, snapshot)
    bounds = QRectF()
    for block_id, item in projection.items.items():
        if selected is not None and block_id not in selected:
            item.hide()
        else:
            bounds = bounds.united(item.sceneBoundingRect())
    if bounds.isEmpty():
        raise ValueError("范围内没有可导出的内容。")
    return scene, bounds


def export_png(
    snapshot: NoteSnapshot, destination: Path, *, selected: set[UUID] | None = None,
    overwrite: bool = False,
) -> None:
    scene, bounds = _render_scene(snapshot, selected)
    width, height = ceil(bounds.width()), ceil(bounds.height())
    if max(width, height) > 8192:
        raise ValueError("PNG 尺寸超过 8192×8192 像素。请缩小选区、分批导出或使用分页 PDF。")
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    if image.isNull():
        raise ValueError("无法分配 PNG 导出所需的内存。")
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        scene.render(painter, QRectF(0, 0, bounds.width(), bounds.height()), bounds)
    finally:
        painter.end()
    with atomic_destination(destination, overwrite) as path:
        if not image.save(str(path), "PNG"):
            raise OSError("PNG 写入失败。")


def export_pdf(
    snapshot: NoteSnapshot, destination: Path, *, selected: set[UUID] | None = None,
    overwrite: bool = False,
) -> int:
    scene, bounds = _render_scene(snapshot, selected)
    with atomic_destination(destination, overwrite) as path:
        pages = _write_pdf(scene, bounds, path)
        with path.open("rb") as handle:
            if handle.read(5) != b"%PDF-":
                raise OSError("PDF 文件头写入失败。")
            handle.seek(-min(path.stat().st_size, 64), os.SEEK_END)
            if b"%%EOF" not in handle.read():
                raise OSError("PDF 文件写入不完整。")
    return pages


def _write_pdf(scene: QGraphicsScene, bounds: QRectF, path: Path) -> int:
    device = QFile(str(path))
    if not device.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError("无法创建 PDF。")
    writer = QPdfWriter(device)
    painter = QPainter()
    try:
        writer.setResolution(96)
        writer.setPageLayout(QPageLayout(
            QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Portrait, QMarginsF(12, 12, 12, 12),
        ))
        scale = min(1, writer.width() / bounds.width())
        slice_height = writer.height() / scale
        pages = ceil(bounds.height() / slice_height)
        if pages > 500:
            raise ValueError("PDF 将超过 500 页，请缩小选区或分批导出。")
        if not painter.begin(writer):
            raise OSError("无法创建 PDF。")
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for index in range(pages):
            if index and not writer.newPage():
                raise OSError("无法写入下一张 PDF 页面。")
            y = index * slice_height
            height = min(slice_height, bounds.height() - y)
            source = QRectF(bounds.x(), bounds.y() + y, bounds.width(), height)
            target = QRectF(0, 0, bounds.width() * scale, height * scale)
            scene.render(painter, target, source, Qt.AspectRatioMode.IgnoreAspectRatio)
        if not painter.end() or not device.flush() or device.error() != QFileDevice.FileError.NoError:
            raise OSError("PDF 写入失败。")
    finally:
        if painter.isActive():
            painter.end()
        del writer
        device.close()
    return pages
