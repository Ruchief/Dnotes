"""Undo and redo for document state transitions."""

from collections.abc import Callable

from PySide6.QtGui import QUndoCommand

from dnotes.domain.document import DocumentState


class CanvasCommand(QUndoCommand):
    def __init__(
        self, label: str, before: DocumentState, after: DocumentState,
        apply: Callable[[DocumentState], None],
    ) -> None:
        super().__init__(label)
        self._before = before
        self._after = after
        self._apply = apply

    def undo(self) -> None:
        self._apply(self._before)

    def redo(self) -> None:
        self._apply(self._after)
