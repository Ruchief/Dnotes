"""Folder navigation, open note tabs, and per-note save sessions."""

from datetime import datetime
from uuid import UUID, uuid4

from PySide6.QtCore import QSize, Qt, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QApplication, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMessageBox, QSizePolicy, QSplitter,
    QStackedWidget, QToolButton,
    QTreeWidgetItem, QVBoxLayout, QWidget,
)

from dnotes.canvas.view import CanvasView
from dnotes.domain.document import NoteSnapshot
from dnotes.domain.errors import DnotesError
from dnotes.services.autosave import NoteAutosave
from dnotes.storage.repository import FolderEntry, NoteRepository
from dnotes.ui.appearance import line_icon
from dnotes.ui.library_tree import LibraryTree, ROLE
from dnotes.ui.note_tabs import NoteTabs


class RenameField(QLineEdit):
    """Edit the displayed name without mutating a tree item before the save succeeds."""

    def __init__(self, parent, rect, title, commit):
        super().__init__(title, parent)
        self.setObjectName("inlineRename")
        self.setAccessibleName("重命名")
        self._commit = commit
        self.setGeometry(rect.intersected(parent.rect()))
        self.show()
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.selectAll()

    def _finish(self, save):
        if self._commit is None:
            return
        callback, self._commit = self._commit, None
        name = self.text().strip()
        self.hide()
        self.deleteLater()
        if save and name:
            callback(name)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Enter, Qt.Key.Key_Return):
            self._finish(event.key() != Qt.Key.Key_Escape)
            event.accept()
        else:
            super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        if event.reason() != Qt.FocusReason.PopupFocusReason:
            self._finish(True)


class NoteSession:
    def __init__(self, snapshot: NoteSnapshot, repository: NoteRepository) -> None:
        self.id = snapshot.id
        self.title = snapshot.title
        self.folder_id = snapshot.folder_id
        self.canvas = CanvasView(snapshot=snapshot)
        self.autosave = NoteAutosave(self.snapshot, repository.submit_snapshot, self.canvas)
        controller = self.canvas.controller
        controller.history.indexChanged.connect(self.autosave.modified)
        controller.draft_changed.connect(self.autosave.modified)

    def snapshot(self) -> NoteSnapshot:
        return self.canvas.controller.snapshot(self.id, self.title, self.folder_id)


class Workspace(QWidget):
    active_changed = Signal()
    navigation_changed = Signal()
    status_changed = Signal(str)
    image_context = Signal(object, object)
    image_created = Signal(object)
    text_context = Signal(object)
    catalog_changed = Signal()
    search_requested = Signal()

    def __init__(self, repository: NoteRepository | None, navigation: dict, parent=None, *, group=None) -> None:
        super().__init__(parent)
        self.repository = repository
        self.group = group
        self.sessions: dict[UUID, NoteSession] = {}
        self.active: NoteSession | None = None
        self.sidebar = LibraryTree()
        self.sidebar.move_requested.connect(self._move_item)
        self.sidebar.rename_requested.connect(self._rename_tree_item)
        self.sidebar.setObjectName("notes")
        self.sidebar.setHeaderHidden(True)
        self.sidebar.setIndentation(14)
        self.sidebar.setIconSize(QSize(16, 16))
        self._note_items = {}
        self.sidebar.itemActivated.connect(self._activate_item)
        self._pending_activation = QTimer(self)
        self._pending_activation.setSingleShot(True)
        self._pending_activation.timeout.connect(self._activate_selected)
        self.sidebar.currentItemChanged.connect(self._pending_activation.stop)
        self.sidebar.itemClicked.connect(self._click_item)
        self._library = self._build_library()
        self.tabs = NoteTabs()
        self.tabs.setExpanding(False)
        self.tabs.setDrawBase(False)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.setMovable(True)
        self.tabs.currentChanged.connect(self._change_tab)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.tabs.tabBarDoubleClicked.connect(self._rename_tab)
        self.tabs.tabMoved.connect(self.navigation_changed)
        self.pages = QStackedWidget()
        self.empty = QLabel("请从文件夹树打开笔记，或新建笔记。")
        self.empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pages.addWidget(self.empty)
        content = QWidget()
        content.setObjectName("noteArea")
        column = QVBoxLayout(content)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        self._tab_row = QHBoxLayout()
        self._tab_row.addWidget(self.tabs)
        column.addLayout(self._tab_row)
        column.addWidget(self.pages)
        splitter = QSplitter()
        splitter.setHandleWidth(1)
        splitter.addWidget(self._library)
        splitter.addWidget(content)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([224, 736])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)
        self._transient = None
        if repository is None:
            self._transient = CanvasView()
            self._transient.text_context.connect(self.text_context)
            self.pages.addWidget(self._transient)
            self.pages.setCurrentWidget(self._transient)
            self._library.hide()
            self.tabs.hide()
            return

        self.refresh_tree()
        if isinstance(navigation.get("tabs"), list):
            for key in navigation["tabs"]:
                note_id = self._parse_id(key)
                if note_id:
                    self.open_note(note_id)
            active = self._parse_id(navigation.get("active"))
            if active in self.sessions:
                self.tabs.setCurrentIndex(self._tab_index(active))
        else:
            _, notes = repository.catalog()
            if notes:
                self.open_note(notes[0].id)
            else:
                self.create_note("笔记")
        self._change_tab(self.tabs.currentIndex())

    def _build_library(self) -> QWidget:
        library = QWidget()
        library.setObjectName("library")
        layout = QVBoxLayout(library)
        layout.setContentsMargins(9, 10, 9, 6)
        layout.setSpacing(3)
        for label, icon, callback in (
            ("新建笔记", "new", self.prompt_note), ("搜索笔记", "search", lambda: self.search_requested.emit()),
        ):
            button = QToolButton()
            button.setText(label)
            button.setIcon(line_icon(icon))
            button.setIconSize(QSize(18, 18))
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.clicked.connect(callback)
            layout.addWidget(button)
        layout.addSpacing(12)
        header = QHBoxLayout()
        heading = QLabel("文件夹与笔记")
        heading.setObjectName("libraryHeading")
        header.addWidget(heading, 1)
        add_folder = QToolButton()
        add_folder.setObjectName("addFolder")
        add_folder.setIcon(line_icon("plus"))
        add_folder.setToolTip("新建文件夹")
        add_folder.setAccessibleName("新建文件夹")
        add_folder.clicked.connect(self.prompt_folder)
        header.addWidget(add_folder)
        layout.addLayout(header)
        layout.addWidget(self.sidebar, 1)
        layout.addWidget(self.sidebar.root_drop)
        return library

    @property
    def canvas(self) -> CanvasView | None:
        return self.active.canvas if self.active else self._transient

    @staticmethod
    def _parse_id(value) -> UUID | None:
        try:
            return UUID(value) if isinstance(value, str) else None
        except ValueError:
            return None

    def navigation(self) -> dict:
        return {
            "tabs": [str(self.tabs.tabData(index)) for index in range(self.tabs.count())],
            "active": str(self.active.id) if self.active else None,
        }

    def reserve_tab_corner(self, reserved: bool):
        self._tab_row.setContentsMargins(0, 0, 44 if reserved else 0, 0)

    def set_navigation_visible(self, visible: bool, sidebar_visible: bool) -> None:
        self._library.setVisible(visible and sidebar_visible and self.repository is not None)
        self.tabs.setVisible(visible and self.repository is not None)

    def refresh_tree(self) -> None:
        selected = self.sidebar.currentItem()
        selected_id = selected.data(0, ROLE) if selected else None
        expanded = set()
        previous = set()
        stack = [self.sidebar.invisibleRootItem()]
        while stack:
            item = stack.pop()
            data = item.data(0, ROLE)
            previous.add(data)
            if item.isExpanded():
                expanded.add(data)
            stack.extend(item.child(index) for index in range(item.childCount()))
        entries = self.repository.library_items()
        self._note_items.clear()
        self.sidebar.clear()
        virtual_root = self.sidebar.invisibleRootItem()
        branches = {}
        for folder in entries:
            if not isinstance(folder, FolderEntry):
                continue
            item = QTreeWidgetItem([folder.name])
            item.setIcon(0, line_icon("folder"))
            item.setData(0, ROLE, ("folder", folder.id))
            branches[folder.id] = item
        for entry in entries:
            if isinstance(entry, FolderEntry):
                branches.get(entry.parent_id, virtual_root).addChild(branches[entry.id])
            else:
                item = QTreeWidgetItem([entry.title])
                item.setIcon(0, line_icon("note"))
                item.setData(0, ROLE, ("note", entry.id))
                self._note_items[entry.id] = item
                branches.get(entry.folder_id, virtual_root).addChild(item)
        if self.active:
            self._mark_active_note(self.active.id, True)
        stack = [virtual_root]
        while stack:
            item = stack.pop()
            data = item.data(0, ROLE)
            if data is not None:
                if data == selected_id:
                    self.sidebar.setCurrentItem(item)
                if data[0] == "folder" and (data in expanded or data not in previous):
                    item.setExpanded(True)
            stack.extend(item.child(index) for index in range(item.childCount()))

    def reveal_note(self, note_id):
        item = self._note_items[note_id]
        self.sidebar.setCurrentItem(item)
        self.sidebar.scrollToItem(item)

    def _click_item(self, item):
        self._pending_activation.stop()
        kind, item_id = item.data(0, ROLE)
        if kind == "note" and self.group is not None:
            owner = self.group.owner(item_id)
            if owner is not None and owner.workspace is not self:
                # A double click should rename here before another window takes focus.
                self._pending_activation.start(QApplication.doubleClickInterval())
                return
        self._activate_item(item)

    def _activate_selected(self):
        item = self.sidebar.currentItem()
        if item and self.sidebar.hasFocus():
            self._activate_item(item)

    def _activate_item(self, item: QTreeWidgetItem) -> None:
        kind, item_id = item.data(0, ROLE)
        if kind == "note":
            self._run(lambda: self.open_note(item_id))

    def _mark_active_note(self, note_id: UUID, active: bool) -> None:
        item = self._note_items.get(note_id)
        if item is not None:
            font = self.sidebar.font()
            font.setBold(active)
            item.setFont(0, font)

    def _tab_index(self, note_id: UUID) -> int:
        return next((i for i in range(self.tabs.count()) if self.tabs.tabData(i) == note_id), -1)

    def open_note(self, note_id: UUID) -> None:
        if note_id in self.sessions:
            self.tabs.setCurrentIndex(self._tab_index(note_id))
            return
        if self.group is not None and self.group.activate_elsewhere(note_id, self):
            return
        snapshot = self.repository.load_note(note_id)
        if snapshot is None:
            return
        self.attach_session(NoteSession(snapshot, self.repository))

    def attach_session(self, session: NoteSession, index: int = -1) -> None:
        self.sessions[session.id] = session
        self._attach_session(session)
        self.pages.addWidget(session.canvas)
        self.tabs.blockSignals(True)
        try:
            index = self.tabs.insertTab(index, session.title)
            self.tabs.setTabData(index, session.id)
            self.tabs.setTabToolTip(index, session.title)
        finally:
            self.tabs.blockSignals(False)
        self.tabs.setCurrentIndex(index)
        self._change_tab(index)

    def _change_tab(self, index: int) -> None:
        session = self.sessions.get(self.tabs.tabData(index)) if index >= 0 else None
        if self.active is session:
            return
        if self.active:
            self.active.canvas.controller.commit_edit()
            self._mark_active_note(self.active.id, False)
        self.active = session
        self.pages.setCurrentWidget(session.canvas if session else self.empty)
        if session:
            self._mark_active_note(session.id, True)
            session.canvas.setFocus(Qt.FocusReason.OtherFocusReason)
        self.active_changed.emit()
        self.navigation_changed.emit()
        self.status_changed.emit(session.autosave.status if session else "")

    @Slot(str)
    def _show_status(self, text: str) -> None:
        if self.active and self.sender() is self.active.autosave:
            self.status_changed.emit(text)

    def _attach_session(self, session: NoteSession) -> None:
        session.autosave.status_changed.connect(self._show_status)
        session.canvas.image_context.connect(self.image_context)
        session.canvas.text_context.connect(self.text_context)
        session.canvas.controller.image_created.connect(self.image_created)

    def _disconnect_session(self, session: NoteSession) -> None:
        session.autosave.status_changed.disconnect(self._show_status)
        session.canvas.image_context.disconnect(self.image_context)
        session.canvas.text_context.disconnect(self.text_context)
        session.canvas.controller.image_created.disconnect(self.image_created)

    def create_note(self, title: str, folder_id: UUID | None = None) -> UUID:
        title = title.strip()
        if not title:
            raise DnotesError("empty_name", "名称不能为空。", True)
        snapshot = NoteSnapshot(uuid4(), title, 0, (), folder_id)
        self.repository.save_snapshot(snapshot)
        self.refresh_tree()
        self.catalog_changed.emit()
        self.open_note(snapshot.id)
        return snapshot.id

    def save_active(self) -> None:
        if self.active:
            self.active.autosave.request("manual")

    def prompt_history(self) -> None:
        session = self.active
        if session is None:
            return
        self._run(lambda: self._choose_revision(session))

    def _choose_revision(self, session: NoteSession) -> None:
        revisions = self.repository.list_revisions(session.id)
        if not revisions:
            QMessageBox.information(self, "历史版本", "这篇笔记还没有历史版本。")
            return
        reasons = {"manual": "手动保存", "interval": "定时保存", "before_restore": "恢复前备份"}
        labels = []
        for index, revision in enumerate(revisions, 1):
            time = datetime.fromisoformat(revision.created_at).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            labels.append(f"{time} · 修订 {revision.revision} · {reasons.get(revision.reason, revision.reason)} ({index})")
        selected, accepted = QInputDialog.getItem(self, "历史版本", "恢复到：", labels, 0, False)
        if not accepted:
            return
        if QMessageBox.question(
            self, "恢复历史版本", "恢复前会保留当前版本。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) == QMessageBox.StandardButton.Yes and self._flush(session, allow_discard=False):
            snapshot = self.repository.restore_revision(
                session.id, revisions[labels.index(selected)].id, session.canvas.controller.document.revision,
            )
            replacement = NoteSession(snapshot, self.repository)
            self._disconnect_session(session)
            self.sessions[session.id] = replacement
            self._attach_session(replacement)
            self.pages.addWidget(replacement.canvas)
            self._change_tab(self.tabs.currentIndex())
            self.pages.removeWidget(session.canvas)
            session.canvas.deleteLater()

    def _flush(self, session: NoteSession, *, allow_discard: bool) -> bool:
        session.canvas.controller.commit_edit()
        while not session.autosave.flush():
            buttons = QMessageBox.StandardButton.Retry | QMessageBox.StandardButton.Cancel
            if allow_discard:
                buttons |= QMessageBox.StandardButton.Discard
            choice = QMessageBox.warning(
                self, "保存失败", f"{session.title}\n{session.autosave.error}",
                buttons, QMessageBox.StandardButton.Cancel,
            )
            if choice != QMessageBox.StandardButton.Retry:
                return choice == QMessageBox.StandardButton.Discard
        return True

    def flush_all(self) -> bool:
        return all(self._flush(session, allow_discard=True) for session in self.sessions.values())

    def stop_saving(self) -> None:
        for session in self.sessions.values():
            session.autosave.stop()

    def close_tab(self, index: int) -> None:
        session = self.sessions.get(self.tabs.tabData(index))
        if session and self._flush(session, allow_discard=True):
            self._remove_tab(session)

    def _remove_tab(self, session: NoteSession) -> None:
        self.take_session(session.id).canvas.deleteLater()

    def take_session(self, note_id: UUID) -> NoteSession:
        session = self.sessions[note_id]
        index = self._tab_index(session.id)
        self._disconnect_session(session)
        self.sessions.pop(session.id)
        self.tabs.removeTab(index)
        self._change_tab(self.tabs.currentIndex())
        self.pages.removeWidget(session.canvas)
        self.navigation_changed.emit()
        return session

    def _selected(self) -> tuple[str, UUID] | None:
        current = self.sidebar.currentItem()
        if current:
            return current.data(0, ROLE)
        return None

    def destination_folder(self) -> UUID | None:
        selected = self._selected()
        if not selected:
            return None
        kind, item_id = selected
        if kind == "folder":
            return item_id
        parent = self.sidebar.currentItem().parent()
        return parent.data(0, ROLE)[1] if parent else None

    def prompt_note(self) -> None:
        title, accepted = QInputDialog.getText(self, "新建笔记", "名称：")
        if accepted:
            self._run(lambda: self.create_note(title, self.destination_folder()))

    def prompt_folder(self) -> None:
        name, accepted = QInputDialog.getText(self, "新建文件夹", "名称：")
        if accepted:
            self._run(lambda: self.repository.create_folder(name, self.destination_folder()), refresh=True)

    def _rename_tree_item(self, item):
        self._pending_activation.stop()
        rect = self.sidebar.visualItemRect(item).adjusted(20, 2, 0, -2)
        self._edit_name(self.sidebar.viewport(), rect, item.data(0, ROLE), item.text(0))

    def _rename_tab(self, index):
        if index >= 0:
            note_id = self.tabs.tabData(index)
            rect = self.tabs.tabRect(index).adjusted(2, 1, -2, -1)
            self._edit_name(self.tabs, rect, ("note", note_id), self.sessions[note_id].title)

    def _edit_name(self, parent, rect, identity, title):
        def commit(name):
            if name != title:
                self._rename(identity, name)

        RenameField(parent, rect, title, commit)

    def prompt_rename(self) -> None:
        selected = self._selected()
        if not selected:
            return
        name, accepted = QInputDialog.getText(
            self, "重命名", "名称：", text=self.sidebar.currentItem().text(0),
        )
        if accepted:
            self._rename(selected, name)

    def _rename(self, selected, name):
        kind, item_id = selected
        rename = self.repository.rename_folder if kind == "folder" else self.rename_note
        self._run(lambda: rename(item_id, name), refresh=True)

    def rename_note(self, note_id: UUID, title: str) -> None:
        self._update_note(note_id, lambda: self.repository.rename_note(note_id, title))

    def move_note(self, note_id: UUID, folder_id: UUID | None, *, index=None) -> None:
        self._update_note(note_id, lambda: self.repository.move_note(note_id, folder_id, index=index))

    def _update_note(self, note_id: UUID, operation) -> None:
        if self.group is not None:
            owner = self.group.owner(note_id)
            if owner is not None and owner.workspace is not self:
                owner.workspace._update_note(note_id, operation)
                return
        session = self.sessions.get(note_id)
        if session and not self._flush(session, allow_discard=False):
            return
        operation()
        if session:
            updated = self.repository.load_note(note_id)
            if updated is not None:
                session.title = updated.title
                session.folder_id = updated.folder_id
                session.canvas.controller.document.revision = updated.revision
                self.tabs.setTabText(self._tab_index(note_id), session.title)
                self.tabs.setTabToolTip(self._tab_index(note_id), session.title)

    def prompt_move(self) -> None:
        selected = self._selected()
        if not selected:
            return
        self._run(lambda: self._prompt_destination(*selected))

    def _move_item(self, kind: str, item_id: UUID, target: UUID | None, index=None) -> None:
        move = self.repository.move_folder if kind == "folder" else self.move_note
        self._run(lambda: move(item_id, target, index=index), refresh=True)
        current = self.sidebar.currentItem()
        if current and current.data(0, ROLE) == (kind, item_id):
            if current.parent():
                current.parent().setExpanded(True)
            self.sidebar.scrollToItem(current)

    def _prompt_destination(self, kind: str, item_id: UUID) -> None:
        folders, _ = self.repository.catalog()
        lookup = {folder.id: folder for folder in folders}
        options = {"（根目录）": None}
        for folder in folders:
            if kind == "folder" and folder.id == item_id:
                continue
            names = [folder.name]
            seen = {folder.id}
            ancestor = lookup.get(folder.parent_id)
            while ancestor and ancestor.id not in seen:
                names.insert(0, ancestor.name)
                seen.add(ancestor.id)
                ancestor = lookup.get(ancestor.parent_id)
            label = " / ".join(names)
            suffix = 2
            while label in options:
                label = f"{' / '.join(names)} ({suffix})"
                suffix += 1
            options[label] = folder.id
        target, accepted = QInputDialog.getItem(self, "移动", "目标文件夹：", list(options), 0, False)
        if accepted:
            self._move_item(kind, item_id, options[target])

    def prompt_delete_folder(self) -> None:
        selected = self._selected()
        if selected and selected[0] == "folder":
            self._run(lambda: self._confirm_delete_folder(selected[1]), refresh=True)

    def _confirm_delete_folder(self, folder_id: UUID) -> None:
        child_count, note_ids = self.repository.folder_contents(folder_id)
        answer = QMessageBox.question(
            self, "删除文件夹",
            f"所选文件夹、{child_count} 个子文件夹和 {len(note_ids)} 篇笔记将从文件夹树隐藏。继续吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.delete_folder(folder_id, note_ids)

    def delete_folder(self, folder_id: UUID, note_ids: tuple[UUID, ...]) -> None:
        workspaces = [window.workspace for window in self.group.windows] if self.group else [self]
        open_notes = [(workspace, workspace.sessions[note_id]) for workspace in workspaces
                      for note_id in note_ids if note_id in workspace.sessions]
        if all(workspace._flush(session, allow_discard=False) for workspace, session in open_notes):
            self.repository.delete_folder(folder_id)
            for workspace, session in open_notes:
                workspace._remove_tab(session)

    def _run(self, operation, *, refresh: bool = False) -> None:
        try:
            operation()
            if refresh:
                self.refresh_tree()
                self.catalog_changed.emit()
        except DnotesError as error:
            QMessageBox.warning(self, "操作失败", error.message)
