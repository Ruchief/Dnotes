"""M0-2 canvas checks through the Windows Qt view and controller."""

from PySide6.QtCore import QMimeData, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QInputMethodEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

from dnotes.ui.main_window import MainWindow


def open_canvas(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    return window, window.canvas


def test_text_entry_commit_cancel_and_focus_change(qtbot):
    window, view = open_canvas(qtbot)
    point = view.mapFromScene(QPointF(-180, -100))
    qtbot.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point)
    controller = view.controller
    block_id = controller.editing
    assert block_id is not None
    assert controller.document.blocks[block_id].x < 0

    ime = QInputMethodEvent()
    ime.setCommitString("原型文字")
    QApplication.sendEvent(view, ime)
    qtbot.keyClick(view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert controller.document.blocks[block_id].text == "原型文字"

    inner = view.mapFromScene(QPointF(-170, -90))
    qtbot.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton, pos=inner)
    qtbot.keyClicks(view, " draft")
    qtbot.keyClick(view, Qt.Key.Key_Escape)
    assert controller.editing is None
    assert controller.editors[block_id].toPlainText() == "原型文字"

    qtbot.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton, pos=inner)
    controller.editors[block_id].setPlainText("失焦提交")
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.mapFromScene(QPointF(-300, -100)))
    assert controller.editing is None
    assert controller.document.blocks[block_id].text == "失焦提交"


def test_zoomed_box_select_and_move_keeps_relative_positions(qtbot):
    window, view = open_canvas(qtbot)
    controller = view.controller
    text = controller.add_text(QPointF(-220, -100), "test")
    image_data = QImage(80, 60, QImage.Format.Format_RGB32)
    image_data.fill(Qt.GlobalColor.red)
    image = controller.add_image(QPointF(-100, -75), image_data)
    hidden = controller.add_text(QPointF(-195, -85), "hidden")
    controller.items[hidden].hide()
    other = controller.add_text(QPointF(40, 10), "untouched")
    original = dict(controller.document.blocks)
    assert original[image].image is not None

    anchor_pos = view.mapFromScene(QPointF(-160, -75))
    anchor = view.mapToScene(anchor_pos)
    wheel = QWheelEvent(
        QPointF(anchor_pos), QPointF(view.viewport().mapToGlobal(anchor_pos)),
        QPoint(), QPoint(0, 480), Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.ControlModifier, Qt.ScrollPhase.NoScrollPhase, False,
    )
    QApplication.sendEvent(view.viewport(), wheel)
    assert view.transform().m11() > 1
    assert (view.mapToScene(anchor_pos) - anchor).manhattanLength() < 2

    start = view.mapFromScene(QPointF(-250, -115))
    end = view.mapFromScene(QPointF(-60, -50))
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(view.viewport(), pos=end)
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=end)
    assert controller.selection == {text, image}
    assert controller.document.blocks == original

    start = view.mapFromScene(QPointF(-90, -60))
    end = start + QPoint(82, 48)
    delta = view.mapToScene(end) - view.mapToScene(start)
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(view.viewport(), pos=end)
    assert controller.document.blocks == original
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=end)
    for block_id in (text, image):
        before, after = original[block_id], controller.document.blocks[block_id]
        assert QPointF(after.x, after.y) == QPointF(before.x, before.y) + delta
        assert controller.items[block_id].pos() == QPointF(after.x, after.y)
    assert controller.document.blocks[other] == original[other]
    assert controller.document.blocks[hidden] == original[hidden]


def test_selection_excludes_edges_decorations_and_hidden_blocks(qtbot):
    window, view = open_canvas(qtbot)
    controller = view.controller
    block_id = controller.add_text(QPointF(-240, -40), "test")
    frame = controller.items[block_id].sceneBoundingRect()
    assert frame.right() > 0
    assert controller.select_rect(QRectF(0, -20, 0.25, 10)) == set()
    assert controller.select_rect(QRectF(-10, 0, 10, 10)) == set()
    assert controller.select_rect(QRectF(-10, -10, 0, 5)) == set()
    assert controller.select_rect(QRectF(-0.25, -20, 1, 5)) == {block_id}
    controller.items[block_id].hide()
    assert controller.select_rect(QRectF(-240, -40, 240, 40)) == set()


def test_image_file_keeps_original_bytes(qtbot, tmp_path):
    window, view = open_canvas(qtbot)
    source = tmp_path / "image.png"
    image = QImage(640, 480, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.red)
    assert image.save(str(source))
    view.controller.import_image(QPointF(-80, -30), str(source))
    block = next(iter(view.controller.document.blocks.values()))
    assert block.image == source.read_bytes()
    assert (block.width, block.height) == (320, 240)


def test_drag_escape_rolls_back_and_middle_button_pans(qtbot):
    window, view = open_canvas(qtbot)
    controller = view.controller
    block_id = controller.add_text(QPointF(-100, -50), "test")
    start = view.mapFromScene(QPointF(-90, -40))
    end = start + QPoint(81, 45)
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(view.viewport(), pos=end)
    assert controller.items[block_id].pos() != QPointF(-100, -50)
    qtbot.keyClick(view, Qt.Key.Key_Escape)
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=end)
    assert controller.items[block_id].pos() == QPointF(-100, -50)
    assert not controller.selection

    original = dict(controller.document.blocks)
    qtbot.mousePress(view.viewport(), Qt.MouseButton.MiddleButton, pos=start)
    qtbot.mouseMove(view.viewport(), pos=end)
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.MiddleButton, pos=end)
    assert (view.mapFromScene(QPointF(-90, -40)) - end).manhattanLength() <= 2
    assert controller.document.blocks == original


def test_paste_image_on_canvas_and_plain_text_in_editor(qtbot, monkeypatch):
    window, view = open_canvas(qtbot)
    controller = view.controller
    data = QMimeData()
    image = QImage(24, 12, QImage.Format.Format_RGB32)
    image.fill(Qt.GlobalColor.red)
    data.setImageData(image)
    data.setText("同时提供文字")

    class Clipboard:
        def mimeData(self):
            return data

        def image(self):
            return image

        def text(self):
            return data.text()

    monkeypatch.setattr(QApplication, "clipboard", staticmethod(Clipboard))
    qtbot.keyClick(view, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    block = next(iter(controller.document.blocks.values()))
    assert block.image is not None
    assert (block.width, block.height) == (24, 12)

    block_id = controller.add_text(QPointF(-200, -100))
    controller.begin_text(block_id)
    qtbot.keyClick(view, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
    qtbot.keyClick(view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert controller.document.blocks[block_id].text == data.text()
    assert len(controller.document.blocks) == 2
