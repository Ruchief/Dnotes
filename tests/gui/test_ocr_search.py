"""T08/T11 coverage with real local inference and controlled queue races."""

from hashlib import sha256
from threading import Event
from uuid import uuid4

import pytest
from PySide6.QtCore import QBuffer, QIODevice, QObject, QPointF
from PySide6.QtGui import QColor, QFont, QImage, QPainter

from dnotes.domain.document import Block, NoteSnapshot
from dnotes.domain.errors import DnotesError
from dnotes.domain.ocr import OcrRecord
from dnotes.services.model_provider import DisabledProvider
from dnotes.services.ocr import OcrQueue, RapidOcrAdapter
from dnotes.storage.repository import NoteRepository
from dnotes.ui.main_window import MainWindow
from dnotes.ui.search_dialog import SearchDialog


def sample_png(text: str, pixel_size: int = 44) -> tuple[QImage, bytes]:
    image = QImage(680, 105, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(pixel_size)
    painter.setFont(font)
    painter.drawText(20, 65, text)
    painter.end()
    data = QBuffer()
    data.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(data, "PNG")
    return image, bytes(data.data())


def test_real_cpu_ocr_reads_chinese_english_and_returns_native_coordinates(qapp):
    import json

    _, data = sample_png("离线笔记 OCR 42")
    adapter = RapidOcrAdapter()
    assert adapter._engine is None
    record = adapter.recognize(sha256(data).hexdigest(), data)
    assert record.status == "success"
    assert "离线笔记" in record.text and "OCR" in record.text
    assert len(record.model_hash) == 64
    for line in json.loads(record.boxes_json):
        assert 0 <= line["confidence"] <= 1
        assert all(0 <= x < 680 and 0 <= y < 105 for x, y in line["polygon"])
    cached_engine = adapter._engine
    _, data = sample_png("SELECT 42;", 30)
    assert "SELECT" in adapter.recognize(sha256(data).hexdigest(), data).text
    assert adapter._engine is cached_engine


def test_cancel_stale_and_cache_results_preserve_current_image_index(qtbot, tmp_path):
    waiting = Event()
    release = Event()
    data = b"original-test-image"
    digest = sha256(data).hexdigest()
    record = OcrRecord(digest, "test-engine", "b" * 64, "success", "图片中文文字")

    class Adapter:
        attempts = 0

        def identity(self):
            return record.engine_version, record.model_hash

        def recognize(self, image_hash, image_data):
            assert (image_hash, image_data) == (digest, data)
            self.attempts += 1
            waiting.set()
            assert release.wait(3)
            return record

    active = True
    with NoteRepository(tmp_path) as repository:
        first = Block(uuid4(), 0, 0, 20, 20, image=data)
        second = Block(uuid4(), 30, 0, 20, 20, image=data)
        note = NoteSnapshot(uuid4(), "实验", 1, (first, second))
        repository.save_snapshot(note)
        adapter = Adapter()
        owner = QObject()
        queue = OcrQueue(repository, lambda _: active, owner, adapter=adapter)
        try:
            queue.submit(note.id, first.id, data)
            qtbot.waitUntil(waiting.is_set)
            queue.submit(note.id, second.id, data)
            assert queue.status(note.id, second.id) == "等待识别"
            queue.cancel(note.id, second.id)
            active = False
            release.set()
            qtbot.waitUntil(lambda: queue.status(note.id, first.id) is None)
            assert not repository.asset_ocr(digest)
            active = True
            with qtbot.waitSignal(queue.recognized):
                queue.submit(note.id, first.id, data)
            assert adapter.attempts == 2
            assert repository.asset_ocr(digest) == (record,)
            with qtbot.waitSignal(queue.recognized):
                queue.submit(note.id, second.id, data)
            assert adapter.attempts == 2
            hits = repository.submit_search("中文").result()
            assert {hit.block_id for hit in hits} == {first.id, second.id}
            assert all(hit.kind == "image" for hit in hits)
        finally:
            release.set()
            queue.close()


def test_manual_default_auto_opt_in_and_search_dialog(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repository:
        class Adapter:
            def identity(self):
                return "fake-engine", "d" * 64

            def recognize(self, digest, _):
                return OcrRecord(digest, *self.identity(), "success", "提取文本")

        window = MainWindow(repository)
        qtbot.addWidget(window)
        window.show()
        window._ocr._adapter = Adapter()
        image, data = sample_png("demo")
        image_id = window.canvas.controller.add_image(QPointF(-30, -15), image, data)
        note_id = window.workspace.active.id
        assert not window._auto_ocr.isChecked()
        assert window._ocr.status(note_id, image_id) is None
        with qtbot.waitSignal(window._ocr.recognized):
            window._recognize_image(image_id)
        dialog = SearchDialog(repository, window)
        qtbot.addWidget(dialog)
        dialog.show()
        dialog.query.setText("提取")
        qtbot.waitUntil(lambda: dialog.results.count() == 1)
        dialog.results.itemActivated.emit(dialog.results.item(0))
        assert dialog.result.block_id == image_id and dialog.result.kind == "image"
        window._auto_ocr.setChecked(True)
        with qtbot.waitSignal(window._ocr.recognized) as recognized:
            second = window.canvas.controller.add_image(QPointF(60, 20), image, data)
        assert recognized.args[:2] == [note_id, second]
        assert window.close()


def test_disabled_model_provider_has_no_service_or_capabilities():
    provider = DisabledProvider()
    assert provider.capabilities() == ()
    with pytest.raises(DnotesError) as error:
        provider.analyze_image(b"")
    assert error.value.code == "model_disabled"


def test_search_matches_title_table_code_and_literal_symbols(tmp_path):
    target = NoteSnapshot(uuid4(), "设计笔记", 0, (
        Block(uuid4(), 0, 0, 240, 120, text="组合 文本%值"),
        Block(uuid4(), 0, 140, 320, 40, text="SELECT total FROM reports", code_language="sql"),
        Block(uuid4(), 0, 200, 240, 40, table_rows=(("设计方法", "可检索"),), column_widths=(120, 120)),
    ))
    with NoteRepository(tmp_path) as repository:
        repository.save_snapshot(target)
        assert {hit.kind for hit in repository.submit_search("设计").result()} == {"note", "table"}
        assert [hit.kind for hit in repository.submit_search("select TOTAL").result()] == ["code"]
        assert [hit.kind for hit in repository.submit_search("%").result()] == ["text"]
        assert repository.submit_search("不存在").result() == ()
