"""Text editor embedded in a graphics item."""

from collections.abc import Callable

from PySide6.QtCore import QMimeData, Qt
from PySide6.QtGui import (
    QFontDatabase, QKeySequence, QPainterPath, QTextBlockFormat, QTextCharFormat, QTextListFormat,
)
from PySide6.QtWidgets import QApplication, QGraphicsTextItem

from dnotes.blocks.code import CodeHighlighter
from dnotes.blocks.lists import LIST_CSS, apply_list, checkbox_at, checkbox_rects, paint_checkboxes
from dnotes.domain.rich_text import formatted_fragment, sanitize_html


class TextEditor(QGraphicsTextItem):
    def __init__(
        self, text: str, finish: Callable[[bool], None],
        *, rich_html: str | None = None, code_language: str | None = None,
    ) -> None:
        super().__init__(text)
        self.finish = finish
        self.editing = False
        self.formatting = False
        self.code_language = code_language
        self._highlighter = None
        self._has_checkboxes = False
        if code_language is not None:
            self.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
            if code_language != "plain":
                self._highlighter = CodeHighlighter(self.document(), code_language)
        else:
            self.document().setDefaultStyleSheet(LIST_CSS)
            self.document().contentsChanged.connect(self._invalidate_markers)
            if rich_html:
                self.load(text, rich_html)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def load(self, text: str, rich_html: str | None) -> None:
        if rich_html and self.code_language is None:
            safe = sanitize_html(rich_html)
            self.setHtml(safe)
            self._has_checkboxes = '<li class="' in safe
        else:
            self.setPlainText(text)
            self._has_checkboxes = False

    def _invalidate_markers(self) -> None:
        self._has_checkboxes = None

    def rich_fragment(self) -> str | None:
        if self.code_language is not None:
            return None
        fragment = formatted_fragment(self.document().toHtml())
        self._has_checkboxes = bool(fragment and '<li class="' in fragment)
        return fragment

    def apply_format(self, formatting: QTextCharFormat) -> None:
        cursor = self.textCursor()
        cursor.mergeCharFormat(formatting)
        self.setTextCursor(cursor)

    def align(self, alignment: Qt.AlignmentFlag) -> None:
        cursor = self.textCursor()
        formatting = QTextBlockFormat()
        formatting.setAlignment(alignment)
        cursor.mergeBlockFormat(formatting)
        self.setTextCursor(cursor)

    def apply_list(self, style: QTextListFormat.Style, *, checklist: bool = False) -> None:
        cursor = self.textCursor()
        apply_list(cursor, style, checklist)
        self.setTextCursor(cursor)

    def on_checkbox(self, point) -> bool:
        # Suppress the native hit region as well when the text is aligned away from it.
        doc = self.document()
        return (checkbox_at(doc, point) is not None
                or doc.documentLayout().blockWithMarkerAt(point).isValid())

    def paint(self, painter, option, widget=None):
        boxes = [] if self._has_checkboxes is False else list(
            checkbox_rects(self.document(), option.exposedRect)
        )
        if not boxes:
            return super().paint(painter, option, widget)
        # Keep native text, cursor and selection painting. Replace Qt's X with a tick.
        clip = QPainterPath()
        clip.addRect(self.boundingRect())
        for area, _ in boxes:
            clip.addRect(area)
        painter.save()
        painter.setClipPath(clip, Qt.ClipOperation.IntersectClip)
        super().paint(painter, option, widget)
        painter.restore()
        painter.save()
        paint_checkboxes(painter, boxes, self.defaultTextColor())
        painter.restore()

    def begin(self) -> None:
        self.editing = True
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextEditorInteraction)
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setFocus(Qt.FocusReason.MouseFocusReason)

    def finish_edit(self, commit: bool) -> None:
        if not self.editing:
            return
        self.editing = False
        cursor = self.textCursor()
        cursor.clearSelection()
        self.setTextCursor(cursor)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.clearFocus()
        self.finish(commit)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        if not self.formatting and event.reason() != Qt.FocusReason.PopupFocusReason:
            self.finish_edit(True)

    def paste_selection(self) -> None:
        cursor = self.textCursor()
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        if self.code_language is None and mime and mime.hasHtml() and "\t" not in clipboard.text():
            cursor.insertHtml(sanitize_html(mime.html()))
        elif clipboard.text():
            cursor.insertText(clipboard.text())
        self.setTextCursor(cursor)

    def copy_selection(self) -> None:
        cursor = self.textCursor()
        selected = cursor.selectedText().replace("\u2029", "\n").replace("\u2028", "\n")
        if not selected:
            return
        if self.code_language is not None:
            QApplication.clipboard().setText(selected)
        else:
            mime = QMimeData()
            mime.setText(selected)
            mime.setHtml(sanitize_html(cursor.selection().toHtml()))
            QApplication.clipboard().setMimeData(mime)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.finish_edit(False)
        elif (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self.finish_edit(True)
        elif event.matches(QKeySequence.StandardKey.Paste):
            self.paste_selection()
            event.accept()
        elif self.code_language is not None and event.matches(QKeySequence.StandardKey.Copy):
            self.copy_selection()
            event.accept()
        else:
            super().keyPressEvent(event)
