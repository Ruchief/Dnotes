"""M1-3 workspace workflows with isolated real SQLite databases."""

import sqlite3
from concurrent.futures import Future
from ctypes import WinDLL
from ctypes.wintypes import HWND, UINT
from uuid import uuid4

import pytest
from PySide6.QtCore import QPointF, QObject, Qt
from PySide6.QtWidgets import QInputDialog, QMessageBox, QWidget

from dnotes.domain.document import NoteSnapshot
from dnotes.platform.windows_capture import physical_cursor_position
from dnotes.services.autosave import NoteAutosave
from dnotes.storage.repository import NoteRepository
from dnotes.ui.main_window import MainWindow


def open_window(qtbot, repository):
    window = MainWindow(repository)
    qtbot.addWidget(window)
    window.show()
    return window


def test_modes_tabs_folder_navigation_and_restart(qtbot, monkeypatch, tmp_path):
    with NoteRepository(tmp_path) as repository:
        window = open_window(qtbot, repository)
        workspace = window.workspace
        default = workspace.active.id
        folder = repository.create_folder("项目")
        nested = repository.create_folder("摘录", folder)
        workspace.refresh_tree()
        folder_item = workspace.sidebar.topLevelItem(0)
        assert folder_item.text(0) == "项目"
        workspace.sidebar.setCurrentItem(folder_item.child(0))
        monkeypatch.setattr(QInputDialog, "getText", lambda *_, **_kw: ("读书笔记", True))
        workspace.prompt_note()
        note = workspace.active.id
        assert workspace.active.folder_id == nested
        assert workspace.tabs.count() == 2

        canvas = window.canvas
        canvas.controller.add_text(QPointF(-150, -20), "待保存文字")
        canvas.controller.switch_layout("auto")
        window.set_opacity(0.15)
        window.set_topmost(True)
        assert abs(window.windowOpacity() - 0.4) < 0.01
        window.set_mode("sticky")
        assert not workspace.sidebar.isVisible() and not workspace.tabs.isVisible()
        assert window.canvas is canvas
        assert canvas.controller.document.layout_mode == "auto"
        assert workspace.active.autosave.dirty
        assert window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
        window.set_mode("full")
        assert workspace.sidebar.isVisible() and workspace.tabs.isVisible()
        assert workspace.sidebar.currentItem().text(0) == "摘录"

        workspace.rename_note(note, "修订笔记")
        workspace.move_note(note, folder)
        assert workspace.tabs.tabText(workspace.tabs.currentIndex()) == "修订笔记"
        assert repository.load_note(note).folder_id == folder
        workspace.close_tab(workspace.tabs.currentIndex())
        assert workspace.active.id == default
        assert repository.load_note(note).title == "修订笔记"
        workspace.open_note(note)
        assert workspace.active.id == note
        workspace.tabs.moveTab(1, 0)
        qtbot.waitUntil(lambda: (repository.settings("window/workspace") or {}).get("active") == str(note))
        qtbot.waitUntil(lambda: repository.settings("window/workspace")["tabs"][0] == str(note))
        assert window.close()

    with NoteRepository(tmp_path) as repository:
        reopened = open_window(qtbot, repository)
        assert reopened.workspace.tabs.count() == 2
        assert reopened.workspace.tabs.tabData(0) == note
        assert reopened.workspace.active.id == note
        assert reopened.canvas.controller.document.layout_mode == "auto"
        assert list(reopened.canvas.controller.document.blocks.values())[0].text == "待保存文字"
        assert reopened.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
        assert abs(reopened.windowOpacity() - 0.4) < 0.01
        reopened.move(-40_000, -40_000)
        reopened.ensure_visible_geometry()
        assert reopened.screen().availableGeometry().intersects(reopened.frameGeometry())
        assert reopened.close()


def test_manual_save_checkpoints_draft_and_cancel_restores_saved_content(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repository:
        window = open_window(qtbot, repository)
        session = window.workspace.active
        controller = window.canvas.controller
        block = controller.add_text(QPointF(0, 0), "原文字")
        qtbot.mouseDClick(window.canvas.viewport(), Qt.MouseButton.LeftButton,
                          pos=window.canvas.mapFromScene(QPointF(10, 10)))
        editor = controller.editors[block]
        editor.setPlainText("正在编辑")
        window.activateWindow()
        window.canvas.setFocus()
        qtbot.keyClick(window.canvas, Qt.Key.Key_S, Qt.KeyboardModifier.ControlModifier)
        qtbot.waitUntil(lambda: not session.autosave.dirty)
        saved = repository.load_note(session.id)
        assert saved.blocks[0].text == "正在编辑"
        assert controller.editing == block
        assert controller.document.blocks[block].text == "原文字"

        qtbot.keyClick(window.canvas, Qt.Key.Key_Escape)
        assert session.autosave.dirty
        qtbot.waitUntil(lambda: not session.autosave.dirty, timeout=2500)
        restored = repository.load_note(session.id)
        assert restored.blocks[0].text == "原文字" and restored.revision > saved.revision
        assert window.close()


def test_failed_save_keeps_window_and_draft_until_retry(qtbot, monkeypatch, tmp_path):
    with NoteRepository(tmp_path) as repository:
        window = open_window(qtbot, repository)
        session = window.workspace.active
        session.canvas.controller.add_text(QPointF(0, 0), "初始")
        assert session.autosave.flush()
        old = repository.load_note(session.id)
        session.canvas.controller.add_text(QPointF(0, 50), "新内容")

        def fail(*_args):
            raise sqlite3.OperationalError("injected disk error")

        with monkeypatch.context() as patch:
            patch.setattr(repository, "_write_block", fail)
            patch.setattr(QMessageBox, "warning", lambda *_: QMessageBox.StandardButton.Cancel)
            assert not window.close()
            assert window.isVisible()
            assert session.autosave.dirty
            assert repository.load_note(session.id) == old
        assert window.close()
        assert len(repository.load_note(session.id).blocks) == 2


def test_autosave_limits_continuous_edits_and_coalesces_waiting_snapshots(qtbot):
    parent = QObject()
    pending = []
    note_id = uuid4()
    revision = 0

    def snapshot():
        return NoteSnapshot(note_id, "test", revision, ())

    def submit(note):
        future = Future()
        pending.append((note.revision, future))
        return future

    command = NoteAutosave(snapshot, submit, parent, debounce_ms=250, deadline_ms=120)
    for revision in range(1, 8):
        command.modified()
        qtbot.wait(25)
    assert len(pending) == 1
    assert pending[0][0] < revision
    command.request()
    pending[0][1].set_result(True)
    qtbot.waitUntil(lambda: len(pending) == 2)
    assert command.dirty
    assert pending[1][0] == revision
    pending[1][1].set_result(True)
    qtbot.waitUntil(lambda: not command.dirty)


def test_delete_folder_reports_impact_and_closes_only_its_notes(qtbot, monkeypatch, tmp_path):
    with NoteRepository(tmp_path) as repository:
        window = open_window(qtbot, repository)
        workspace = window.workspace
        root_note = workspace.active.id
        folder = repository.create_folder("外层")
        inner = repository.create_folder("内层", folder)
        note = workspace.create_note("留档", inner)
        assert repository.folder_contents(folder) == (1, (note,))
        seen = []

        def confirm(_parent, _title, message, *_buttons):
            seen.append(message)
            return QMessageBox.StandardButton.Yes

        monkeypatch.setattr(QMessageBox, "question", confirm)
        workspace.sidebar.setCurrentItem(workspace.sidebar.topLevelItem(0))
        workspace.prompt_delete_folder()
        assert "1 个子文件夹和 1 篇笔记" in seen[0]
        assert workspace.tabs.count() == 1 and workspace.active.id == root_note
        assert repository.load_note(note) is None
        assert repository.catalog()[0] == ()
        assert window.close()


def test_pinned_window_stays_above_an_ordinary_windows_window(qtbot):
    try:
        physical_cursor_position()
    except PermissionError:
        pytest.skip("Windows session cannot access the interactive input desktop")
    window = MainWindow()
    regular = QWidget()
    qtbot.addWidget(window)
    qtbot.addWidget(regular)
    window.show()
    regular.setGeometry(window.geometry())
    regular.show()
    window.set_topmost(True)
    regular.raise_()
    regular.activateWindow()

    get_window = WinDLL("user32").GetWindow
    get_window.argtypes = [HWND, UINT]
    get_window.restype = HWND

    def above(first, second):
        hwnd = int(second.winId())
        target = int(first.winId())
        seen = set()
        while hwnd and hwnd not in seen:
            seen.add(hwnd)
            hwnd = get_window(hwnd, 3)  # GW_HWNDPREV walks toward the top.
            if hwnd == target:
                return True
        return False

    qtbot.waitUntil(lambda: above(window, regular))
    window.set_topmost(False)
    regular.raise_()
    qtbot.waitUntil(lambda: above(regular, window))
