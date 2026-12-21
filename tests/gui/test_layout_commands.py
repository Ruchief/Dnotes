"""M1-2 verification through the canvas view and its menu actions."""

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QAction, QImage
from PySide6.QtWidgets import QInputDialog

from dnotes.ui.main_window import MainWindow


def open_window(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    return window


def action(window, text):
    return next(item for item in window.findChildren(QAction) if item.text() == text)


def drag(qtbot, view, start, end):
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(view.viewport(), pos=end)
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=end)


def test_grid_drag_snaps_group_once_and_undo_redo_restore_exact_positions(qtbot):
    window = open_window(qtbot)
    view = window.canvas
    canvas = view.controller
    first = canvas.add_text(QPointF(-173, -63), "first")
    second = canvas.add_text(QPointF(-130, 26), "second")
    third = canvas.add_text(QPointF(45, 105), "untouched")
    originals = dict(canvas.document.blocks)
    canvas.set_selection({first, second})
    action(window, "网格吸附").trigger()
    assert action(window, "网格吸附").isChecked()
    assert not action(window, "显示网格").isChecked()
    command_count = canvas.history.count()

    at = view.mapFromScene(QPointF(-166, -55))
    drag(qtbot, view, at, at + QPoint(29, -12))
    moved = dict(canvas.document.blocks)
    assert canvas.history.count() == command_count + 1
    assert (moved[first].x, moved[first].y) == (-144, -80)
    assert (moved[second].x - moved[first].x, moved[second].y - moved[first].y) == (43, 89)
    assert moved[third] == originals[third]
    qtbot.keyClick(view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert canvas.document.blocks == originals
    qtbot.keyClick(view, Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert canvas.document.blocks == moved

    action(window, "显示网格").trigger()
    action(window, "自由布局").trigger()
    assert action(window, "显示网格").isChecked()
    assert canvas.document.blocks == moved


def test_auto_mode_order_and_content_sync_without_changing_free_positions(qtbot):
    window = open_window(qtbot)
    view = window.canvas
    canvas = view.controller
    third = canvas.add_text(QPointF(73, 59), "third")
    second = canvas.add_text(QPointF(-140, -90), "second")
    first = canvas.add_text(QPointF(-190, -90), "first")
    originals = dict(canvas.document.blocks)
    action(window, "自动排版").trigger()
    assert canvas.document.auto_order == (first, second, third)
    assert canvas.document.blocks == originals
    assert [canvas.items[block_id].pos().x() for block_id in (first, second, third)] == [0, 336, 672]
    before_resize = canvas.document.auto_placements()
    window.resize(750, 520)
    assert canvas.document.auto_placements() == before_resize

    # Keep all cards inside the test viewport when simulating the drag.
    view.centerOn(360, 20)
    from_card = view.mapFromScene(QPointF(680, 16))
    to_first = view.mapFromScene(QPointF(20, 12))
    drag(qtbot, view, from_card, to_first)
    assert canvas.document.auto_order == (third, first, second)
    assert canvas.document.blocks == originals
    canvas.undo()
    assert canvas.document.auto_order == (first, second, third)
    canvas.redo()
    assert canvas.document.auto_order == (third, first, second)

    added = canvas.add_text(QPointF(-40, 30), "new")
    assert canvas.document.auto_order == (third, first, second, added)
    assert canvas.items[added].pos().y() == 56
    qtbot.keyClick(view, Qt.Key.Key_Delete)
    assert added not in canvas.document.blocks and added not in canvas.items
    assert added not in canvas.document.auto_order
    canvas.undo()
    assert added in canvas.document.blocks and added in canvas.items
    assert canvas.document.auto_order[-1] == added

    action(window, "网格吸附").trigger()
    assert all(canvas.items[block_id].pos() == QPointF(block.x, block.y) for block_id, block in originals.items())
    action(window, "自由布局").trigger()
    assert canvas.document.blocks[added].x == -40
    action(window, "自动排版").trigger()
    assert canvas.document.auto_order == (third, first, second, added)
    canvas.undo()
    assert action(window, "自由布局").isChecked()


def test_edit_undo_stays_inside_text_until_commit_and_resize_reflows(qtbot, monkeypatch):
    window = open_window(qtbot)
    view = window.canvas
    canvas = view.controller
    first = canvas.add_text(QPointF(10, 20), "baseline")
    for index in range(3):
        canvas.add_text(QPointF(30, 50 + index * 60), f"other {index}")
    action(window, "自动排版").trigger()
    canvas.begin_text(first)
    history_count = canvas.history.count()
    qtbot.keyClicks(view, "draft")
    qtbot.keyClick(view, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert canvas.editors[first].toPlainText() == "baseline"
    assert canvas.history.count() == history_count
    qtbot.keyClicks(view, " repeating words" * 25)
    qtbot.keyClick(view, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    assert canvas.history.count() == history_count + 1
    expanded = canvas.document.blocks[first]
    assert expanded.height > 40
    assert canvas.document.auto_placements()[-1].y >= expanded.height + 16
    canvas.undo()
    assert canvas.document.blocks[first].text == "baseline"
    canvas.redo()
    assert canvas.document.blocks[first] == expanded

    monkeypatch.setattr(QInputDialog, "getDouble", lambda *_: (110, True))
    action(window, "调整所选块宽度…").trigger()
    narrow = canvas.document.blocks[first]
    assert narrow.width == 110 and narrow.height > expanded.height
    canvas.undo()
    assert canvas.document.blocks[first] == expanded


def test_auto_scales_wide_images_and_leaves_wide_text_uncropped(qtbot):
    window = open_window(qtbot)
    canvas = window.canvas.controller
    picture = QImage(100, 50, QImage.Format.Format_RGB32)
    picture.fill(Qt.GlobalColor.red)
    image = canvas.add_image(QPointF(20, 10), picture)
    canvas.resize_selection(640)
    wide = canvas.add_text(QPointF(20, 100), "wide card")
    canvas.resize_selection(470)
    last = canvas.add_text(QPointF(20, 150), "next row")
    canvas.switch_layout("auto")
    positions = {p.block_id: p for p in canvas.document.auto_placements()}
    assert positions[image].width == 320 and positions[image].height == 160
    assert positions[wide].width == 470 and positions[wide].y >= 176
    assert positions[last].y >= positions[wide].y + positions[wide].height + 16
    assert canvas.document.blocks[image].width == 640
    assert canvas.document.blocks[image].image_size == (100, 50)
    assert canvas.items[image].rect().width() == 320


def test_identical_free_positions_use_creation_order(qtbot):
    canvas = open_window(qtbot).canvas.controller
    first = canvas.add_text(QPointF(-22, -14), "first")
    second = canvas.add_text(QPointF(-22, -14), "second")
    canvas.switch_layout("auto")
    assert canvas.document.auto_order == (first, second)


def test_grid_display_does_not_enable_snap_and_cancel_does_not_snap(qtbot):
    window = open_window(qtbot)
    view = window.canvas
    canvas = view.controller
    block_id = canvas.add_text(QPointF(-101, -33), "off grid")
    action(window, "显示网格").trigger()
    view.viewport().grab()
    start = view.mapFromScene(QPointF(-96, -27))
    drag(qtbot, view, start, start + QPoint(27, 19))
    block = canvas.document.blocks[block_id]
    assert (block.x, block.y) == (-74, -14)

    action(window, "网格吸附").trigger()
    start = view.mapFromScene(QPointF(-69, -9))
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(view.viewport(), pos=start + QPoint(23, 18))
    qtbot.keyClick(view, Qt.Key.Key_Escape)
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=start + QPoint(23, 18))
    assert canvas.document.blocks[block_id] == block
    assert canvas.items[block_id].pos() == QPointF(-74, -14)
