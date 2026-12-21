"""Debounced saves of immutable snapshots, one in-flight write per note."""

from collections.abc import Callable
from concurrent.futures import Future

from PySide6.QtCore import QObject, QTimer, Signal

from dnotes.domain.document import NoteSnapshot
from dnotes.domain.errors import DnotesError


class NoteAutosave(QObject):
    status_changed = Signal(str)

    def __init__(
        self, snapshot: Callable[[], NoteSnapshot], submit: Callable[..., Future[bool]],
        parent: QObject, debounce_ms: int = 1000, deadline_ms: int = 5000,
    ) -> None:
        super().__init__(parent)
        self._snapshot = snapshot
        self._submit = submit
        self._generation = 0
        self._saved = 0
        self._submitted = 0
        self._queued = False
        self._queued_history: str | None = None
        self._submitted_history: str | None = None
        self._future: Future[bool] | None = None
        self.status = "已保存"
        self.error: str | None = None
        self._debounce = self._timer(debounce_ms, self.request)
        self._deadline = self._timer(deadline_ms, self.request)
        self._poll = QTimer(self)
        self._poll.setInterval(30)
        self._poll.timeout.connect(self._check)
        self._history_interval = QTimer(self)
        self._history_interval.setInterval(600_000)
        self._history_interval.timeout.connect(lambda: self.request("interval"))
        self._history_interval.start()

    def _timer(self, interval: int, callback: Callable[[], None]) -> QTimer:
        timer = QTimer(self)
        timer.setInterval(interval)
        timer.setSingleShot(True)
        timer.timeout.connect(callback)
        return timer

    @property
    def dirty(self) -> bool:
        return self._saved != self._generation

    def _status(self, message: str) -> None:
        self.status = message
        self.status_changed.emit(message)

    def modified(self) -> None:
        self._generation += 1
        self._debounce.start()
        if not self._deadline.isActive():
            self._deadline.start()
        if self._future is None:
            self._status("有未保存的修改")

    def request(self, history_reason: str | None = None) -> None:
        if not self.dirty and history_reason is None:
            return
        self._deadline.stop()
        self._debounce.stop()
        if self._future is not None:
            self._queued |= self._generation > self._submitted or history_reason is not None
            if history_reason and (self._queued_history is None or history_reason == "manual"):
                self._queued_history = history_reason
            return
        self._submitted = self._generation
        self._submitted_history = history_reason
        snapshot = self._snapshot()
        self._future = self._submit(snapshot, history_reason) if history_reason else self._submit(snapshot)
        self.error = None
        self._status("保存中…")
        self._poll.start()

    def _check(self) -> None:
        if self._future is not None and self._future.done():
            self._finish()
            if self._queued:
                self._queued = False
                reason, self._queued_history = self._queued_history, None
                self.request(reason)

    def _finish(self) -> bool:
        future = self._future
        if future is None:
            return True
        self._future = None
        self._poll.stop()
        try:
            future.result()
        except DnotesError as error:
            if self._queued_history is None:
                self._queued_history = self._submitted_history
            self.error = error.message
            self._status("保存失败，可使用「笔记 → 保存」重试")
            return False
        self.error = None
        self._saved = self._submitted
        self._status("有未保存的修改" if self.dirty else "已保存")
        return True

    def flush(self) -> bool:
        self._debounce.stop()
        self._deadline.stop()
        self._queued = False
        reason, self._queued_history = self._queued_history, None
        if self._future is not None:
            if not self._finish():
                if reason == "manual" or self._queued_history is None:
                    self._queued_history = reason
                return False
        if self.dirty or reason:
            self.request(reason)
            return self._finish()
        return True

    def stop(self) -> None:
        for timer in (self._debounce, self._deadline, self._poll, self._history_interval):
            timer.stop()
