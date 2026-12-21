"""Mouse interaction and paint regressions reported after rc3."""

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QContextMenuEvent, QImage, QRegion, QTextCursor
from PySide6.QtWidgets import QApplication, QColorDialog, QFontDialog, QInputDialog, QTabBar, QToolButton

from dnotes.storage.repository import NoteRepository
from dnotes.ui.main_window import MainWindow


class PaintRecorder(QObject):
    def __init__(self):
        super().__init__()
        self.region = QRegion()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Paint:
            self.region |= event.region()
        return False


def test_image_drag_repaints_old_and_new_corners_before_release(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    view = window.canvas
    view.scale(0.75, 0.75)
    image = QImage(80, 40, QImage.Format.Format_RGB32)
    image.fill(QColor("orange"))
    view.controller.add_image(QPointF(), image)
    viewport = view.viewport()
    recorder = PaintRecorder()
    viewport.installEventFilter(recorder)
    origin = view.mapFromScene(QPointF(40, 20))
    qtbot.mousePress(viewport, Qt.MouseButton.LeftButton, pos=origin)
    QApplication.processEvents()
    for delta in (QPoint(100, 50), QPoint(-77, -63)):
        old = view._picture_handles()[1]
        recorder.region = QRegion()
        qtbot.mouseMove(viewport, pos=origin + delta)
        new = view._picture_handles()[1]
        assert old != new
        expected = QRegion()
        for corner in old + new:
            point = view.mapFromScene(corner)
            expected |= QRect(point.x() - 4, point.y() - 4, 9, 9)
        qtbot.waitUntil(lambda: expected.subtracted(recorder.region).isEmpty(), timeout=1000)
    qtbot.mouseRelease(viewport, Qt.MouseButton.LeftButton, pos=origin + delta)


def click_format(qtbot, window, label):
    view = window.canvas
    point = view.mapFromScene(QPointF(10, 10))
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.RightButton, pos=point)
    QApplication.sendEvent(view.viewport(), QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse, point, view.viewport().mapToGlobal(point),
    ))
    menu = window._format_menu
    qtbot.waitUntil(menu.isVisible)
    action = next(action for action in menu.actions() if action.text() == label)
    qtbot.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
    QApplication.processEvents()


def test_right_click_formats_whole_block_or_selected_range_after_focus_change(qtbot, tmp_path, monkeypatch):
    with NoteRepository(tmp_path) as repository:
        window = MainWindow(repository)
        qtbot.addWidget(window)
        window.show()
        window.activateWindow()
        controller = window.canvas.controller
        note_id = window.workspace.active.id
        block = controller.add_text(QPointF(), "整段文字", adaptive=True)
        editor = controller.editors[block]
        QApplication.processEvents()
        try:
            click_format(qtbot, window, "加粗")
            assert "font-weight: 700" in editor.rich_fragment()
            cursor = editor.textCursor()
            cursor.setPosition(2)
            cursor.setPosition(4, QTextCursor.MoveMode.KeepAnchor)
            editor.setTextCursor(cursor)

            def choose_color(*args):
                editor.clearFocus()
                assert controller.editing == block
                return QColor("#bb4433")

            monkeypatch.setattr(QColorDialog, "getColor", choose_color)
            click_format(qtbot, window, "文字颜色…")
            controller.commit_edit()
            assert editor.toPlainText() == "整段文字"
        finally:
            window.close()
        saved = repository.load_note(note_id).blocks[0].rich_html
        assert "color: #bb4433" in saved and "文字</span>" in saved
        assert "整段</span>" in saved
        reopened = MainWindow(repository)
        qtbot.addWidget(reopened)
        try:
            editor = reopened.canvas.controller.editors[block]
            assert editor.toPlainText() == "整段文字"
            assert "color: #bb4433" in editor.rich_fragment()
        finally:
            reopened.close()


def test_font_dialog_applies_size_only_to_selected_text(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    controller = window.canvas.controller
    block = controller.add_text(QPointF(), "选区其余", adaptive=True)
    controller.begin_text(block)
    editor = controller.editors[block]
    cursor = editor.textCursor()
    cursor.setPosition(0)
    cursor.setPosition(2, QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)

    def choose_size():
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QFontDialog):
            font = dialog.currentFont()
            font.setPointSize(22)
            dialog.setCurrentFont(font)
            dialog.accept()

    timer = QTimer(window)
    timer.timeout.connect(choose_size)
    timer.start(50)
    try:
        click_format(qtbot, window, "字体和字号…")
    finally:
        timer.stop()
    controller.commit_edit()
    markup = controller.document.blocks[block].rich_html
    assert "font-size: 22pt" in markup and "选区</span>其余" in markup


def test_sidebar_actions_and_reordered_tab_close(qtbot, tmp_path, monkeypatch):
    with NoteRepository(tmp_path) as repository:
        window = MainWindow(repository)
        qtbot.addWidget(window)
        window.show()
        workspace = window.workspace
        try:
            original = workspace.active.id
            monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("侧栏新建", True))
            button = next(b for b in workspace.findChildren(QToolButton) if b.text() == "新建笔记")
            qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
            assert workspace.active.title == "侧栏新建"
            workspace.tabs.moveTab(1, 0)
            close = workspace.tabs.tabButton(0, QTabBar.ButtonPosition.RightSide)
            qtbot.mouseClick(close, Qt.MouseButton.LeftButton)
            assert workspace.active.id == original and workspace.tabs.count() == 1
        finally:
            window.close()
