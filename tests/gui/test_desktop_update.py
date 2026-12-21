import subprocess
import sys

from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication

from dnotes.platform.quick_note import QuickNoteServer
from dnotes.storage.repository import NoteRepository
from dnotes.ui.windows import WindowGroup


def test_topmost_preserves_partly_offscreen_geometry_and_other_window(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repository:
        group = WindowGroup(repository)
        window = group.restore()
        other = group.create({"tabs": []})
        qtbot.addWidget(window)
        qtbot.addWidget(other)
        desktop = window.screen().availableGeometry()
        other_geometry = other.geometry()
        for mode in ("full", "sticky"):
            window.set_mode(mode)
            window.move(desktop.left() - window.width() // 3, desktop.top() - 30)
            QApplication.processEvents()
            expected = window.geometry()
            assert not desktop.contains(window.frameGeometry())
            for enabled in (True, False, True, False):
                window.set_topmost(enabled)
                QApplication.processEvents()
                assert window.geometry() == expected
                assert other.geometry() == other_geometry
                assert bool(window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint) == enabled
        window.showMaximized()
        window.set_topmost(True)
        assert window.isMaximized()
        window.set_topmost(False)
        assert window.isMaximized()
        group.quit(window)


def test_arrow_collapses_menu_and_toolbars_and_restores_each_mode(qtbot, tmp_path, monkeypatch):
    with NoteRepository(tmp_path) as repository:
        group = WindowGroup(repository)
        window = group.restore()
        qtbot.addWidget(window)
        window.activateWindow()
        captured = []
        monkeypatch.setattr(window, "_start_capture", lambda *_: captured.append(True))
        window.shortcuts.update_bindings({"action:区域截图": "F8"}, False)
        QApplication.processEvents()
        initial_height = window.canvas.height()
        initial_geometry = window.geometry()
        header = window.workspace.y()
        qtbot.mouseClick(window._toolbar_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: window._toolbar_button._clip.isHidden())
        assert window._toolbar_button.isVisible()
        assert window._toolbar_button.accessibleName() == "展开菜单栏和工具栏"
        assert not window._window_toolbar.isVisible() and not window._capture_toolbar.isVisible()
        assert not window.menuBar().isVisible()
        assert window.workspace.tabs.isVisible() and window.workspace.sidebar.isVisible()
        assert window.canvas.height() == initial_height + header
        assert window.geometry() == initial_geometry
        window.canvas.setFocus()
        QApplication.processEvents()
        qtbot.keyClick(window.canvas, Qt.Key.Key_F8)
        qtbot.waitUntil(lambda: captured == [True])
        window.set_mode("sticky")
        assert window._capture_toolbar.isVisible() and window.menuBar().isVisible()
        window.set_mode("full")
        assert not window._capture_toolbar.isVisible()
        group.quit(window)

    with NoteRepository(tmp_path) as repository:
        group = WindowGroup(repository)
        reopened = group.restore()
        qtbot.addWidget(reopened)
        assert not reopened._capture_toolbar.isVisible() and not reopened.menuBar().isVisible()
        reopened.set_mode("sticky")
        assert reopened._capture_toolbar.isVisible()
        reopened.set_mode("full")
        qtbot.mouseClick(reopened._toolbar_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(reopened.menuBar().isVisible)
        assert reopened._window_toolbar.isVisible() and reopened._capture_toolbar.isVisible()
        assert reopened._toolbar_button.toolTip() == "收起菜单栏和工具栏"
        group.quit(reopened)


def test_sticky_reopen_floating_toggle_and_keyboard(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repository:
        group = WindowGroup(repository)
        window = group.restore()
        qtbot.addWidget(window)
        window.set_mode("sticky")
        qtbot.mouseClick(window._toolbar_button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: window._toolbar_button._clip.isHidden())
        assert not window.menuBar().isVisible() and not window.workspace.tabs.isVisible()
        assert not window.workspace.sidebar.isVisible()
        window.set_mode("full")
        assert window.menuBar().isVisible()
        window.set_mode("sticky")
        assert not window.menuBar().isVisible()
        group.quit(window)

    with NoteRepository(tmp_path) as repository:
        group = WindowGroup(repository)
        window = group.restore()
        qtbot.addWidget(window)
        assert window._mode == "sticky"
        button = window._toolbar_button
        for size in ((430, 320), (910, 510)):
            window.resize(*size)
            QApplication.processEvents()
            assert window.childAt(button.geometry().center()) is button
            viewport = window.canvas.viewport()
            assert viewport.rect().contains(viewport.mapFrom(window, button.geometry().bottomRight()))
            assert not window.menuBar().isVisible()
        button.setFocus()
        qtbot.keyClick(button, Qt.Key.Key_Space)
        qtbot.waitUntil(window.menuBar().isVisible)
        assert window._capture_toolbar.isVisible() and not window.workspace.tabs.isVisible()
        qtbot.keyClick(button, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: button._clip.isHidden())
        assert not window.menuBar().isVisible()
        group.quit(window)


def test_toggle_mid_animation_and_switch_modes_without_losing_content(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repository:
        group = WindowGroup(repository)
        window = group.restore()
        qtbot.addWidget(window)
        ctrl = window.canvas.controller
        key = ctrl.add_text(QPointF(15, 20), "entry")
        ctrl.begin_text(key)
        ctrl.editors[key].setPlainText("pending")
        button = window._toolbar_button
        QApplication.processEvents()
        height = window.canvas.height()
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        assert button._animation.duration() == 160
        button._animation.setCurrentTime(80)
        assert 0 < button._clip.height() < button._height
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(window.menuBar().isVisible)
        assert window.canvas.height() == height
        assert ctrl.editing == key and ctrl.editors[key].toPlainText() == "pending"
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        window.set_mode("sticky")
        assert window.menuBar().isVisible() and button._clip.isHidden()
        assert window.workspace.layout().contentsMargins().top() == 0
        window.set_mode("full")
        assert not window.menuBar().isVisible()
        group.quit(window)


def test_button_leaves_room_for_overflowing_tabs_and_empty_workspace(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repository:
        group = WindowGroup(repository)
        window = group.create({"tabs": [], "toolbars_collapsed": {"full": True}})
        qtbot.addWidget(window)
        button = window._toolbar_button
        assert button.isVisible() and window.canvas is None
        for i in range(7):
            window.workspace.create_note(f"long note title {i}")
        window.resize(520, 410)
        QApplication.processEvents()
        tabs = window.workspace.tabs
        assert tabs.mapTo(window, tabs.rect().topRight()).x() < button.x()
        assert window.childAt(button.geometry().center()) is button
        assert window.workspace.tabs.isVisible()
        qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(window.menuBar().isVisible)
        assert tabs.mapTo(window, tabs.rect().topRight()).x() == window.width() - 1
        group.quit(window)


def test_quick_note_on_cold_start_and_over_windows_named_pipe(qtbot, tmp_path):
    with NoteRepository(tmp_path) as repository:
        group = WindowGroup(repository)
        window = group.restore(new_note=True)
        qtbot.addWidget(window)
        first = window.workspace.active.id
        assert [note.id for note in repository.catalog()[1]] == [first]
        window.showMinimized()
        server = QuickNoteServer(repository.root, group.create_quick_note)
        try:
            assert server.isListening(), server.errorString()
            requests = [
                subprocess.Popen(
                    [sys.executable, "-m", "dnotes.main", "--new-note", "--data-dir", str(tmp_path)],
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
                for _ in range(2)
            ]
            try:
                qtbot.waitUntil(lambda: all(request.poll() is not None for request in requests), timeout=10000)
                assert [request.returncode for request in requests] == [0, 0]
            finally:
                for request in requests:
                    if request.poll() is None:
                        request.terminate()
                        request.wait(timeout=5)
            assert len(repository.catalog()[1]) == 3
            assert not window.isMinimized()
            assert window.workspace.active.id != first
            window.canvas.controller.add_text(QPointF(0, 0), "桌面速记内容")
        finally:
            server.close()
            group.quit(window)

    with NoteRepository(tmp_path) as repository:
        assert len(repository.catalog()[1]) == 3
        assert any(hit.kind == "text" for hit in repository.submit_search("桌面速记内容").result())
