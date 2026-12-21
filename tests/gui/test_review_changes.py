"""Regression coverage for the post-hand-test interaction changes."""

from ctypes import addressof
from ctypes.wintypes import MSG
from pathlib import Path
from uuid import uuid4

import pytest
from PySide6.QtCore import QByteArray, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QContextMenuEvent, QImage, QMouseEvent, QTextCursor
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog

from dnotes.domain.document import NoteSnapshot
from dnotes.services.note_format import export_note
from dnotes.storage.repository import NoteRepository
from dnotes.ui.main_window import MainWindow
from dnotes.ui.shortcuts import GLOBAL, ShortcutProfile
from dnotes.ui.windows import WindowGroup


def test_picture_corner_drag_is_proportional_and_one_undo(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    view = window.canvas
    controller = view.controller
    image = QImage(80, 40, QImage.Format.Format_RGB32)
    image.fill(QColor("orange"))
    block_id = controller.add_image(QPointF(), image)
    before = controller.document.blocks[block_id]
    position = view.mapFromScene(QPointF(80, 40))
    target = position + QPoint(40, 20)
    qtbot.mousePress(view.viewport(), Qt.MouseButton.LeftButton, pos=position)
    qtbot.mouseMove(view.viewport(), pos=target)
    qtbot.mouseRelease(view.viewport(), Qt.MouseButton.LeftButton, pos=target)
    after = controller.document.blocks[block_id]
    assert (after.x, after.y, after.width, after.height) == (0, 0, 120, 60)
    assert after.image == before.image
    assert controller.history.count() == 2
    controller.undo()
    assert controller.document.blocks[block_id] == before


def test_adaptive_transparent_text_and_context_format(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    view = window.canvas
    controller = view.controller
    qtbot.mouseDClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.mapFromScene(QPointF()))
    block_id = controller.editing
    editor = controller.editors[block_id]
    original = controller.document.blocks[block_id]
    assert original.adaptive_width and original.width < 120 and original.height < 40
    assert controller.items[block_id].brush().style() == Qt.BrushStyle.NoBrush
    assert view.backgroundBrush().color() == QColor("#fff8e5")
    editor.setPlainText("新建笔记文字" * 18 + "\n换行")
    assert editor.textWidth() > original.width and editor.boundingRect().height() > original.height
    cursor = editor.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(2, QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)

    point = view.mapFromScene(QPointF(8, 8))
    assert controller.block_at(view.mapToScene(point)) == block_id
    QApplication.sendEvent(view.viewport(), QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse, point, view.viewport().mapToGlobal(point),
    ))
    assert window._format_menu.isVisible()
    assert editor.textCursor().selectedText() == "新建"
    next(action for action in window._format_menu.actions() if action.text() == "加粗").trigger()
    window._format_menu.hide()
    controller.commit_edit()
    updated = controller.document.blocks[block_id]
    assert updated.rich_html is not None and "新建</span>" in updated.rich_html
    assert updated.width == 320
    controller.resize_selection(150)
    assert not controller.document.blocks[block_id].adaptive_width
    controller.begin_text(block_id)
    editor.setPlainText("较短")
    controller.commit_edit()
    assert controller.document.blocks[block_id].width == 150


def test_import_names_from_file_then_accepts_edited_title(qtbot, tmp_path, monkeypatch):
    source = tmp_path / "文件名.dnotes"
    export_note(NoteSnapshot(uuid4(), "包内旧名", 0, ()), source)
    with NoteRepository(tmp_path / "data") as repository:
        window = MainWindow(repository)
        qtbot.addWidget(window)
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(source), ""))

        def rename(*_, text):
            assert text == Path(source).stem
            return "修改后的标题", True

        monkeypatch.setattr(QInputDialog, "getText", rename)
        window._import_dnotes()
        assert window.workspace.active.title == "修改后的标题"
        window.close()


def test_shortcuts_rebind_persist_and_refuse_conflicts(qtbot, tmp_path, monkeypatch):
    with NoteRepository(tmp_path) as repository:
        window = MainWindow(repository)
        qtbot.addWidget(window)
        window.show()
        window.activateWindow()
        window.canvas.setFocus()
        QApplication.processEvents()
        key = "action:区域截图"
        assert window.shortcuts.sequences(key) == ("Ctrl+Alt+1",)
        assert not window.shortcuts.global_enabled
        with pytest.raises(ValueError, match="相同快捷键"):
            window.shortcuts.update_bindings({key: "Ctrl+S"}, False)
        assert not repository.settings("ui/shortcuts")
        fired = []
        monkeypatch.setattr(window._capture, "capture_region", lambda: fired.append(True))
        window.shortcuts.update_bindings({key: "F8", "canvas.undo": "F7"}, False)
        assert window._shortcut_actions[key].shortcut().toString() == "F8"
        assert repository.settings("ui/shortcuts")["bindings"][key] == "F8"
        window.canvas.controller.add_text(QPointF())
        qtbot.keyClick(window.canvas, Qt.Key.Key_F7)
        assert not window.canvas.controller.document.blocks
        qtbot.keyClick(window.canvas, Qt.Key.Key_F8)
        assert fired == [True]
        window.close()
        reopened = MainWindow(repository)
        qtbot.addWidget(reopened)
        assert reopened.shortcuts.sequences(key) == ("F8",)
        reopened.close()


def test_detach_merge_preserve_live_canvas_and_reopen_window_groups(qtbot, tmp_path, monkeypatch):
    with NoteRepository(tmp_path) as repository:
        group = WindowGroup(repository)
        first = group.restore()
        qtbot.addWidget(first)
        note_id = first.workspace.create_note("可拆分页签")
        session = first.workspace.active
        session.canvas.controller.add_text(QPointF(), "保留未保存修改")
        second = group.detach(first, note_id)
        qtbot.addWidget(second)
        assert second.workspace.active is session and session.autosave.dirty
        first.workspace.open_note(note_id)
        assert note_id not in first.workspace.sessions
        target = first.workspace.tabs
        monkeypatch.setattr(QApplication, "widgetAt", lambda *_: target)
        group.drop(second, note_id, target.mapToGlobal(target.rect().center()))
        assert first.workspace.active is session and group.windows == [first]
        assert session.canvas.controller.history.canUndo()
        detached = group.detach(first, note_id)
        qtbot.addWidget(detached)
        group.quit(detached)
        assert not group.windows

    with NoteRepository(tmp_path) as repository:
        restored = WindowGroup(repository)
        primary = restored.restore()
        for window in restored.windows:
            qtbot.addWidget(window)
        assert len(restored.windows) == 2
        assert restored.owner(note_id) is not primary
        assert next(iter(restored.owner(note_id).canvas.controller.document.blocks.values())).text == "保留未保存修改"
        restored.merge(restored.owner(note_id))
        assert restored.owner(note_id) is primary
        restored.quit(primary)


def test_dragging_tab_out_of_bar_emits_original_tab(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repository:
        group = WindowGroup(repository)
        window = group.restore()
        qtbot.addWidget(window)
        note_id = window.workspace.create_note("拖出测试")
        tabs = window.workspace.tabs
        start = tabs.tabRect(tabs.currentIndex()).center()
        end = QPoint(start.x(), -80)
        tabs.drop_outside.disconnect()
        dropped = []
        tabs.drop_outside.connect(lambda key, _: dropped.append(key))
        qtbot.mousePress(tabs, Qt.MouseButton.LeftButton, pos=start)
        QApplication.sendEvent(tabs, QMouseEvent(
            QMouseEvent.Type.MouseMove, QPointF(end), QPointF(tabs.mapToGlobal(end)),
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        ))
        qtbot.mouseRelease(tabs, Qt.MouseButton.LeftButton, pos=end)
        assert dropped == [note_id]
        group.quit(window)


def test_global_hotkey_requires_opt_in_and_handles_windows_notification(qapp, monkeypatch):
    profile = ShortcutProfile()
    hotkey = profile._hotkey
    registrations, fired = [], []
    monkeypatch.setattr(hotkey, "register", lambda *args: registrations.append(args) or True)
    monkeypatch.setattr(hotkey, "unregister", lambda *_: True)
    profile.global_capture.connect(lambda: fired.append(True))
    assert not profile.global_enabled and not registrations
    with pytest.raises(ValueError, match="修饰键"):
        profile.update_bindings({GLOBAL: "F9"}, True)
    try:
        profile.update_bindings({GLOBAL: "Ctrl+Shift+F9"}, True)
        assert registrations
        message = MSG()
        message.message, message.wParam = 0x0312, hotkey.ID
        assert hotkey.nativeEventFilter(QByteArray(b"windows_dispatcher_MSG"), addressof(message)) == (True, 0)
        assert fired == [True]
    finally:
        profile.close()


def test_capture_hides_and_restores_all_dnotes_windows(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repository:
        group = WindowGroup(repository)
        first = group.restore()
        note_id = first.workspace.create_note("另一个窗口")
        second = group.detach(first, note_id)
        for window in (first, second):
            qtbot.addWidget(window)
        first._capture.capture_region()
        assert not first.isVisible() and not second.isVisible()
        first._capture._restore()
        assert first.isVisible() and second.isVisible()
        group.quit(first)
