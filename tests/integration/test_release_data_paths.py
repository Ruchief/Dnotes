"""Release data locations and the noninteractive upgrade backup entry point."""

import sys
from uuid import uuid4

from dnotes.domain.document import NoteSnapshot
from dnotes.main import backup_only, default_data_directory
from dnotes.storage.repository import NoteRepository


def test_frozen_portable_uses_app_adjacent_data_and_backup(tmp_path, monkeypatch):
    app = tmp_path / "Dnotes.exe"
    app.touch()
    (tmp_path / "portable.flag").touch()
    monkeypatch.setattr(sys, "executable", str(app))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    data = tmp_path / "data"
    assert default_data_directory() == data
    assert backup_only(data) == 1
    note = NoteSnapshot(uuid4(), "portable backup", 0, ())
    with NoteRepository(data) as repository:
        repository.save_snapshot(note)
    assert backup_only(data) == 0
    archived, = (data / "backups").iterdir()
    with NoteRepository(archived) as repository:
        assert repository.load_note(note.id) == note
