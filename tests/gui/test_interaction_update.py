"""Canvas, taskbar and sidebar feedback after rc5."""

import ctypes
from uuid import uuid4

import pytest
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QDrag, QImage, QTextCursor
from PySide6.QtWidgets import QApplication, QColorDialog

from dnotes.domain.table import parse_cell_styles
from dnotes.services.note_format import export_note, import_note
from dnotes.storage.repository import NoteRepository
from dnotes.ui.main_window import MainWindow
from dnotes.ui.table_editor import TableEditor

LEFT = Qt.MouseButton.LeftButton
RIGHT = Qt.MouseButton.RightButton
CTRL = Qt.KeyboardModifier.ControlModifier


def opened(qtbot, repository=None):
    window = MainWindow(repository)
    qtbot.addWidget(window)
    window.show()
    window.activateWindow()
    QApplication.processEvents()
    return window


def click_menu(qtbot, window, point, label, *, table=True):
    view = window.canvas
    pos = view.mapFromScene(point)
    viewport = view.viewport()
    qtbot.mouseClick(viewport, RIGHT, pos=pos)
    QApplication.sendEvent(viewport, QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse, pos, viewport.mapToGlobal(pos),
    ))
    menu = view._cell_menu if table else window._format_menu
    qtbot.waitUntil(menu.isVisible)
    action = next(a for a in menu.actions() if a.text() == label)
    qtbot.mouseClick(menu, LEFT, pos=menu.actionGeometry(action).center())
    QApplication.processEvents()


def test_live_topmost_never_hides_or_recreates_a_window(qtbot):
    class Events(QObject):
        def eventFilter(self, obj, event):
            if event.type() in (QEvent.Type.Hide, QEvent.Type.Show, QEvent.Type.WinIdChange):
                changes.append(event.type())
            return False

    window = opened(qtbot)
    changes = []
    events = Events(window)
    window.installEventFilter(events)
    window.windowHandle().installEventFilter(events)
    handle = window.winId()
    for enabled in (True, False, True, False):
        window._topmost_action.trigger()
        QApplication.processEvents()
        assert window.winId() == handle and window.isVisible()
        exstyle = ctypes.windll.user32.GetWindowLongW(ctypes.c_void_p(handle), -20)
        assert bool(exstyle & 0x8) == enabled  # WS_EX_TOPMOST
        assert not changes


def test_empty_frame_selection_and_batch_format(qtbot):
    window = opened(qtbot)
    view = window.canvas
    ctrl = view.controller
    pos = view.mapFromScene(QPointF())
    qtbot.mouseDClick(view.viewport(), LEFT, pos=pos)
    qtbot.mouseRelease(view.viewport(), LEFT, pos=pos)
    assert ctrl.editing and not ctrl.snapshot(uuid4(), "draft", None).blocks
    qtbot.mouseClick(view.viewport(), LEFT, pos=pos + QPoint(-100, -20))
    assert not ctrl.document.blocks and not ctrl.history.count()
    a = ctrl.add_text(QPointF(), "第一段")
    b = ctrl.add_text(QPointF(-150, -80), "第二段")
    t = ctrl.add_table(QPointF(110, 60), (("原样",),))
    ctrl.set_selection({a, b, t})
    click_menu(qtbot, window, QPointF(10, 10), "加粗", table=False)
    assert ctrl.selection == {a, b, t} and not ctrl.document.blocks[t].cell_styles
    assert all("font-weight: 700" in ctrl.document.blocks[i].rich_html for i in (a, b))
    ctrl.undo()
    assert all(not ctrl.document.blocks[i].rich_html for i in (a, b))
    ctrl.begin_text(a)
    editor = ctrl.editors[a]
    cursor = editor.textCursor()
    cursor.select(QTextCursor.SelectionType.Document)
    editor.setTextCursor(cursor)
    qtbot.mouseClick(view.viewport(), LEFT, pos=pos + QPoint(0, -150))
    assert ctrl.editing is None and not editor.textCursor().hasSelection()


@pytest.mark.parametrize("first,second", [(LEFT, RIGHT), (RIGHT, LEFT)])
def test_small_image_move_then_chord_pans_without_moving_block(qtbot, first, second):
    window = opened(qtbot)
    view = window.canvas
    ctrl = view.controller
    image = QImage(64, 64, QImage.Format.Format_RGB32)
    image.fill(QColor("red"))
    ctrl.add_image(QPointF(), image)
    block = ctrl.selected_picture()
    start = view.mapFromScene(QPointF(15, 15))
    end = start + QPoint(3, 1)
    viewport = view.viewport()
    qtbot.mousePress(viewport, LEFT, pos=start)
    qtbot.mouseMove(viewport, pos=end)
    assert ctrl.items[block].pos() == QPointF(3, 1)
    qtbot.mouseRelease(viewport, LEFT, pos=end)
    before = ctrl.document.state()
    old = view.mapToScene(start)
    qtbot.mousePress(viewport, first, pos=start)
    qtbot.mousePress(viewport, second, pos=start)
    end = start + QPoint(60, 20)
    qtbot.mouseMove(viewport, pos=end)
    qtbot.mouseRelease(viewport, second, pos=end)
    qtbot.mouseRelease(viewport, first, pos=end)
    assert view.mapToScene(end) == old
    assert ctrl.document.state() == before and ctrl.selection == {block}
    assert view._suppress_context


def test_grid_renders_on_canvas_at_multiple_scales_and_in_auto(qtbot):
    window = opened(qtbot)
    view = window.canvas
    for mode, scale in (("free", 1), ("grid", 0.25), ("auto", 2)):
        view.controller.switch_layout(mode)
        view.resetTransform()
        view.scale(scale, scale)
        view.centerOn(-20, -30)
        for enabled in (True, False):
            window._grid_action.setChecked(enabled)
            image = view.viewport().grab().toImage()
            row = image.height() // 2
            colors = {image.pixelColor(x, y).name() for x in range(25, 125) for y in range(row, row + 20)}
            assert ("#dfd2ae" in colors) == enabled
            assert "#fff8e5" in colors


def test_inline_cell_snapshot_cancel_commit_and_layer(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repo:
        window = opened(qtbot, repo)
        view = window.canvas
        ctrl = view.controller
        note = window.workspace.active.id
        text = ctrl.add_text(QPointF(), "top")
        table = ctrl.add_table(QPointF(), (("old", "b"), ("c", "d")))
        point = QPointF(20, 12)
        pos = view.mapFromScene(point)
        qtbot.mouseDClick(view.viewport(), LEFT, pos=pos)
        qtbot.mouseRelease(view.viewport(), LEFT, pos=pos)
        assert ctrl.editors[table].textCursor().selectedText() == "old"
        qtbot.keyClicks(view, "new")
        assert ctrl.snapshot(note, "test", None).blocks[1].table_rows[0][0] == "new"
        qtbot.keyClick(view, Qt.Key.Key_Escape)
        assert ctrl.document.blocks[table].table_rows[0][0] == "old"
        qtbot.mouseDClick(view.viewport(), LEFT, pos=pos)
        qtbot.mouseRelease(view.viewport(), LEFT, pos=pos)
        qtbot.keyClicks(view, "new")
        qtbot.keyClick(view, Qt.Key.Key_Return)
        assert ctrl.editing is None and ctrl.document.blocks[table].table_rows[0][0] == "new"
        ctrl.undo()
        assert ctrl.document.blocks[table].table_rows[0][0] == "old"
        ctrl.redo()
        click_menu(qtbot, window, point, "置于文字底部")
        assert ctrl.block_at(point) == text
        ctrl.undo()
        assert ctrl.block_at(point) == table
        ctrl.redo()
        assert window.close()
        saved = repo.load_note(note)
        assert [b.id for b in saved.blocks] == [table, text]
        assert saved.blocks[0].table_rows[0][0] == "new"


def test_ctrl_select_style_structure_and_export(qtbot, tmp_path, monkeypatch):
    with NoteRepository(tmp_path) as repo:
        window = opened(qtbot, repo)
        view = window.canvas
        ctrl = view.controller
        note = window.workspace.active.id
        block = ctrl.add_table(QPointF(), (("a", "b", "c"), ("d", "e", "f")))
        table = ctrl.table_item(block)

        def pos(r, c):
            return view.mapFromScene(table.cell_rect((r, c)).center())

        qtbot.mouseClick(view.viewport(), LEFT, CTRL, pos=pos(0, 2))
        qtbot.mousePress(view.viewport(), LEFT, CTRL, pos=pos(0, 0))
        qtbot.mouseMove(view.viewport(), pos=pos(1, 1))
        qtbot.mouseRelease(view.viewport(), LEFT, CTRL, pos=pos(1, 1))
        expected = {(0, 0), (0, 1), (1, 0), (1, 1), (0, 2)}
        assert table.selected_cells == expected
        point = QPointF(12, 10)
        click_menu(qtbot, window, point, "加粗")
        assert set(table.styles) == expected and all(s.bold for s in table.styles.values())
        ctrl.undo()
        assert not table.styles
        ctrl.redo()
        monkeypatch.setattr(QColorDialog, "getColor", lambda *_: QColor("#1274ff"))
        click_menu(qtbot, window, point, "文字颜色…")
        assert all(s.color == "#1274ff" for s in table.styles.values())

        def edit(dialog):
            dialog.grid.setCurrentCell(0, 0)
            dialog._add_row()
            dialog._delete_column()
            return 1

        monkeypatch.setattr(TableEditor, "exec", edit)
        click_menu(qtbot, window, point, "编辑表格结构…")
        assert set(table.styles) == {(0, 0), (0, 1), (2, 0)}
        styles = ctrl.document.blocks[block].cell_styles
        assert window.close()
        saved = repo.load_note(note)
        assert saved.blocks[0].cell_styles == styles
        archive = tmp_path / "cell.dnotes"
        export_note(saved, archive)
        assert import_note(archive)[0].blocks[0].cell_styles == styles


@pytest.mark.parametrize("data", [
    [{"row": 1, "column": 0}], [{"row": 0, "column": 0, "color": "invalid"}],
    [{"row": 0, "column": 0, "size": float("nan")}], [{"row": 0, "column": 0}] * 2,
])
def test_bad_cell_styles_are_rejected(data):
    with pytest.raises(ValueError):
        parse_cell_styles(data, (("a",),))


def test_sidebar_drag_feedback_nesting_and_root_drop(qtbot, tmp_path, monkeypatch):
    with NoteRepository(tmp_path) as repo:
        first = repo.create_folder("A")
        second = repo.create_folder("B")
        window = opened(qtbot, repo)
        workspace = window.workspace
        tree = workspace.sidebar
        note = workspace.active.id
        window.canvas.controller.add_text(QPointF(), "unsaved")

        class Drop:
            accepted = False

            def source(self):
                return tree

            def position(self):
                return QPointF(tree.visualItemRect(target).center())

            def acceptProposedAction(self):
                self.accepted = True

            def ignore(self):
                self.accepted = False

        def simulate_drag(drag, action):
            event = Drop()
            assert drag.mimeData().hasFormat("application/x-dnotes-tree-item")
            if target is None:
                assert tree.root_drop.isVisible()
                tree.root_drop.dragEnterEvent(event)
                assert event.accepted
                tree.root_drop.dropEvent(event)
            else:
                tree.dragEnterEvent(event)
                tree.dragMoveEvent(event)
                assert event.accepted and tree._hover is target
                qtbot.waitUntil(lambda: tree._fade.currentValue() > 25)
                tree.viewport().grab()
                tree.dropEvent(event)
            assert event.accepted
            return action

        monkeypatch.setattr(QDrag, "exec", simulate_drag)
        target = tree.topLevelItem(1)
        tree.setCurrentItem(workspace._note_items[note])
        tree.startDrag(Qt.DropAction.MoveAction)
        assert workspace.active.folder_id == second
        assert repo.load_note(note).blocks[0].text == "unsaved"
        target = tree.topLevelItem(0)
        tree.setCurrentItem(tree.topLevelItem(1))
        tree.startDrag(Qt.DropAction.MoveAction)
        assert next(f for f in repo.catalog()[0] if f.id == second).parent_id == first
        tree.dragged = tree.topLevelItem(0)
        assert not tree.can_move_to(tree.dragged.child(0))
        tree.dragged = None
        tree.setCurrentItem(workspace._note_items[note])
        target = None
        tree.startDrag(Qt.DropAction.MoveAction)
        assert repo.load_note(note).folder_id is None
        assert not tree.root_drop.isVisible()
        assert window.close()
