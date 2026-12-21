"""T04 coverage for the rich text, source code and table editing entry points."""

from PySide6.QtCore import QMimeData, QPointF, Qt
from PySide6.QtGui import QAction, QFontInfo, QTextCursor
from PySide6.QtWidgets import QApplication, QInputDialog

from dnotes.domain.rich_text import sanitize_html
from dnotes.storage.repository import NoteRepository
from dnotes.ui.main_window import MainWindow
from dnotes.ui.table_editor import TableEditor


def find_action(window, title):
    return next(action for action in window.findChildren(QAction) if action.text() == title)


def test_code_insert_highlight_copy_and_restart(qtbot, tmp_path, monkeypatch):
    with NoteRepository(tmp_path) as repository:
        window = MainWindow(repository)
        qtbot.addWidget(window)
        window.show()
        monkeypatch.setattr(QInputDialog, "getItem", lambda *_: ("Python", True))
        find_action(window, "代码块…").trigger()
        controller = window.canvas.controller
        block_id = controller.editing
        editor = controller.editors[block_id]
        source = "raise RuntimeError('source only')\nprint('未执行')"
        editor.setPlainText(source)
        editor._highlighter.rehighlight()
        assert editor.document().firstBlock().layout().formats()
        assert QFontInfo(editor.font()).fixedPitch()
        copies = []

        class Clipboard:
            def setText(self, text):
                copies.append(text)

        monkeypatch.setattr(QApplication, "clipboard", staticmethod(Clipboard))
        cursor = editor.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        editor.setTextCursor(cursor)
        qtbot.keyClick(window.canvas, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        assert copies == [source]
        qtbot.keyClick(window.canvas, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
        snapshot = controller.document.blocks[block_id]
        assert snapshot.text == source and snapshot.code_language == "python"
        assert snapshot.rich_html is None
        qtbot.keyClick(window.canvas, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        assert copies == [source, source]
        note_id = window.workspace.active.id
        assert window.close()

    with NoteRepository(tmp_path) as repository:
        snapshot = repository.load_note(note_id)
        assert snapshot.blocks[0].kind == "code"
        assert snapshot.blocks[0].text == source
        assert snapshot.blocks[0].code_language == "python"


def test_tsv_excel_paste_and_table_edit_are_undoable(qtbot, tmp_path, monkeypatch):
    with NoteRepository(tmp_path) as repository:
        window = MainWindow(repository)
        qtbot.addWidget(window)
        window.show()
        data = QMimeData()
        data.setText('姓名\t说明\r\n李四\t"带有\t制表符\n和换行"\r\n')

        class Clipboard:
            def mimeData(self):
                return data

        monkeypatch.setattr(QApplication, "clipboard", staticmethod(Clipboard))
        view = window.canvas
        qtbot.keyClick(view, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        block, = view.controller.document.blocks.values()
        assert block.table_rows == (("姓名", "说明"), ("李四", "带有\t制表符\n和换行"))
        view.viewport().grab()

        def edit(dialog):
            dialog.grid.setCurrentCell(1, 0)
            dialog.grid.paste("王五\t更新\n张三\t新行")
            dialog.grid.setCurrentCell(0, 1)
            dialog._add_column()
            dialog.grid.setCurrentCell(0, 2)
            dialog._delete_column()
            return 1

        monkeypatch.setattr(TableEditor, "exec", edit)
        view.edit_table(block.id)
        changed = view.controller.document.blocks[block.id]
        assert changed.table_rows == (("姓名", "说明"), ("王五", "更新"), ("张三", "新行"))
        assert changed.height > block.height
        view.controller.undo()
        assert view.controller.document.blocks[block.id] == block
        view.controller.redo()
        note_id = window.workspace.active.id
        assert window.close()
        assert repository.load_note(note_id).blocks == (changed,)


def test_rich_clipboard_filters_resources_and_formatting_survives_restart(qtbot, tmp_path, monkeypatch):
    original = (
        '<p><strong>粗体</strong><img src="https://example.invalid/x.png">'
        '<span style="color:#146442; background-image:url(https://example.invalid/y)">文字</span>'
        '<object data="file:///invalid">丢弃</object></p>'
    )
    safe = sanitize_html(original)
    assert "粗体" in safe and "文字" in safe and "color" in safe
    assert all(value not in safe for value in ("https:", "file:", "background-image", "丢弃"))
    with NoteRepository(tmp_path) as repository:
        window = MainWindow(repository)
        qtbot.addWidget(window)
        window.show()
        mime = QMimeData()
        mime.setHtml(original)
        mime.setText("粗体文字")

        class Clipboard:
            def mimeData(self):
                return mime

        monkeypatch.setattr(QApplication, "clipboard", staticmethod(Clipboard))
        view = window.canvas
        qtbot.keyClick(view, Qt.Key.Key_V, Qt.KeyboardModifier.ControlModifier)
        block, = view.controller.document.blocks.values()
        view.controller.begin_text(block.id)
        editor = view.controller.editors[block.id]
        cursor = editor.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        editor.setTextCursor(cursor)
        find_action(window, "下划线").trigger()
        find_action(window, "居中").trigger()
        view.controller.commit_edit()
        note_id = window.workspace.active.id
        assert window.close()
        stored = repository.load_note(note_id).blocks[0]
        assert stored.text.strip() == "粗体文字"
        assert "underline" in stored.rich_html
        assert "text-align: center" in stored.rich_html
        assert "https:" not in stored.rich_html
