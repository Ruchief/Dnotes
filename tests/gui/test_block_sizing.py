"""Direct manipulation of code and tables, including persistence and cancellation."""

from uuid import uuid4

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt, QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from dnotes.domain.document import parse_code_size
from dnotes.domain.table import MIN_COLUMN_WIDTH, parse_dimensions, parse_row_heights
from dnotes.services.note_format import export_note, import_note
from dnotes.storage.repository import NoteRepository
from dnotes.ui.main_window import MainWindow
from dnotes.ui.table_editor import TableEditor


def open_window(qtbot, repo=None):
    window = MainWindow(repo)
    qtbot.addWidget(window)
    window.show()
    window.activateWindow()
    QApplication.processEvents()
    return window


def drag(qtbot, view, origin, delta, *, cancel=False):
    widget = view.viewport()
    start = view.mapFromScene(origin)
    end = start + delta
    ctrl = view.controller
    before = ctrl.document.state()
    index = ctrl.history.index()
    qtbot.mousePress(widget, Qt.MouseButton.LeftButton, pos=start)
    qtbot.mouseMove(widget, pos=end)
    assert ctrl.document.state() == before and ctrl.history.index() == index
    if cancel:
        qtbot.keyClick(view, Qt.Key.Key_Escape)
    qtbot.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=end)
    assert ctrl.history.index() == index + (0 if cancel else 1)


def test_create_with_return_and_preview_protects_existing_cells(qtbot, monkeypatch):
    window = open_window(qtbot)

    def enter_dimensions():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, TableEditor):
            dialog.dimensions.setText("3*5")
            qtbot.keyClick(dialog.dimensions, Qt.Key.Key_Return)

    def timeout():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, TableEditor):
            dialog.reject()

    timer = QTimer(window)
    timer.setSingleShot(True)
    timer.timeout.connect(timeout)
    timer.start(1800)
    QTimer.singleShot(10, enter_dimensions)
    window.canvas.edit_table()
    timer.stop()
    block, = window.canvas.controller.document.blocks.values()
    assert block.table_rows == (("",) * 5,) * 3
    dialog = TableEditor((("a", "b"), ("c", "d")), creating=True)
    qtbot.addWidget(dialog)
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
    for bad in ("1*1", "0x1", "1001*2", "2×101", "2*3*4", "-1*1"):
        dialog.dimensions.setText(bad)
        dialog.accept()
        assert not dialog.result() and dialog.rows()[1][1] == "d"
    assert len(warnings) == 6
    dialog.dimensions.setText(" 3 × 4 ")
    assert dialog._apply_dimensions()
    assert dialog.rows()[1][1] == "d" and dialog.rows()[2] == ("",) * 4
    assert parse_dimensions("1000x100") == (1000, 100)


def test_table_grid_resize_undo_structure_and_roundtrip(qtbot, tmp_path, monkeypatch):
    with NoteRepository(tmp_path / "db") as repo:
        window = open_window(qtbot, repo)
        view = window.canvas
        ctrl = view.controller
        note = window.workspace.active.id
        key = ctrl.add_table(QPointF(-100, -50), (("a", "b", "c"), ("d", "e", "f")))
        table = ctrl.table_item(key)
        original = ctrl.document.blocks[key]
        view.scale(1.5, 1.5)
        origin = table.mapToScene(table.cell_rect((0, 0)).topRight() + QPointF(0, 12))
        drag(qtbot, view, origin, QPoint(45, 0))
        assert ctrl.document.blocks[key].column_widths == (134, 104, 104)
        ctrl.undo()
        assert ctrl.document.blocks[key] == original
        ctrl.redo()
        old_heights = table.heights
        origin = table.mapToScene(table.cell_rect((0, 0)).bottomLeft() + QPointF(27, 0))
        drag(qtbot, view, origin, QPoint(0, 45))
        assert table.heights == (old_heights[0] + 30, old_heights[1])
        # The end lines resize the last column/row away from the outer handles.
        origin = table.mapToScene(table.cell_rect((0, 2)).topRight() + QPointF(0, 15))
        drag(qtbot, view, origin, QPoint(-120, 0))
        assert ctrl.document.blocks[key].column_widths == (134, 104, MIN_COLUMN_WIDTH)
        origin = table.mapToScene(table.cell_rect((1, 0)).bottomLeft() + QPointF(30, 0))
        drag(qtbot, view, origin, QPoint(0, 30))
        assert table.heights[-1] == old_heights[1] + 20
        heights = table.heights
        ctrl.style_cells(key, {(1, 1)}, bold=True)

        def change_structure(dialog):
            dialog.grid.setCurrentCell(0, 0)
            dialog._add_row()
            dialog._delete_column()
            return 1

        monkeypatch.setattr(TableEditor, "exec", change_structure)
        view.edit_table(key)
        expected = ctrl.document.blocks[key]
        assert expected.column_widths == (104, MIN_COLUMN_WIDTH)
        assert expected.row_min_heights == (heights[0], 0, heights[1])
        assert expected.cell_styles[0].cell == (2, 0)
        assert window.close()
        saved = repo.load_note(note)
        assert saved.blocks == (expected,)
        path = tmp_path / "table.dnotes"
        export_note(saved, path)
        restored = import_note(path)[0].blocks[0]
        assert restored.column_widths == expected.column_widths
        assert restored.row_min_heights == expected.row_min_heights


@pytest.mark.parametrize("kind", ["table", "code"])
def test_corner_anchor_escape_and_auto_layout(qtbot, kind):
    window = open_window(qtbot)
    view = window.canvas
    ctrl = view.controller
    at = QPointF(-15, -20)
    key = (ctrl.add_table(at, (("a", "b"), ("c", "d"))) if kind == "table"
           else ctrl.add_text(at, "select 1", code_language="sql"))
    original = ctrl.document.blocks[key]
    drag(qtbot, view, at, QPoint(-36, -55), cancel=True)
    assert ctrl.document.blocks[key] == original
    assert ctrl.items[key].pos() == at and ctrl.items[key].rect().width() == original.width
    ctrl.set_selection({key})
    drag(qtbot, view, at, QPoint(-36, -55))
    changed = ctrl.document.blocks[key]
    assert (changed.x, changed.y) == (-51, -75)
    assert (changed.width, changed.height) == (original.width + 36, original.height + 55)
    ctrl.undo()
    assert ctrl.document.blocks[key] == original
    ctrl.redo()
    other = ctrl.add_text(QPointF(40, 80), "second block")
    ctrl.switch_layout("auto")
    ctrl.set_selection({key})
    start = view._frame_handles()[1]["right"]
    drag(qtbot, view, start, QPoint(150, 0))
    resized = ctrl.document.blocks[key]
    assert resized.width == changed.width + 150
    assert (changed.x, changed.y) == (resized.x, resized.y)
    assert ctrl.items[other].pos().y() >= resized.height
    ctrl.switch_layout("free")
    assert ctrl.items[key].pos() == QPointF(changed.x, changed.y)


def test_code_expands_live_and_respects_manual_size(qtbot, tmp_path):
    with NoteRepository(tmp_path / "db") as repo:
        window = open_window(qtbot, repo)
        view = window.canvas
        ctrl = view.controller
        note = window.workspace.active.id
        key = ctrl.add_text(QPointF(-75, -50), code_language="python")
        editor = ctrl.editors[key]
        ctrl.begin_text(key)
        initial = ctrl.items[key].rect()
        editor.setPlainText("long_line" * 8 + "\n" * 6)
        preview = ctrl.items[key].rect()
        assert preview.width() > initial.width() and preview.height() > initial.height()
        draft = ctrl.snapshot(note, "note", None).blocks[0]
        assert (draft.width, draft.height) == (preview.width(), preview.height())
        editor.setPlainText("x")
        assert ctrl.items[key].rect() == initial
        ctrl.commit_edit()
        drag(qtbot, view, view._frame_handles()[1]["bottom-right"], QPoint(60, 48))
        manual = ctrl.document.blocks[key]
        assert manual.code_fixed_width and manual.code_min_height == manual.height
        ctrl.begin_text(key)
        editor.setPlainText("x" * 600)
        assert ctrl.items[key].rect().width() == manual.width
        assert ctrl.items[key].rect().height() > manual.height
        qtbot.keyClick(view, Qt.Key.Key_Escape)
        assert ctrl.items[key].rect().height() == manual.height
        assert ctrl.document.blocks[key] == manual
        assert window.close()
        saved = repo.load_note(note)
        assert saved.blocks == (manual,)
        path = tmp_path / "code.dnotes"
        export_note(saved, path)
        other = import_note(path)[0].blocks[0]
        assert other.code_fixed_width and other.code_min_height == manual.height


def test_auto_code_live_reflow_and_rollback(qtbot):
    window = open_window(qtbot)
    ctrl = window.canvas.controller
    key = ctrl.add_text(QPointF(), code_language="plain")
    other = ctrl.add_text(QPointF(0, 100), "second")
    ctrl.switch_layout("auto")
    before = ctrl.items[other].pos()
    ctrl.begin_text(key)
    ctrl.editors[key].setPlainText("W" * 200)
    assert ctrl.items[other].pos().y() >= ctrl.items[key].rect().height()
    assert ctrl.snapshot(uuid4(), "note", None).auto_placements[1].y == ctrl.items[other].pos().y()
    ctrl.editors[key].finish_edit(False)
    assert ctrl.items[other].pos() == before


def test_untrusted_sizing_data():
    for heights in ([1], [True, 0], [1, float("nan")], [-1, 2], [51, 50], "invalid"):
        with pytest.raises(ValueError):
            parse_row_heights({"row_min_heights": heights}, 2, 100)
    for values in ({"code_min_height": 101}, {"code_fixed_width": 1}, {"code_min_height": -1}):
        with pytest.raises(ValueError):
            parse_code_size(values, 100)


def test_wrapped_content_sets_floor_when_shrinking_table(qtbot):
    window = open_window(qtbot)
    view = window.canvas
    ctrl = view.controller
    key = ctrl.add_table(QPointF(), (("需要自动换行" * 4, "x"), ("y", "z")))
    table = ctrl.table_item(key)
    before = table.heights
    origin = table.mapToScene(table.cell_rect((0, 0)).topRight() + QPointF(0, 14))
    drag(qtbot, view, origin, QPoint(-50, 0))
    assert table.heights[0] > before[0]
    assert table.heights[1] == before[1]
    assert ctrl.document.blocks[key].height == sum(table.heights)
    current = ctrl.document.blocks[key]
    grip = view._frame_handles()[1]["bottom"]
    pos = view.mapFromScene(grip)
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    qtbot.mouseMove(view.viewport(), pos=pos - QPoint(0, 80))
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=pos - QPoint(0, 80))
    assert ctrl.document.blocks[key] == current
    assert table.boundingRect().height() == current.height


def test_live_code_typing_undo_and_redo(qtbot):
    window = open_window(qtbot)
    view = window.canvas
    ctrl = view.controller
    key = ctrl.add_text(QPointF(), code_language="python")
    ctrl.begin_text(key)
    original = ctrl.items[key].rect()
    qtbot.keyClicks(view, "a" * 60)
    expanded = ctrl.items[key].rect()
    assert expanded.width() > original.width()
    ctrl.undo()
    assert ctrl.items[key].rect() == original
    ctrl.redo()
    assert ctrl.items[key].rect() == expanded
    ctrl.commit_edit()
    assert ctrl.document.blocks[key].width == expanded.width()
    ctrl.undo()
    assert ctrl.items[key].rect() == original
    ctrl.redo()
    assert ctrl.items[key].rect() == expanded
