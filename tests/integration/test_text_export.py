"""Read-order and atomic-file checks for TXT export."""

import errno
from dataclasses import replace
from uuid import uuid4

import pytest
from PySide6.QtGui import QColor, QImage

from dnotes.domain.document import Block, NoteSnapshot
from dnotes.domain.layout import Placement
from dnotes.services.export import export_pdf, export_png, export_txt, text_content


def sample_note() -> NoteSnapshot:
    text = Block(uuid4(), 50, 50, 240, 40, text="正文")
    code = Block(uuid4(), 0, 40, 320, 40, text="SELECT 1;", code_language="sql")
    table = Block(uuid4(), 0, 60, 200, 40, table_rows=(("名字", "1"),), column_widths=(100, 100))
    image = Block(uuid4(), 0, 0, 100, 100, image=b"not textual")
    return NoteSnapshot(uuid4(), "导出测试", 1, (text, code, table, image))


def test_txt_export_uses_free_or_saved_auto_reading_order(tmp_path):
    snapshot = sample_note()
    target = tmp_path / "笔记.txt"
    export_txt(snapshot, target)
    assert target.read_bytes() == "SELECT 1;\n\n正文\n\n名字\t1\n".encode("utf-8")
    order = tuple(
        Placement(block.id, block.x, block.y, block.width, block.height, index)
        for index, block in enumerate(snapshot.blocks)
    )
    auto = replace(snapshot, layout_mode="auto", auto_placements=order)
    assert text_content(auto) == "正文\n\nSELECT 1;\n\n名字\t1\n"


def test_failed_export_and_unconfirmed_overwrite_preserve_existing_file(tmp_path, monkeypatch):
    snapshot = sample_note()
    target = tmp_path / "已有.txt"
    target.write_bytes(b"previous valid export")
    with pytest.raises(FileExistsError):
        export_txt(snapshot, target)

    def disk_full(_file_descriptor):
        raise OSError(errno.ENOSPC, "injected disk failure")

    with monkeypatch.context() as patch:
        patch.setattr("dnotes.services.export.os.fsync", disk_full)
        with pytest.raises(OSError):
            export_txt(snapshot, target, overwrite=True)
    assert target.read_bytes() == b"previous valid export"
    assert list(tmp_path.iterdir()) == [target]
    export_txt(snapshot, target, overwrite=True)
    assert target.read_bytes() == text_content(snapshot).encode("utf-8")


def test_png_selection_renders_without_other_blocks_or_selection_outlines(qapp, tmp_path):
    note = sample_note()
    # Replace the mock resource with a solid real image and select it alone.
    from PySide6.QtCore import QBuffer, QIODevice

    image = QImage(100, 100, QImage.Format.Format_RGB32)
    image.fill(QColor("#a24526"))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, "PNG")
    picture = replace(note.blocks[-1], image=bytes(buffer.data()))
    note = replace(note, blocks=(*note.blocks[:-1], picture))
    target = tmp_path / "selected.png"
    export_png(note, target, selected={picture.id})
    output = QImage(str(target))
    assert 100 <= output.width() <= 102 and 100 <= output.height() <= 102
    assert output.pixelColor(20, 20) == QColor("#a24526")


def test_pdf_paginates_vertical_content_and_png_limit_keeps_old_file(qapp, tmp_path):
    note = sample_note()
    first, second = note.blocks[:2]
    second = replace(second, y=1800)
    note = replace(note, blocks=(first, second))
    pdf = tmp_path / "pages.pdf"
    assert export_pdf(note, pdf) == 2
    data = pdf.read_bytes()
    assert data.startswith(b"%PDF-") and data.rstrip().endswith(b"%%EOF")
    assert data.count(b"/Type /Page\n") == 2

    png = tmp_path / "existing.png"
    png.write_bytes(b"earlier export")
    wide = replace(note, blocks=(replace(first, width=9000),))
    with pytest.raises(ValueError, match="8192"):
        export_png(wide, png, overwrite=True)
    assert png.read_bytes() == b"earlier export"
