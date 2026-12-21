"""Main desktop window."""

import os
from collections import Counter
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from PySide6.QtCore import QByteArray, QEvent, QPointF, QRect, QSize, Qt, QTimer
from PySide6.QtGui import (
    QActionGroup, QFont, QGuiApplication, QKeySequence, QTextCharFormat, QTextCursor, QTextListFormat,
)
from PySide6.QtWidgets import (
    QApplication, QColorDialog, QFileDialog, QFontDialog, QInputDialog, QMainWindow, QMenu, QMessageBox,
    QToolButton, QWidgetAction,
)
from shiboken6 import isValid

from dnotes.domain.errors import DnotesError
from dnotes.platform.windows_capture import window_targets
from dnotes.services.capture import CaptureResult, CaptureService
from dnotes.services.export import export_pdf, export_png, export_txt
from dnotes.services.note_format import export_note, import_note
from dnotes.services.ocr import OcrJob, OcrQueue
from dnotes.storage.repository import NoteRepository
from dnotes.ui.appearance import WINDOW_STYLE, line_icon
from dnotes.ui.library_tree import accept_copy, dropped_notes
from dnotes.ui.search_dialog import SearchDialog
from dnotes.ui.shortcuts import PORTABLE, ShortcutDialog, ShortcutProfile
from dnotes.ui.top_bar import TopBarToggle
from dnotes.ui.workspace import Workspace


class MainWindow(QMainWindow):
    def __init__(self, repository: NoteRepository | None = None, *, shortcuts=None, navigation=None, group=None) -> None:
        super().__init__()
        self.repository = repository
        self.group = group
        self.shortcuts = shortcuts or ShortcutProfile(repository, self)
        self._owns_shortcuts = shortcuts is None
        settings = navigation if navigation is not None else (
            repository.settings("window/workspace") if repository else None
        )
        settings = settings if isinstance(settings, dict) else {}
        self.setWindowTitle("Dnotes")
        self.setWindowIcon(QApplication.windowIcon())
        self.setStyleSheet(WINDOW_STYLE)
        self.setIconSize(QSize(17, 17))
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.resize(960, 640)
        self.workspace = Workspace(repository, settings, self, group=group)
        if repository is not None:
            self.setAcceptDrops(True)
            self.workspace.sidebar.files_dropped.connect(self._drop_notes)
        self.setCentralWidget(self.workspace)
        self._mode = "full"
        toolbar_state = settings.get("toolbars_collapsed")
        self._toolbars_collapsed = {
            mode: isinstance(toolbar_state, dict) and toolbar_state.get(mode) is True
            for mode in ("full", "sticky")
        }
        self._closed = False
        self._sidebar_visible = settings.get("sidebar", True) is True
        self._capture_canvas = None
        self.workspace.status_changed.connect(self.statusBar().showMessage)
        self.workspace.search_requested.connect(self._search_notes)
        self.workspace.active_changed.connect(self._active_changed)
        self._add_note_menu()
        self._add_canvas_menus()
        self._insert_menu = self.menuBar().addMenu("插入")
        self._insert_menu.addAction("图片…", self._insert_image)
        self._insert_menu.addAction("代码块…", self._insert_code)
        self._insert_menu.addAction("表格…", lambda: self.canvas.edit_table() if self.canvas else None)
        self._add_format_menu()
        self.workspace.text_context.connect(self._show_text_format_menu)
        self._add_window_menu()
        self._capture = CaptureService(self, (lambda: group.windows) if group is not None else None)
        self._capture.captured.connect(self._insert_capture)
        self._capture.failed.connect(self._capture_failed)
        self._capture_toolbar = self.addToolBar("截图")
        self._capture_toolbar.addAction(
            line_icon("region"), "区域截图", lambda: self._start_capture(self._capture.capture_region),
        )
        full_screen = QToolButton()
        full_screen.setText("全屏截图")
        full_screen.setIcon(line_icon("screen"))
        full_screen.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        full_screen.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        screen_menu = QMenu(full_screen)
        self._screen_menu = screen_menu
        current_screen = screen_menu.addAction(
            "当前屏幕截图", lambda: self._start_capture(self._capture.capture_screen, self.screen()),
        )
        current_screen.setShortcut(QKeySequence("Ctrl+Alt+2"))
        full_screen.clicked.connect(current_screen.trigger)
        screen_menu.addAction(
            "全部屏幕", lambda: self._start_capture(self._capture.capture_screen, None, all_screens=True),
        )
        full_screen.setMenu(screen_menu)
        self._capture_toolbar.addWidget(full_screen)
        self._capture_toolbar.addAction(line_icon("window"), "窗口截图…", self._choose_capture_target)
        self._capture_toolbar.setMovable(False)
        self._capture_toolbar.setFloatable(False)
        self._toolbar_button = TopBarToggle(self, (self._window_toolbar, self._capture_toolbar))
        self._toolbar_button.clicked.connect(self._toggle_toolbars)
        self._restore_window(settings)
        self._active_changed()
        self._ocr = None
        if repository is not None:
            self._ocr = group.ocr if group is not None else OcrQueue(repository, self._ocr_current, self)
            self._ocr.changed.connect(self._ocr_status)
            self._ocr.recognized.connect(self._ocr_result)
            self.workspace.image_context.connect(self._image_menu)
            self.workspace.image_created.connect(self._auto_recognize)
            menu = self.menuBar().addMenu("OCR")
            self._auto_ocr = menu.addAction("自动识别新图片")
            self._auto_ocr.setCheckable(True)
            self._auto_ocr.setChecked(settings.get("auto_ocr") is True)
            for label, command in (
                ("识别所选图片", "recognize"), ("取消所选图片识别", "cancel"),
                ("查看识别结果…", "view"), ("复制识别结果", "copy"), ("生成识别文字块", "insert"),
            ):
                menu.addAction(label, lambda checked=False, key=command: self._apply_image_command(key))
        self._navigation_timer = QTimer(self)
        self._navigation_timer.setSingleShot(True)
        self._navigation_timer.setInterval(300)
        self._navigation_timer.timeout.connect(self._remember_window)
        if repository is not None:
            self.workspace.navigation_changed.connect(self._navigation_timer.start)
        if group is not None:
            tabs = self.workspace.tabs
            tabs.drop_outside.connect(lambda note_id, position: group.drop(self, note_id, position))
            tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            tabs.customContextMenuRequested.connect(self._tab_menu)
            self.workspace.catalog_changed.connect(lambda: group.refresh_other_trees(self.workspace))
        settings_menu = self.menuBar().addMenu("设置")
        settings_menu.addAction("快捷键…", lambda: ShortcutDialog(self.shortcuts, self).exec())
        self._install_shortcut_actions()
        if self._owns_shortcuts:
            self.shortcuts.global_capture.connect(self._global_capture)
            self.shortcuts.activate()
            if self.shortcuts.registration_error:
                self.statusBar().showMessage(self.shortcuts.registration_error, 10000)
        QApplication.instance().screenRemoved.connect(self.ensure_visible_geometry)

    def changeEvent(self, event) -> None:
        group = getattr(self, "group", None)
        if group is not None and event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            group.last_active = self
        super().changeEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if hasattr(self, "_toolbar_button"):
            self._toolbar_button.reposition()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._toolbar_button.reposition()

    def _tab_menu(self, point) -> None:
        tabs = self.workspace.tabs
        index = tabs.tabAt(point)
        if index < 0:
            return
        note_id = tabs.tabData(index)
        menu = QMenu(self)
        menu.addAction("移至新窗口", lambda: self.group.detach(self, note_id))
        if len(self.group.windows) > 1:
            menu.addAction("移至其它窗口…", lambda: self._transfer_tab(note_id))
        menu.exec(tabs.mapToGlobal(point))
        menu.deleteLater()

    def _transfer_tab(self, note_id) -> None:
        target = self.group.choose_target(self)
        if target is not None:
            self.group.transfer(self, target, note_id)

    def _install_shortcut_actions(self) -> None:
        self._shortcut_actions = {}
        excluded = {"撤销", "重做", "删除所选块"}  # Handled by CanvasView in its editing context.
        defaults = {"区域截图": "Ctrl+Alt+1", "全部屏幕": "Ctrl+Alt+3", "窗口截图…": "Ctrl+Alt+4"}
        menus = [menu for menu in self.findChildren(QMenu) if isValid(menu)]
        submenus = {menu.menuAction() for menu in menus}
        actions = dict.fromkeys(action for container in [*menus, self._capture_toolbar] if isValid(container)
                                for action in container.actions() if isValid(action))
        for action in actions:
            if not isValid(action) or action in submenus or isinstance(action, QWidgetAction):
                continue
            label = action.text()
            if not label or action.isSeparator() or label in excluded:
                continue
            key = f"action:{label}"
            default = defaults.get(label) or action.shortcut().toString(PORTABLE)
            self.shortcuts.register(key, label, (default,) if default else ())
            self._shortcut_actions[key] = action
            self.addAction(action)
        self.shortcuts.changed.connect(self._apply_shortcuts)
        self._apply_shortcuts()

    def _apply_shortcuts(self) -> None:
        for key, action in self._shortcut_actions.items():
            action.setShortcuts([QKeySequence.fromString(value, PORTABLE) for value in self.shortcuts.sequences(key)])

    def _global_capture(self) -> None:
        self._start_capture(self._capture.capture_region)

    @property
    def canvas(self):
        return self.workspace.canvas

    def _add_note_menu(self) -> None:
        if self.repository is None:
            return
        menu = self.menuBar().addMenu("笔记")
        for text, handler in (
            ("新建笔记…", self.workspace.prompt_note),
            ("保存", self.workspace.save_active),
            ("搜索…", self._search_notes),
            ("历史版本…", self.workspace.prompt_history),
            ("导入 .dnotes…", self._import_dnotes),
            ("导出 .dnotes…", lambda: self._export("dnotes")),
            ("导出 TXT…", lambda: self._export("txt")),
            ("导出 PNG…", lambda: self._export("png")),
            ("导出 PDF…", lambda: self._export("pdf")),
            ("新建文件夹…", self.workspace.prompt_folder),
            ("重命名所选项…", self.workspace.prompt_rename),
            ("移动所选项…", self.workspace.prompt_move),
            ("删除所选文件夹…", self.workspace.prompt_delete_folder),
        ):
            action = menu.addAction(text, handler)
            if handler == self.workspace.save_active:
                action.setShortcut(QKeySequence.StandardKey.Save)
            elif handler == self._search_notes:
                action.setShortcut(QKeySequence.StandardKey.Find)

    def _search_notes(self) -> None:
        dialog = SearchDialog(self.repository, self)
        if dialog.exec() and dialog.result:
            result = dialog.result
            try:
                self.workspace.open_note(result.note_id)
            except DnotesError as error:
                QMessageBox.warning(self, "无法打开笔记", error.message)
                return
            session = self.workspace.active
            if session and session.id == result.note_id and result.block_id in self.canvas.controller.items:
                self.canvas.controller.set_selection({result.block_id})
                self.canvas.centerOn(self.canvas.controller.items[result.block_id])
                self.canvas.setFocus()

    def _ocr_current(self, job: OcrJob) -> bool:
        session = self.workspace.sessions.get(job.note_id)
        if session is None:
            return True  # The repository checks the last persisted block for closed tabs.
        block = session.canvas.controller.document.blocks.get(job.block_id)
        return block is not None and block.image is not None and (
            block.image is job.data or sha256(block.image).hexdigest() == job.digest
        )

    def _auto_recognize(self, block_id) -> None:
        if self._auto_ocr.isChecked():
            self._recognize_image(block_id)

    def _recognize_image(self, block_id, *, retry: bool = False) -> None:
        session = self.workspace.active
        if session is None or self._ocr.status(session.id, block_id) is not None:
            return
        block = session.canvas.controller.document.blocks.get(block_id)
        if block is None or block.image is None:
            return
        saved = self.repository.submit_snapshot(session.snapshot()) if session.autosave.dirty else None
        self._ocr.submit(session.id, block_id, block.image, retry=retry, saved=saved)

    def _ocr_status(self, note_id, block_id, status: str) -> None:
        if self.workspace.active and self.workspace.active.id == note_id:
            self.statusBar().showMessage(status, 6000)

    def _ocr_result(self, note_id, block_id, result) -> None:
        message = "文字识别完成" if result.status == "success" else "图片中没有识别出文字"
        self._ocr_status(note_id, block_id, message)

    def _image_menu(self, block_id, position) -> None:
        session = self.workspace.active
        if session is None:
            return
        controller = session.canvas.controller
        block = controller.document.blocks.get(block_id)
        if block is None or block.image is None:
            return
        controller.set_selection({block_id})
        state = self._ocr.status(session.id, block_id)
        try:
            records = self.repository.asset_ocr(sha256(block.image).hexdigest())
        except DnotesError as error:
            QMessageBox.warning(self, "无法读取识别结果", error.message)
            records = ()
        result = next((record for record in records if record.status == "success" and record.text), None)
        menu = QMenu(self)
        recognize = menu.addAction("重新识别文字" if records else "识别文字")
        recognize.setEnabled(state is None)
        recognize.triggered.connect(lambda: self._recognize_image(block_id, retry=bool(records)))
        if state in ("等待识别", "识别中"):
            menu.addAction("取消识别", lambda: self._ocr.cancel(session.id, block_id))
        if result is not None:
            menu.addAction("查看识别结果…", lambda: self._view_ocr(result.text))
            menu.addAction("复制识别结果", lambda: QApplication.clipboard().setText(result.text))
            menu.addAction(
                "生成文字块", lambda: controller.add_text(
                    QPointF(block.x + block.width + 16, block.y), result.text, adaptive=True,
                ),
            )
        menu.exec(position)
        menu.deleteLater()

    def _apply_image_command(self, command: str) -> None:
        session = self.workspace.active
        if session is None or (block_id := session.canvas.controller.selected_picture()) is None:
            self.statusBar().showMessage("请先选中一张图片", 3500)
            return
        controller = session.canvas.controller
        if command == "cancel":
            if self._ocr.status(session.id, block_id) in ("等待识别", "识别中"):
                self._ocr.cancel(session.id, block_id)
            return
        block = controller.document.blocks[block_id]
        try:
            records = self.repository.asset_ocr(sha256(block.image).hexdigest())
        except DnotesError as error:
            self.statusBar().showMessage(error.message, 6000)
            return
        if command == "recognize":
            self._recognize_image(block_id, retry=bool(records))
            return
        result = next((record for record in records if record.status == "success" and record.text), None)
        if result is None:
            self.statusBar().showMessage("这张图片还没有文字识别结果", 3500)
        elif command == "copy":
            QApplication.clipboard().setText(result.text)
        elif command == "view":
            self._view_ocr(result.text)
        else:
            controller.add_text(QPointF(block.x + block.width + 16, block.y), result.text, adaptive=True)

    def _view_ocr(self, text: str) -> None:
        dialog = QMessageBox(self)
        dialog.setWindowTitle("识别结果")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        dialog.setText(text)
        dialog.exec()

    def _dispatch(self, name: str, *args) -> None:
        if self.canvas is not None:
            getattr(self.canvas.controller, name)(*args)

    def _export(self, extension: str) -> None:
        session = self.workspace.active
        if session is None:
            return
        canvas = session.canvas
        selected = None
        if extension in ("png", "pdf") and canvas.controller.selection:
            scope, accepted = QInputDialog.getItem(
                self, "导出范围", "范围：", ["整个笔记", "选中的内容块"], 0, False,
            )
            if not accepted:
                return
            if scope == "选中的内容块":
                selected = canvas.controller.selection.copy()
        title = ".dnotes" if extension == "dnotes" else extension.upper()
        path, _ = QFileDialog.getSaveFileName(
            self, f"导出 {title}", "", f"{title} (*.{extension})",
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not path:
            return
        destination = Path(path)
        if not destination.suffix:
            destination = destination.with_suffix(f".{extension}")
        overwrite = destination.exists()
        if overwrite and QMessageBox.question(
            self, "替换已有文件", "目标文件已存在。是否替换？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        canvas.controller.commit_edit()
        try:
            snapshot = session.snapshot()
            pages = 0
            if extension == "txt":
                export_txt(snapshot, destination, ocr=self.repository.note_ocr(snapshot.id), overwrite=overwrite)
            elif extension == "dnotes":
                export_note(snapshot, destination, ocr=self.repository.note_ocr(snapshot.id), overwrite=overwrite)
            elif extension == "png":
                export_png(snapshot, destination, selected=selected, overwrite=overwrite)
            else:
                pages = export_pdf(snapshot, destination, selected=selected, overwrite=overwrite)
        except (DnotesError, OSError, ValueError) as error:
            QMessageBox.warning(self, "导出失败", str(error))
        else:
            message = f"{title} 已导出"
            if pages > 1:
                message += f"（{pages} 页，跨页内容按页分割）"
            self.statusBar().showMessage(message, 6000)

    def dragEnterEvent(self, event):
        if self.repository is not None and dropped_notes(event):
            accept_copy(event)
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        paths = dropped_notes(event)
        if self.repository is None or not paths:
            event.ignore()
            return
        accept_copy(event)
        self._drop_notes(paths, None, self.workspace.sidebar.topLevelItemCount())

    def _drop_notes(self, paths, folder_id, index):
        imported = []
        failures = []
        for path in paths:
            try:
                snapshot, ocr = import_note(path, folder_id)
                name = path.stem.strip()
                if not name:
                    raise ValueError("笔记名称不能为空。")
                self.repository.import_note(replace(snapshot, title=name), ocr, index=index + len(imported))
                imported.append(snapshot.id)
            except (DnotesError, OSError, ValueError) as error:
                failures.append(f"{path.name} — {error}")
        if imported:
            self._show_import(imported[-1])
            self.statusBar().showMessage(f"已导入 {len(imported)} 篇笔记", 5000)
        if failures:
            QMessageBox.warning(self, "导入失败", "\n".join(failures))

    def _show_import(self, note_id):
        self.workspace.refresh_tree()
        self.workspace.catalog_changed.emit()
        self.workspace.open_note(note_id)
        self.workspace.reveal_note(note_id)

    def _import_dnotes(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "导入 Dnotes 笔记", "", "Dnotes (*.dnotes *.dnote)")
        if not path:
            return
        try:
            snapshot, ocr = import_note(Path(path), self.workspace.destination_folder())
            name, accepted = QInputDialog.getText(
                self, "导入笔记", f"笔记名称（包内原标题：{snapshot.title}）", text=Path(path).stem,
            )
            if not accepted:
                return
            if not name.strip():
                raise ValueError("笔记名称不能为空。")
            self.repository.import_note(replace(snapshot, title=name.strip()), ocr)
            self._show_import(snapshot.id)
        except (DnotesError, OSError, ValueError) as error:
            QMessageBox.warning(self, "导入失败", str(error))

    def _active_changed(self) -> None:
        canvas = self.canvas
        available = canvas is not None
        if not available and self._mode == "sticky":
            self.set_mode("full")
        for control in (self._editing_menu, self._layout_menu, self._insert_menu, self._format_menu,
                        self._capture_toolbar, self._sticky_action):
            control.setEnabled(available)
        mode = canvas.controller.document.layout_mode if available else None
        for action in self._layout_modes.actions():
            action.setChecked(action.data() == mode)
        visible = canvas.grid_visible if available else False
        self._grid_action.blockSignals(True)
        self._grid_action.setChecked(visible)
        self._grid_action.blockSignals(False)
        session = self.workspace.active
        self.statusBar().showMessage(session.autosave.status if session else "")

    def _add_canvas_menus(self) -> None:
        editing = self._editing_menu = self.menuBar().addMenu("编辑")
        editing.addAction("撤销", lambda: self._dispatch("undo"))
        editing.addAction("重做", lambda: self._dispatch("redo"))
        editing.addAction("删除所选块", lambda: self._dispatch("remove_selection"))
        editing.addAction("调整所选块宽度…", self._resize_selection)

        layout = self._layout_menu = self.menuBar().addMenu("布局")
        self._layout_modes = QActionGroup(self)
        for mode, title in (("free", "自由布局"), ("grid", "网格吸附"), ("auto", "自动排版")):
            action = layout.addAction(title)
            action.setData(mode)
            action.setCheckable(True)
            action.setChecked(mode == "free")
            self._layout_modes.addAction(action)
        self._layout_modes.triggered.connect(self._switch_layout)
        layout.addSeparator()
        self._grid_action = layout.addAction("显示网格")
        self._grid_action.setCheckable(True)
        self._grid_action.toggled.connect(self._show_grid)
        self._watched_canvas = None
        self.workspace.active_changed.connect(self._watch_layout)
        self._watch_layout()

    def _switch_layout(self, action) -> None:
        self._dispatch("switch_layout", action.data())
        self._active_changed()

    def _watch_layout(self) -> None:
        if self._watched_canvas is self.canvas:
            return
        if self._watched_canvas is not None:
            self._watched_canvas.controller.history.indexChanged.disconnect(self._active_changed)
        self._watched_canvas = self.canvas
        if self.canvas is not None:
            self.canvas.controller.history.indexChanged.connect(self._active_changed)

    def _show_grid(self, visible: bool) -> None:
        canvas = self.canvas
        if canvas is not None:
            canvas.set_grid_visible(visible)

    def _add_window_menu(self) -> None:
        menu = self.menuBar().addMenu("窗口")
        self._sticky_action = menu.addAction("便签模式")
        self._sticky_action.setIcon(line_icon("sticky"))
        self._sticky_action.setCheckable(True)
        self._sticky_action.toggled.connect(lambda checked: self.set_mode("sticky" if checked else "full"))
        self._sidebar_action = menu.addAction("显示侧栏")
        self._sidebar_action.setCheckable(True)
        self._sidebar_action.setChecked(self._sidebar_visible)
        self._sidebar_action.toggled.connect(self._toggle_sidebar)
        menu.addAction("透明度…", self._choose_opacity)
        menu.addAction("恢复不透明", lambda: self.set_opacity(1))
        self._window_toolbar = self.addToolBar("窗口")
        self._window_toolbar.setMovable(False)
        self._window_toolbar.setFloatable(False)
        self._window_toolbar.addAction(self._sticky_action)
        self._topmost_action = self._window_toolbar.addAction(line_icon("pin"), "置顶")
        self._topmost_action.setCheckable(True)
        self._topmost_action.setShortcut(QKeySequence("Ctrl+Shift+T"))
        self._topmost_action.toggled.connect(self.set_topmost)
        menu.addAction(self._topmost_action)
        if self.repository is not None:
            menu.addAction("下一个页签", lambda: self._step_tab(1)).setShortcut(QKeySequence("Ctrl+Tab"))
            menu.addAction("上一个页签", lambda: self._step_tab(-1)).setShortcut(QKeySequence("Ctrl+Shift+Tab"))
            menu.addAction("关闭当前页签", self._close_current_tab).setShortcut(QKeySequence("Ctrl+W"))
        if self.group is not None:
            menu.addAction("将当前页签移至新窗口", self._detach_active)
            menu.addAction("将此窗口的页签合并到其它窗口…", lambda: self.group.merge(self))
            menu.addAction("退出 Dnotes", lambda: self.group.quit(self))

    def _step_tab(self, step: int) -> None:
        tabs = self.workspace.tabs
        if tabs.count():
            tabs.setCurrentIndex((tabs.currentIndex() + step) % tabs.count())

    def _close_current_tab(self) -> None:
        index = self.workspace.tabs.currentIndex()
        if index >= 0:
            self.workspace.close_tab(index)

    def _detach_active(self) -> None:
        if self.workspace.active is not None:
            self.group.detach(self, self.workspace.active.id)

    def _toggle_sidebar(self, visible: bool) -> None:
        self._sidebar_visible = visible
        self.workspace.set_navigation_visible(self._mode == "full", visible)

    def createPopupMenu(self) -> None:
        # The arrow controls both top toolbars together.
        return None

    def _toggle_toolbars(self) -> None:
        self._toolbars_collapsed[self._mode] = not self._toolbars_collapsed[self._mode]
        self._apply_toolbar_visibility(animate=True)
        if self.repository is not None:
            self._navigation_timer.start()

    def _apply_toolbar_visibility(self, *, animate=False) -> None:
        collapsed = self._toolbars_collapsed[self._mode]
        sticky = self._mode == "sticky"
        self.workspace.reserve_tab_corner(collapsed and not sticky)
        self._toolbar_button.set_state(collapsed, sticky, animate=animate)

    def set_mode(self, mode: str) -> None:
        if mode not in ("full", "sticky"):
            raise ValueError("Unknown window mode")
        if mode == "sticky" and self.canvas is None:
            self._sticky_action.setChecked(False)
            return
        self._mode = mode
        if self._sticky_action.isChecked() != (mode == "sticky"):
            self._sticky_action.setChecked(mode == "sticky")
        self.workspace.set_navigation_visible(mode == "full", self._sidebar_visible)
        self._sidebar_action.setEnabled(mode == "full")
        self._apply_toolbar_visibility()

    def set_topmost(self, enabled: bool) -> None:
        flag = Qt.WindowType.WindowStaysOnTopHint
        if bool(self.windowFlags() & flag) != enabled:
            handle = self.windowHandle()
            if handle is None:
                self.setWindowFlag(flag, enabled)
            else:
                # Update the native layer in place. QWidget.setWindowFlag hides a live window.
                handle.setFlag(flag, enabled)
                flags = self.windowFlags()
                self.overrideWindowFlags(flags | flag if enabled else flags & ~flag)
        if self._topmost_action.isChecked() != enabled:
            self._topmost_action.setChecked(enabled)

    def set_opacity(self, opacity: float) -> None:
        self.setWindowOpacity(min(1, max(0.4, opacity)))

    def _choose_opacity(self) -> None:
        current = round(self.windowOpacity() * 100)
        value, accepted = QInputDialog.getInt(self, "窗口透明度", "不透明度（%）：", current, 40, 100)
        if accepted:
            self.set_opacity(value / 100)

    def _restore_window(self, settings: dict) -> None:
        encoded = settings.get("geometry")
        if isinstance(encoded, str):
            self.restoreGeometry(QByteArray.fromBase64(encoded.encode("utf-8")))
        self.set_topmost(settings.get("topmost") is True)
        self.ensure_visible_geometry()
        opacity = settings.get("opacity", 1)
        self.set_opacity(opacity if isinstance(opacity, (float, int)) else 1)
        self.set_mode("sticky" if settings.get("mode") == "sticky" else "full")

    def ensure_visible_geometry(self) -> None:
        geometry = self.geometry()
        top = QRect(geometry.topLeft(), geometry.size())
        top.setHeight(min(40, geometry.height()))
        for screen in QGuiApplication.screens():
            intersection = top.intersected(screen.availableGeometry())
            if intersection.width() >= min(120, top.width()) and intersection.height() >= 24:
                return
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            available = screen.availableGeometry()
            self.resize(self.size().boundedTo(available.size()))
            self.move(available.center() - self.rect().center())

    def _window_settings(self) -> dict:
        settings = self.workspace.navigation()
        settings.update(
            geometry=bytes(self.saveGeometry().toBase64()).decode("ascii"),
            opacity=self.windowOpacity(), mode=self._mode, sidebar=self._sidebar_visible,
            topmost=bool(self.windowFlags() & Qt.WindowType.WindowStaysOnTopHint),
            toolbars_collapsed=dict(self._toolbars_collapsed),
            auto_ocr=self._auto_ocr.isChecked(),
        )
        return settings

    def _save_window_settings(self) -> None:
        if self.group is not None:
            self.group.save()
        else:
            self.repository.save_settings("window/workspace", self._window_settings())

    def _remember_window(self) -> None:
        try:
            self._save_window_settings()
        except DnotesError as error:
            self.statusBar().showMessage(f"导航状态保存失败：{error.message}")

    def closeEvent(self, event) -> None:
        if self.group is not None and not self._closed:
            if not self.group.exiting and (
                not self.workspace.flush_all() or not self.group.save_or_confirm(self, omit=self)
            ):
                event.ignore()
                return
            self._navigation_timer.stop()
            self._closed = True
            self.workspace.stop_saving()
            self.group.removed(self)
        if self.repository is not None and not self._closed:
            if not self.workspace.flush_all():
                event.ignore()
                return
            self._navigation_timer.stop()
            try:
                self._save_window_settings()
            except DnotesError as error:
                choice = QMessageBox.warning(
                    self, "窗口设置保存失败", error.message,
                    QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                    QMessageBox.StandardButton.Cancel,
                )
                if choice != QMessageBox.StandardButton.Discard:
                    event.ignore()
                    return
            self._closed = True
            self.workspace.stop_saving()
            if self._ocr is not None:
                self._ocr.close()
        if self._owns_shortcuts:
            self.shortcuts.close()
        super().closeEvent(event)

    def _resize_selection(self) -> None:
        if self.canvas is None:
            return
        controller = self.canvas.controller
        if len(controller.selection) != 1:
            return
        block = controller.document.blocks[next(iter(controller.selection))]
        width, accepted = QInputDialog.getDouble(
            self, "调整内容块大小", "宽度（逻辑像素）", block.width, 1, 10000, 2,
        )
        if accepted:
            controller.resize_selection(width)

    def _insert_code(self) -> None:
        if self.canvas is None:
            return
        modes = {"纯文本": "plain", "Python": "python", "SQL": "sql"}
        anchor = self.canvas.insertion_point()
        language, accepted = QInputDialog.getItem(self, "代码块", "语法高亮：", list(modes), 0, False)
        if accepted:
            self.canvas.setFocus()
            controller = self.canvas.controller
            block_id = controller.add_text(anchor, code_language=modes[language])
            controller.begin_text(block_id)

    def _add_format_menu(self) -> None:
        menu = self._format_menu = QMenu(self)
        self._format_target = None
        menu.aboutToHide.connect(self._format_menu_closed)
        menu.addAction("字体和字号…", self._choose_font)
        menu.addAction("文字颜色…", self._choose_text_color)
        menu.addSeparator()
        for label, style in (("加粗", "bold"), ("斜体", "italic"), ("下划线", "underline")):
            menu.addAction(label, lambda checked=False, kind=style: self._toggle_style(kind))
        alignment = menu.addMenu("段落对齐")
        for label, mode in (
            ("左对齐", Qt.AlignmentFlag.AlignLeft), ("居中", Qt.AlignmentFlag.AlignHCenter),
            ("右对齐", Qt.AlignmentFlag.AlignRight), ("两端对齐", Qt.AlignmentFlag.AlignJustify),
        ):
            alignment.addAction(label, lambda checked=False, value=mode: self._format(lambda editor: editor.align(value)))
        menu.addSeparator()
        for label, style, checklist in (
            ("项目符号列表", QTextListFormat.Style.ListDisc, False),
            ("编号列表", QTextListFormat.Style.ListDecimal, False),
            ("勾选框列表", QTextListFormat.Style.ListDisc, True),
        ):
            menu.addAction(label, lambda checked=False, kind=style, boxes=checklist: self._format(
                lambda editor: editor.apply_list(kind, checklist=boxes), list_action=True,
            ))

    def _show_text_format_menu(self, position) -> None:
        controller = self.canvas.controller
        if len(controller.selection) > 1 and controller.selected_text_blocks():
            self._format_target = None
            self._format_menu.popup(position)
            return
        editor = controller.text_editor_for_formatting()
        if editor is None:
            return
        self._format_target = (editor, editor.textCursor())
        self._format_menu.popup(position)

    def _format_menu_closed(self) -> None:
        # Qt hides a popup before it delivers the selected action.
        target = self._format_target
        QTimer.singleShot(0, lambda: self._clear_format_target(target))

    def _clear_format_target(self, target) -> None:
        if self._format_target is target:
            self._format_target = None

    def _format(self, operation=None, *, choose_style=None, list_action=False) -> None:
        if self.canvas is None:
            return
        target, self._format_target = self._format_target, None
        self.canvas.setFocus()
        controller = self.canvas.controller
        if len(controller.selection) > 1 and controller.editing is None:
            blocks = controller.selected_text_blocks()
            if not blocks:
                return
            if choose_style is not None:
                style = choose_style([controller.editors[block.id] for block in blocks])
                if style is None:
                    return
                controller.format_blocks(blocks, lambda item: item.apply_format(style))
            else:
                controller.format_blocks(blocks, operation)
            return
        editor = controller.text_editor_for_formatting()
        if editor is None or (target is not None and target[0] is not editor):
            return
        if target is not None:
            cursor = target[1]
            if not list_action and not cursor.hasSelection():
                cursor.select(QTextCursor.SelectionType.Document)
            editor.setTextCursor(cursor)
        editor.formatting = True
        try:
            if choose_style is None:
                operation(editor)
            else:
                cursor = editor.textCursor()
                style = choose_style([editor])
                editor.setTextCursor(cursor)
                if style is not None:
                    editor.apply_format(style)
        finally:
            editor.formatting = False
            if editor.editing:
                editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def _toggle_style(self, kind: str) -> None:
        def choose(editors):
            formats = [editor.textCursor().charFormat() for editor in editors]
            style = QTextCharFormat()
            if kind == "bold":
                active = all(fmt.fontWeight() >= QFont.Weight.Bold for fmt in formats)
                style.setFontWeight(QFont.Weight.Normal if active else QFont.Weight.Bold)
            elif kind == "italic":
                style.setFontItalic(not all(fmt.fontItalic() for fmt in formats))
            else:
                style.setFontUnderline(not all(fmt.fontUnderline() for fmt in formats))
            return style
        self._format(choose_style=choose)

    def _choose_font(self) -> None:
        def choose(editors):
            cursor = editors[0].textCursor()
            accepted, font = QFontDialog.getFont(cursor.charFormat().font(), self, "字体和字号")
            if accepted:
                style = QTextCharFormat()
                style.setFont(font)
                return style
        self._format(choose_style=choose)

    def _choose_text_color(self) -> None:
        def choose(editors):
            cursor = editors[0].textCursor()
            color = QColorDialog.getColor(cursor.charFormat().foreground().color(), self, "文字颜色")
            if color.isValid():
                style = QTextCharFormat()
                style.setForeground(color)
                return style
        self._format(choose_style=choose)

    def _start_capture(self, capture, *args, **options) -> None:
        if self.canvas is not None:
            self._capture_canvas = self.canvas
            self._capture_anchor = self.canvas.insertion_point()
            capture(*args, **options)

    def _choose_capture_target(self) -> None:
        try:
            targets = window_targets(os.getpid())
        except OSError as error:
            self._capture_failed(str(error))
            return
        if not targets:
            self._capture_failed("没有可用的窗口。")
            return
        counts = Counter(target.title for target in targets)
        choices = {target.title if counts[target.title] == 1 else f"{target.title} ({target.handle:#x})": target
                   for target in targets}
        name, accepted = QInputDialog.getItem(self, "窗口截图", "选择窗口：", list(choices), 0, False)
        if accepted:
            self._start_capture(self._capture.capture_window, choices[name])

    def _insert_capture(self, result: CaptureResult) -> None:
        try:
            self._capture_canvas.controller.add_image(self._capture_anchor, result.image)
        except ValueError as error:
            self._capture_failed(str(error))
            return
        QApplication.clipboard().setImage(result.image)

    def _capture_failed(self, message: str) -> None:
        QMessageBox.warning(self, "截图失败", message)

    def _insert_image(self) -> None:
        if self.canvas is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "插入图片", "", "图片 (*.png *.jpg *.jpeg *.bmp *.webp)",
        )
        if path:
            try:
                self.canvas.controller.import_image(self.canvas.insertion_point(), path)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, "无法插入图片", str(error))
