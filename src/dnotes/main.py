"""Command-line entry point for the Dnotes desktop application."""

import argparse
import ctypes
import sys
from datetime import UTC, datetime
from importlib.metadata import version
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QStandardPaths
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

import dnotes
from dnotes.domain.errors import DnotesError
from dnotes.platform.quick_note import QuickNoteServer, request_quick_note
from dnotes.storage.repository import NoteRepository
from dnotes.ui.windows import WindowGroup


def default_data_directory() -> Path | None:
    executable = Path(sys.executable).resolve()
    if getattr(sys, "frozen", False) and (executable.parent / "portable.flag").is_file():
        return executable.parent / "data"
    local_data = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
    return Path(local_data) / "Dnotes" if local_data else None


def backup_only(root: Path | None) -> int:
    if root is None or not (root / "notes.db").is_file():
        return 1
    timestamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    with NoteRepository(root) as repository:
        repository.backup(root / "backups" / f"backup-{timestamp}-{uuid4().hex[:8]}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Dnotes")
    parser.add_argument("--data-dir", type=Path, help="Use a separate Dnotes data directory")
    parser.add_argument("--new-note", action="store_true", help="Open a new note in the local library")
    parser.add_argument("--backup-only", action="store_true", help="Back up a closed notes database and exit")
    parser.add_argument("--verify-runtime", action="store_true", help="Verify local Qt and OCR resources and exit")
    args = parser.parse_args()
    root = args.data_dir or default_data_directory()
    if args.backup_only:
        try:
            return backup_only(root)
        except DnotesError:
            return 1
    # Match the installed shortcuts before Qt creates any native windows.
    ctypes.OleDLL("shell32").SetCurrentProcessExplicitAppUserModelID("Dnotes.Desktop")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("Dnotes")
    app.setApplicationVersion(version("dnotes"))
    app.setWindowIcon(QIcon(str(Path(dnotes.__file__).parent / "resources" / "Dnotes.ico")))
    if args.verify_runtime:
        from dnotes.services.runtime_check import verify_runtime

        return verify_runtime()
    try_forward = args.new_note
    while True:
        if root is None:
            selected = QFileDialog.getExistingDirectory(None, "选择可写的 Dnotes 数据目录")
            if not selected:
                return 1
            root = Path(selected)
        try:
            repository = NoteRepository(root)
        except DnotesError as error:
            if error.code == "data_in_use" and try_forward:
                try_forward = False
                requested = request_quick_note(root)
                if requested is None:
                    continue  # The previous writer may have closed before accepting the request.
                if requested:
                    return 0
                QMessageBox.warning(None, "无法确认新建笔记", "请先在已打开的 Dnotes 中检查结果，再重试。")
                return 1
            QMessageBox.warning(None, "无法打开 Dnotes", error.message)
            if error.code not in ("data_directory", "storage_io", "wal_unavailable"):
                return 1
            root = None
        else:
            break
    with repository:
        try:
            group = WindowGroup(repository)
            window = group.restore(new_note=args.new_note)
        except DnotesError as error:
            QMessageBox.warning(None, "无法打开 Dnotes", error.message)
            return 1
        quick_note_server = QuickNoteServer(repository.root, group.create_quick_note)
        if not quick_note_server.isListening():
            window.statusBar().showMessage("桌面快速新建入口不可用。", 10000)
        try:
            return app.exec()
        finally:
            quick_note_server.close()


if __name__ == "__main__":
    raise SystemExit(main())
