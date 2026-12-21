"""List scope, marker spacing and checklist interaction on the canvas."""

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QContextMenuEvent, QTextBlockFormat, QTextCursor, QTextListFormat
from PySide6.QtWidgets import QApplication

from dnotes.blocks.text import TextEditor
from dnotes.domain.rich_text import sanitize_html
from dnotes.services.note_format import export_note, import_note
from dnotes.storage.repository import NoteRepository
from dnotes.ui.main_window import MainWindow

Style = QTextListFormat.Style
Marker = QTextBlockFormat.MarkerType


def select(editor, start, end):
    cursor = editor.textCursor()
    cursor.setPosition(start)
    cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
    editor.setTextCursor(cursor)


def point_on(view, editor, row, x):
    block = editor.document().findBlockByNumber(row)
    line = block.layout().lineAt(0)
    point = QPointF(x, block.layout().position().y() + line.height() / 2)
    return view.mapFromScene(editor.mapToScene(point))


def choose(qtbot, window, editor, row, label):
    view = window.canvas
    pos = point_on(view, editor, row, 26)
    qtbot.mouseClick(view.viewport(), Qt.MouseButton.RightButton, pos=pos)
    QApplication.sendEvent(view.viewport(), QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse, pos, view.viewport().mapToGlobal(pos),
    ))
    menu = window._format_menu
    qtbot.waitUntil(menu.isVisible)
    action = next(a for a in menu.actions() if a.text() == label)
    qtbot.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
    QApplication.processEvents()


@pytest.mark.parametrize(("label", "style"), [("编号列表", Style.ListDecimal), ("项目符号列表", Style.ListDisc)])
def test_list_range_excludes_next_line_and_does_not_nest(qtbot, label, style):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    window.activateWindow()
    ctrl = window.canvas.controller
    key = ctrl.add_text(QPointF(), "标题\n任务甲\n任务乙\n结尾", adaptive=True)
    ctrl.begin_text(key)
    editor = ctrl.editors[key]
    QApplication.processEvents()
    select(editor, 11, 3)
    choose(qtbot, window, editor, 1, label)
    row = editor.document().findBlockByNumber
    assert row(0).textList() is row(3).textList() is None
    assert row(1).textList().format().style() == style
    assert row(1).textList().count() == 2
    assert row(1).textList().format().indent() == 0
    assert 0 < row(1).blockFormat().leftMargin() <= 20
    assert editor.textCursor().selectedText() == "任务甲\u2029任务乙"
    choose(qtbot, window, editor, 2, label)
    assert editor.rich_fragment() is None
    assert row(1).blockFormat().leftMargin() == 0
    ctrl.undo()
    assert row(1).textList().count() == 2
    ctrl.undo()
    assert editor.rich_fragment() is None
    ctrl.commit_edit()
    choose(qtbot, window, editor, 2, label)
    assert row(2).textList().count() == 1
    assert all(row(i).textList() is None for i in (0, 1, 3))


def test_partial_selection_keeps_surrounding_text_and_undo(qapp):
    editor = TextEditor("前缀 任务 后缀\n\n末行", lambda _: None)
    select(editor, 3, 5)
    editor.apply_list(Style.ListDecimal)
    assert editor.toPlainText() == "前缀 \n任务\n 后缀\n\n末行"
    assert editor.textCursor().selectedText() == "任务"
    reopened = TextEditor("", lambda _: None, rich_html=editor.rich_fragment())
    assert reopened.toPlainText() == editor.toPlainText()
    row = reopened.document().findBlockByNumber
    assert row(1).textList().count() == 1
    assert row(0).textList() is row(2).textList() is None
    editor.document().undo()
    assert editor.toPlainText() == "前缀 任务 后缀\n\n末行"
    assert editor.rich_fragment() is None


def test_checklist_click_undo_restart_and_exchange(qtbot, tmp_path):
    with NoteRepository(tmp_path / "notes") as repo:
        window = MainWindow(repo)
        qtbot.addWidget(window)
        window.show()
        window.activateWindow()
        view = window.canvas
        ctrl = view.controller
        note_id = window.workspace.active.id
        text = "本周待办\n整理纪要\n核对清单\n准备材料"
        key = ctrl.add_text(QPointF(), text, adaptive=True)
        ctrl.begin_text(key)
        editor = ctrl.editors[key]
        QApplication.processEvents()
        select(editor, 5, len(text))
        choose(qtbot, window, editor, 1, "勾选框列表")
        row = editor.document().findBlockByNumber
        assert row(0).textList() is None
        assert all(row(n).blockFormat().marker() == Marker.Unchecked for n in (1, 2, 3))
        select(editor, 5, 5)

        def click(n, x=11):
            qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point_on(view, editor, n, x))
            QApplication.processEvents()

        click(1)
        assert row(1).blockFormat().marker() == Marker.Checked
        ctrl.undo()
        assert row(1).blockFormat().marker() == Marker.Unchecked
        ctrl.commit_edit()
        click(2, 32)
        assert row(2).blockFormat().marker() == Marker.Unchecked
        click(2)
        assert row(2).blockFormat().marker() == Marker.Checked
        ctrl.undo()
        assert row(2).blockFormat().marker() == Marker.Unchecked
        ctrl.redo()
        assert row(2).blockFormat().marker() == Marker.Checked
        click(2)
        assert row(2).blockFormat().marker() == Marker.Unchecked
        click(1)
        assert window.close()
        saved = repo.load_note(note_id)
        assert saved.blocks[0].text == text
        path = tmp_path / "todo.dnotes"
        export_note(saved, path)
        restored = import_note(path)[0].blocks[0]
        assert restored.rich_html == saved.blocks[0].rich_html
        reopened = MainWindow(repo)
        qtbot.addWidget(reopened)
        item = reopened.canvas.controller.editors[key]
        assert item.toPlainText() == text
        assert item.rich_fragment().count('class="checked"') == 1
        assert item.rich_fragment().count('class="unchecked"') == 2
        assert item.document().findBlockByNumber(1).blockFormat().marker() == Marker.Checked
        reopened.close()


def test_old_list_and_marker_allowlist(qapp):
    markup = ('<ul><li class="unsafe" onclick="evil()">A</li>'
              '<li class="checked" style="margin-left:url(test)">B</li></ul>')
    assert sanitize_html(markup) == '<ul><li>A</li><li class="checked">B</li></ul>'
    editor = TextEditor("", lambda _: None, rich_html=markup)
    first = editor.document().firstBlock()
    assert first.textList().format().indent() == 0
    assert first.blockFormat().leftMargin() == 10
    assert first.next().blockFormat().marker() == Marker.Checked


def test_pasted_breaks_and_switching_only_one_row(qapp):
    item = TextEditor("", lambda _: None, rich_html="<p>标题<br>甲<br>乙<br>丙</p>")
    select(item, 3, 6)
    item.apply_list(Style.ListDisc, checklist=True)
    assert item.toPlainText() == "标题\n甲\n乙\n丙"
    select(item, 5, 6)
    item.apply_list(Style.ListDecimal)
    item.load("", item.rich_fragment())
    row = item.document().findBlockByNumber
    assert row(0).textList() is row(3).textList() is None
    assert row(1).blockFormat().marker() == Marker.Unchecked
    assert row(2).blockFormat().marker() == Marker.NoMarker
    assert row(2).textList().format().style() == Style.ListDecimal


def test_centered_checkbox_and_enter_creates_unchecked_row(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    window.activateWindow()
    view = window.canvas
    ctrl = view.controller
    key = ctrl.add_text(QPointF(), "任务")
    ctrl.begin_text(key)
    editor = ctrl.editors[key]
    editor.align(Qt.AlignmentFlag.AlignHCenter)
    editor.apply_list(Style.ListDisc, checklist=True)
    QApplication.processEvents()
    row = editor.document().firstBlock()
    line = row.layout().lineAt(0)
    x = row.layout().position().x() + line.naturalTextRect().left() - 9
    assert x > 80
    for target, marker in ((11, Marker.Unchecked), (x, Marker.Checked)):
        qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=point_on(view, editor, 0, target))
        assert row.blockFormat().marker() == marker
    select(editor, 2, 2)
    qtbot.keyClick(view, Qt.Key.Key_Return)
    assert row.blockFormat().marker() == Marker.Checked
    assert row.next().blockFormat().marker() == Marker.Unchecked
    assert row.next().blockFormat().leftMargin() == 16
    ctrl.commit_edit()
    assert editor.toPlainText() == "任务\n"
