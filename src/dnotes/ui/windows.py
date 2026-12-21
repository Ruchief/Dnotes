"""A group of windows sharing one repository, shortcut profile, and OCR queue."""

from PySide6.QtCore import QObject, QPoint
from PySide6.QtWidgets import QApplication, QInputDialog, QMessageBox

from dnotes.domain.errors import DnotesError
from dnotes.services.ocr import OcrQueue
from dnotes.ui.shortcuts import ShortcutProfile


class WindowGroup(QObject):
    def __init__(self, repository):
        super().__init__()
        self.repository = repository
        self.windows = []
        self.last_active = None
        self.exiting = False
        self.shortcuts = ShortcutProfile(repository, self)
        self.shortcuts.global_capture.connect(self._capture)
        self.ocr = OcrQueue(repository, self._ocr_current, self)

    def restore(self, *, new_note=False):
        navigation = self.repository.settings("window/workspace")
        navigation = navigation if isinstance(navigation, dict) else {}
        if new_note and not isinstance(navigation.get("tabs"), list):
            # The quick action itself creates the initial note for an empty library.
            navigation = {**navigation, "tabs": []}
        primary = self.create(navigation)
        detached = navigation.get("detached")
        if isinstance(detached, list):
            for setting in detached:
                if isinstance(setting, dict) and setting.get("tabs"):
                    extra = self.create(setting)
                    if not extra.workspace.sessions:
                        extra.close()
        active_index = navigation.get("active_window", 0)
        if type(active_index) is int and 0 <= active_index < len(self.windows):
            self.last_active = self.windows[active_index]
            self.last_active.raise_()
            self.last_active.activateWindow()
        self.shortcuts.activate()
        if self.shortcuts.registration_error:
            primary.statusBar().showMessage(self.shortcuts.registration_error, 10000)
        if new_note:
            self.create_quick_note()
        return primary

    def create(self, navigation):
        from dnotes.ui.main_window import MainWindow

        window = MainWindow(self.repository, shortcuts=self.shortcuts, group=self, navigation=navigation)
        self.windows.append(window)
        self.last_active = window
        window.show()
        return window

    def owner(self, note_id):
        return next((window for window in self.windows if note_id in window.workspace.sessions), None)

    def create_quick_note(self):
        window = self.last_active
        if self.exiting or window is None or QApplication.activeModalWidget() is not None:
            raise DnotesError("quick_note_unavailable", "请关闭对话框并重试新建笔记。", True)
        note_id = window.workspace.create_note("新建笔记")
        if window.isMinimized():
            window.showNormal()
        window.raise_()
        window.activateWindow()
        return note_id

    def activate_elsewhere(self, note_id, source) -> bool:
        window = self.owner(note_id)
        if window is None or window.workspace is source:
            return False
        window.workspace.open_note(note_id)
        if window.isMinimized():
            window.showNormal()
        window.raise_()
        window.activateWindow()
        return True

    def refresh_other_trees(self, source) -> None:
        for window in self.windows:
            if window.workspace is not source:
                window.workspace.refresh_tree()

    def _ocr_current(self, job):
        owner = self.owner(job.note_id)
        return owner is None or owner._ocr_current(job)

    def _capture(self):
        active = QApplication.activeWindow()
        window = active if active in self.windows else self.last_active
        if window is not None:
            window._global_capture()

    def detach(self, source, note_id, position=None):
        if note_id not in source.workspace.sessions:
            return
        target = self.create({"tabs": [], "auto_ocr": source._auto_ocr.isChecked()})
        target.move(position if position is not None else source.pos() + QPoint(32, 32))
        target.ensure_visible_geometry()
        self.transfer(source, target, note_id)
        return target

    def transfer(self, source, target, note_id, index=-1, *, close_empty=True):
        if source is target or note_id not in source.workspace.sessions:
            return
        target.workspace.attach_session(source.workspace.take_session(note_id), index)
        target.raise_()
        target.activateWindow()
        self.last_active = target
        if close_empty and not source.workspace.sessions:
            source.close()

    def drop(self, source, note_id, position):
        under = QApplication.widgetAt(position)
        target = under.window() if under is not None else None
        if target in self.windows and target is not source:
            tabs = target.workspace.tabs
            local = tabs.mapFromGlobal(position)
            if tabs.isVisible() and tabs.rect().contains(local):
                index = tabs.tabAt(local)
                if index >= 0 and local.x() >= tabs.tabRect(index).center().x():
                    index += 1
                self.transfer(source, target, note_id, index)
                return
        if not source.frameGeometry().contains(position) and target not in self.windows:
            self.detach(source, note_id, position)

    def choose_target(self, source):
        others = [window for window in self.windows if window is not source]
        if not others:
            return None
        if len(others) == 1:
            return others[0]
        choices = {f"{i}. {window.workspace.active.title if window.workspace.active else '空窗口'}": window
                   for i, window in enumerate(others, 1)}
        label, accepted = QInputDialog.getItem(source, "合并窗口", "目标窗口", list(choices), 0, False)
        return choices[label] if accepted else None

    def merge(self, source):
        target = self.choose_target(source)
        if target is None:
            return
        tabs = source.workspace.tabs
        active = source.workspace.active
        for note_id in [tabs.tabData(index) for index in range(tabs.count())]:
            self.transfer(source, target, note_id, close_empty=False)
        if active:
            target.workspace.open_note(active.id)
        source.close()

    def save(self, *, omit=None):
        windows = [window for window in self.windows if window is not omit]
        if not windows and omit is not None:
            windows = [omit]
        if windows:
            primary, *detached = [window._window_settings() for window in windows]
            active_index = windows.index(self.last_active) if self.last_active in windows else 0
            self.repository.save_settings(
                "window/workspace", {**primary, "detached": detached, "active_window": active_index},
            )

    def save_or_confirm(self, parent, *, omit=None) -> bool:
        try:
            self.save(omit=omit)
        except DnotesError as error:
            return QMessageBox.warning(
                parent, "窗口设置保存失败", error.message,
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            ) == QMessageBox.StandardButton.Discard
        return True

    def removed(self, window):
        if window in self.windows:
            self.windows.remove(window)
        if self.last_active is window:
            self.last_active = self.windows[-1] if self.windows else None
        if not self.windows:
            self.shortcuts.close()
            self.ocr.close()

    def quit(self, source):
        if not all(window.workspace.flush_all() for window in self.windows):
            return
        if not self.save_or_confirm(source):
            return
        self.exiting = True
        for window in tuple(self.windows):
            window.close()
