"""Debounced, paginated search across local notes."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout

from dnotes.domain.errors import DnotesError
from dnotes.storage.repository import NoteRepository, SearchHit


class SearchDialog(QDialog):
    PAGE_SIZE = 50

    def __init__(self, repository: NoteRepository, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("搜索笔记")
        self.resize(540, 400)
        self.repository = repository
        self.result: SearchHit | None = None
        self._future = None
        self._offset = 0
        self.query = QLineEdit()
        self.query.setPlaceholderText("输入标题、文字、代码、表格或图片文字")
        self.query.textChanged.connect(self._reset)
        self.query.returnPressed.connect(self._enter)
        self.results = QListWidget()
        self.results.itemActivated.connect(self._choose)
        self.status = QLabel()
        self.more = QPushButton("加载更多")
        self.more.clicked.connect(self._search)
        self.more.hide()
        layout = QVBoxLayout(self)
        for widget in (self.query, self.results, self.status, self.more):
            layout.addWidget(widget)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(250)
        self._debounce.timeout.connect(self._search)
        self._poll = QTimer(self)
        self._poll.setInterval(30)
        self._poll.timeout.connect(self._consume)
        self.query.setFocus()

    def _reset(self) -> None:
        if self._future is not None:
            self._future.cancel()
            self._future = None
        self._poll.stop()
        self._offset = 0
        self.results.clear()
        self.more.hide()
        self.status.clear()
        self._debounce.start()

    def _enter(self) -> None:
        if self.results.count():
            self._choose(self.results.currentItem() or self.results.item(0))

    def _search(self) -> None:
        if self._future is not None or not self.query.text().strip():
            return
        self._future = self.repository.submit_search(self.query.text(), self._offset, self.PAGE_SIZE)
        self.status.setText("正在搜索…")
        self.more.setEnabled(False)
        self._poll.start()

    def _consume(self) -> None:
        if self._future is None or not self._future.done():
            return
        future, self._future = self._future, None
        self._poll.stop()
        try:
            hits = future.result()
        except DnotesError as error:
            self.status.setText(error.message)
            self.more.setEnabled(True)
            return
        labels = {"note": "标题", "text": "文字", "code": "代码", "table": "表格", "image": "图片文字"}
        for hit in hits:
            entry = QListWidgetItem(f"{hit.title} · {labels.get(hit.kind, hit.kind)}\n{hit.snippet}")
            entry.setData(Qt.ItemDataRole.UserRole, hit)
            self.results.addItem(entry)
        self._offset += len(hits)
        self.status.setText(f"已显示 {self._offset} 条结果" if self._offset else "未找到匹配项。")
        self.more.setEnabled(True)
        self.more.setVisible(len(hits) == self.PAGE_SIZE)

    def _choose(self, item: QListWidgetItem) -> None:
        self.result = item.data(Qt.ItemDataRole.UserRole)
        self.accept()

    def done(self, result: int) -> None:
        if self._future is not None:
            self._future.cancel()
        self._poll.stop()
        self._debounce.stop()
        super().done(result)
