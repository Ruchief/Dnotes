"""Dropped note archives, persistent library order and in-place renaming."""

from uuid import uuid4

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDrag, QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import QApplication, QMessageBox

from dnotes.domain.document import NoteSnapshot
from dnotes.domain.errors import DnotesError
from dnotes.services.note_format import export_note
from dnotes.storage.repository import NoteRepository
from dnotes.ui.main_window import MainWindow
from dnotes.ui.windows import WindowGroup
from dnotes.ui.workspace import RenameField


def opened(qtbot, repo):
    window = MainWindow(repo)
    qtbot.addWidget(window)
    window.show()
    window.activateWindow()
    QApplication.processEvents()
    return window


def files(window, target, point, *paths, accepted=True):
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
    at = target.mapTo(window, point)
    actions = Qt.DropAction.CopyAction | Qt.DropAction.MoveAction
    for cls in (QDragEnterEvent, QDragMoveEvent, QDropEvent):
        event = cls(QPointF(at) if cls == QDropEvent else at, actions, mime,
                    Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier)
        QApplication.sendEvent(window.windowHandle(), event)
        if not accepted:
            assert not event.isAccepted()
            return
        assert event.isAccepted() and event.dropAction() == Qt.DropAction.CopyAction


def children(tree, parent=None):
    parent = parent or tree.invisibleRootItem()
    return [parent.child(i).text(0) for i in range(parent.childCount())]


def test_drop_archives_on_folder_note_and_canvas(qtbot, tmp_path, monkeypatch):
    paths = [tmp_path / name for name in ("A.dnote", "B.DNOTES", "C.dnotes", "D.dnotes")]
    for path in paths:
        export_note(NoteSnapshot(uuid4(), "packaged name", 0, ()), path)
    with NoteRepository(tmp_path / "db") as repo:
        folder = repo.create_folder("Folder")
        window = opened(qtbot, repo)
        work = window.workspace
        tree = work.sidebar
        area = tree.viewport()
        first = tree.visualItemRect(tree.topLevelItem(0)).center()
        files(window, area, first, *paths[:2])
        assert work.active.title == "B" and work.active.folder_id == folder
        assert children(tree, tree.topLevelItem(0)) == ["A", "B"]
        target = tree.visualItemRect(tree.topLevelItem(0).child(0))
        files(window, area, target.topLeft() + QPoint(50, 3), paths[2])
        assert children(tree, tree.topLevelItem(0)) == ["C", "A", "B"]
        canvas = window.canvas.viewport()
        files(window, canvas, canvas.rect().center(), paths[3])
        assert work.active.title == "D" and work.active.folder_id is None
        assert all(path.exists() for path in paths)
        assert children(tree)[-1] == "D"
        bad = tmp_path / "bad.dnotes"
        bad.write_bytes(b"invalid")
        warnings = []
        monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(args[-1]))
        before = repo.library_items()
        files(window, area, first, bad)
        assert warnings and repo.library_items() == before
        files(window, area, first, tmp_path / "outside.txt", accepted=False)
        assert repo.library_items() == before
        assert window.close()


def test_drop_without_tabs_and_in_sticky_mode(qtbot, tmp_path):
    path = tmp_path / "Quick.dnotes"
    export_note(NoteSnapshot(uuid4(), "note", 0, ()), path)
    with NoteRepository(tmp_path / "db") as repo:
        window = opened(qtbot, repo)
        window.workspace.close_tab(0)
        assert not window.canvas
        page = window.workspace.empty
        files(window, page, page.rect().center(), path)
        assert window.workspace.active.title == "Quick"
        window.set_mode("sticky")
        canvas = window.canvas.viewport()
        files(window, canvas, canvas.rect().center(), path)
        assert len(repo.catalog()[1]) == 3
        assert window.close()


def test_mixed_order_invalid_drop_and_reopen(qtbot, tmp_path, monkeypatch):
    with NoteRepository(tmp_path) as repo:
        folder = repo.create_folder("Alpha")
        window = opened(qtbot, repo)
        work = window.workspace
        tree = work.sidebar
        name = work.active.title
        key = work.create_note("Last")
        window.canvas.controller.add_text(QPointF(), "pending")
        old = children(tree)
        assert old[0] == "Alpha"
        tree.setCurrentItem(work._note_items[key])
        source = tree.visualItemRect(tree.currentItem())
        tree._pressed_at = source.topLeft() + QPoint(25, 15)
        visible = tree.viewport().grab(source).toImage()

        class Drop:
            accepted = False

            def source(self):
                return tree

            def position(self):
                return QPointF(point)

            def acceptProposedAction(self):
                self.accepted = True

            def ignore(self):
                self.accepted = False

        def perform(drag, action):
            assert tree.dragged is tree.currentItem()
            assert drag.hotSpot() == QPoint(25, 15)
            assert tree.viewport().grab(source).toImage() != visible
            event = Drop()
            tree.dragMoveEvent(event)
            if event.accepted:
                assert tree._line is not None
                tree.dropEvent(event)
                return action
            return Qt.DropAction.IgnoreAction

        monkeypatch.setattr(QDrag, "exec", perform)
        point = source.center()
        tree.startDrag(Qt.DropAction.MoveAction)
        assert tree.dragged is None and children(tree) == old
        assert tree.viewport().grab(source).toImage() == visible
        point = tree.visualItemRect(tree.topLevelItem(0)).topLeft() + QPoint(35, 3)
        tree.startDrag(Qt.DropAction.MoveAction)
        assert children(tree) == ["Last", "Alpha", name]
        assert repo.load_note(key).blocks[0].text == "pending"
        work._move_item("folder", folder, None, 2)
        assert children(tree) == ["Last", name, "Alpha"]
        assert window.close()
    with NoteRepository(tmp_path) as repo:
        window = opened(qtbot, repo)
        assert children(window.workspace.sidebar) == ["Last", name, "Alpha"]
        assert window.close()


def test_rename_in_place_tab_folder_and_note(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repo:
        folder = repo.create_folder("folder")
        window = opened(qtbot, repo)
        work = window.workspace
        tree = work.sidebar
        tabs = work.tabs
        assert tabs.height() < 42
        note = work.create_note("name", folder)
        window.canvas.controller.add_text(QPointF(), "kept")

        def rename(widget, at, name, key=Qt.Key.Key_Return):
            qtbot.mouseDClick(widget, Qt.MouseButton.LeftButton, pos=at)
            qtbot.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=at)
            field = QApplication.focusWidget()
            assert isinstance(field, RenameField)
            assert field.selectedText() == field.text()
            field.setText(name)
            qtbot.keyClick(field, key)
            QApplication.processEvents()

        rename(tabs, tabs.tabRect(tabs.currentIndex()).center(), "New name")
        assert repo.load_note(note).title == work._note_items[note].text(0) == "New name"
        assert repo.load_note(note).blocks[0].text == "kept"
        rename(tree.viewport(), tree.visualItemRect(tree.topLevelItem(0)).center(), "Project")
        assert repo.catalog()[0][0].name == "Project"
        rename(tree.viewport(), tree.visualItemRect(work._note_items[note]).center(), "Updated")
        assert tabs.tabText(tabs.currentIndex()) == "Updated"
        rename(tabs, tabs.tabRect(tabs.currentIndex()).center(), "Canceled", Qt.Key.Key_Escape)
        assert repo.load_note(note).title == "Updated"
        assert window.close()


def test_invalid_insertion_rolls_back_move_and_import(tmp_path):
    with NoteRepository(tmp_path) as repo:
        folder = repo.create_folder("folder")
        note = NoteSnapshot(uuid4(), "note", 0, ())
        repo.save_snapshot(note)
        with pytest.raises(DnotesError):
            repo.move_note(note.id, folder, index=3)
        assert repo.load_note(note.id) == note
        with pytest.raises(DnotesError):
            repo.import_note(NoteSnapshot(uuid4(), "new", 0, ()), (), index=4)
        assert len(repo.catalog()[1]) == 1


def test_double_click_other_window_note_updates_open_tab(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repo:
        group = WindowGroup(repo)
        owner = group.restore()
        source = group.create({"tabs": []})
        qtbot.addWidget(owner)
        qtbot.addWidget(source)
        source.activateWindow()
        QApplication.processEvents()
        work = source.workspace
        note = owner.workspace.active.id
        item = work._note_items[note]
        tree = work.sidebar
        spot = tree.visualItemRect(item).center()
        qtbot.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=spot)
        assert work._pending_activation.isActive()
        qtbot.mouseDClick(tree.viewport(), Qt.MouseButton.LeftButton, pos=spot)
        qtbot.mouseRelease(tree.viewport(), Qt.MouseButton.LeftButton, pos=spot)
        field = QApplication.focusWidget()
        assert isinstance(field, RenameField)
        field.setText("Remote")
        field.clearFocus()
        assert not work._pending_activation.isActive()
        assert owner.workspace.tabs.tabText(0) == "Remote"
        assert owner.workspace._note_items[note].text(0) == "Remote"
        assert work._note_items[note].text(0) == "Remote"
        assert group.owner(note) is owner
        group.quit(source)
