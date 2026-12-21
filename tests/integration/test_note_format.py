"""T07 exchange integrity and OCR portability tests."""

import json
import stat
import zipfile
from hashlib import sha256
from uuid import uuid4

import pytest
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage

from dnotes.domain.document import Block, NoteSnapshot, Placement
from dnotes.domain.ocr import OcrRecord
from dnotes.services.export import text_content
from dnotes.services.note_format import export_note, import_note
from dnotes.storage.database import connect
from dnotes.storage.repository import NoteRepository


def sample():
    png = QImage(16, 12, QImage.Format.Format_RGB32)
    png.fill(QColor("#123456"))
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert png.save(buffer, "PNG")
    image = bytes(buffer.data())
    blocks = (
        Block(uuid4(), -23, -41, 240, 40, text="笔记", rich_html="<strong>笔记</strong>"),
        Block(uuid4(), 15, 20, 320, 40, text="SELECT 1;", code_language="sql"),
        Block(uuid4(), 25, 90, 120, 40, table_rows=(("表", "数据"),), column_widths=(60, 60)),
        Block(uuid4(), 100, 120, 16, 12, image=image, image_size=(16, 12)),
    )
    order = tuple(Placement(block.id, 0, 40 * i, block.width, block.height, i)
                  for i, block in enumerate(reversed(blocks)))
    note = NoteSnapshot(uuid4(), "示例笔记", 3, blocks, layout_mode="auto", auto_placements=order)
    record = OcrRecord(sha256(image).hexdigest(), "example-1.0", "a" * 64, "success", "离线文字")
    return note, record


def test_exchange_round_trip_preserves_content_layout_and_searchable_ocr(tmp_path):
    note, ocr = sample()
    path = tmp_path / "example.dnotes"
    export_note(note, path, ocr=(ocr,))
    candidate, records = import_note(path)
    assert candidate.id != note.id and {b.id for b in candidate.blocks}.isdisjoint(b.id for b in note.blocks)
    assert candidate.layout_mode == "auto" and candidate.title == note.title
    assert records == (ocr,)
    for before, after in zip(note.blocks, candidate.blocks):
        assert (after.kind, after.x, after.y, after.text, after.rich_html, after.table_rows, after.image) == (
            before.kind, before.x, before.y, before.text, before.rich_html, before.table_rows, before.image,
        )
    assert [p.block_id for p in candidate.auto_placements] == [b.id for b in reversed(candidate.blocks)]
    with NoteRepository(tmp_path / "notes") as repository:
        repository.save_snapshot(note)
        repository.import_note(candidate, records)
        assert repository.load_note(note.id) == note
        assert repository.load_note(candidate.id) == candidate
        assert repository.note_ocr(candidate.id) == (ocr,)
        with connect(repository.path) as db:
            assert db.execute("SELECT text FROM search_text WHERE block_id = ?",
                              (str(candidate.blocks[-1].id),)).fetchone()[0] == ocr.text
    assert "[图片 OCR]\n离线文字" in text_content(candidate, records)


@pytest.mark.parametrize("name", ["../note.json", "D:/note.json", "assets\\bad", "Assets/a", "extra.txt"])
def test_import_rejects_unsafe_archive_members(tmp_path, name):
    note, _ = sample()
    path = tmp_path / "unsafe.dnotes"
    export_note(note, path)
    with zipfile.ZipFile(path, "a") as zip_file:
        zip_file.writestr(name, b"unexpected")
    with pytest.raises(ValueError):
        import_note(path)


def test_import_rejects_duplicates_symlinks_tampering_and_high_compression(tmp_path):
    note, _ = sample()
    original = tmp_path / "original.dnotes"
    export_note(note, original)
    with zipfile.ZipFile(original) as archive:
        members = {entry.filename: archive.read(entry) for entry in archive.infolist()}
    for scenario in ("duplicate", "symlink", "tampered", "ratio", "version"):
        path = tmp_path / f"{scenario}.dnotes"
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for name, data in members.items():
                if name == "note.json":
                    if scenario == "symlink":
                        info = zipfile.ZipInfo(name)
                        info.create_system = 3
                        info.external_attr = (stat.S_IFLNK | 0o777) << 16
                        name = info
                    elif scenario == "tampered":
                        data += b" "
                    elif scenario == "ratio":
                        data = b" " * (2 * 1024 * 1024)
                elif name == "manifest.json" and scenario == "version":
                    manifest = json.loads(data)
                    manifest["format_version"] = 99
                    data = json.dumps(manifest).encode()
                archive.writestr(name, data)
            if scenario == "duplicate":
                with pytest.warns(UserWarning, match="Duplicate"):
                    archive.writestr("note.json", b"{}")
        with pytest.raises(ValueError):
            import_note(path)
