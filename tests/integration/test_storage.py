"""M1-1 verification against real temporary Windows SQLite databases."""

import errno
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from dnotes.domain.document import DocumentModel, Placement
from dnotes.domain.errors import DnotesError
from dnotes.storage import database, schema
from dnotes.storage.database import connect
from dnotes.storage.repository import NoteRepository


def example_note():
    document = DocumentModel()
    text = document.add_block(-25, 10, 240, 45, text="中文 <测试>")
    image_bytes = b"\x89PNG\r\n\x1a\nexample-original-bytes"
    document.add_block(25, -10, 24, 36, image=image_bytes, image_size=(120, 180))
    document.add_block(50, -10, 24, 36, image=image_bytes, image_size=(120, 180))
    snapshot = document.snapshot(uuid4(), "本地笔记")
    auto = Placement(text.id, 16, 32, 180, 45, 0)
    return replace(snapshot, layout_mode="grid", auto_placements=(auto,))


def test_reopen_round_trips_blocks_layout_index_and_deduplicated_assets(tmp_path):
    note = replace(example_note(), auto_reference_width=680)
    with NoteRepository(tmp_path) as repository:
        assert repository.save_snapshot(note)
        assert not repository.save_snapshot(note)
        assert repository.list_notes() == ((note.id, note.title),)
        with connect(repository.path) as db:
            assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            assert db.execute("PRAGMA synchronous").fetchone()[0] == 2
            assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
            assert db.execute("PRAGMA user_version").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM assets").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM placements WHERE mode = 'free'").fetchone()[0] == 3
            assert db.execute("SELECT text FROM search_text WHERE text <> ''").fetchone()[0] == "中文 <测试>"
            payload = json.loads(db.execute("SELECT payload_json FROM blocks WHERE type = 'text'").fetchone()[0])
            assert payload["html"] == "中文 &lt;测试&gt;"
            assert not db.execute("PRAGMA foreign_key_check").fetchall()
        assert len(list(repository.assets.root.iterdir())) == 1

    with NoteRepository(tmp_path) as repository:
        assert repository.load_note(note.id) == note


def test_write_queue_prevents_stale_snapshots_overwriting_newer_ones(tmp_path):
    note = example_note()
    newest = replace(note, revision=note.revision + 2, title="最新")
    pending = replace(note, revision=note.revision + 1, title="旧版本")
    with NoteRepository(tmp_path) as repository:
        first = repository.submit_snapshot(note)
        newer = repository.submit_snapshot(newest)
        stale = repository.submit_snapshot(pending)
        assert (first.result(), newer.result(), stale.result()) == (True, True, False)
        assert repository.load_note(note.id) == newest


def test_move_increments_revision_and_rejects_missing_folder(tmp_path):
    note = example_note()
    folder = uuid4()
    with NoteRepository(tmp_path) as repository:
        repository.save_snapshot(note)
        with pytest.raises(DnotesError) as missing:
            repository.move_note(note.id, folder)
        assert missing.value.code == "folder_missing"
        assert repository.load_note(note.id) == note
        with connect(repository.path) as db:
            db.execute("INSERT INTO folders(id, name, sort_order) VALUES (?, '文件夹', 0)", (str(folder),))
        assert repository.move_note(note.id, folder)
        assert not repository.move_note(note.id, folder)
        assert not repository.save_snapshot(note)
        stored = repository.load_note(note.id)
        assert stored.folder_id == folder
        assert stored.revision == note.revision + 1
        assert repository.move_note(note.id, None)
        assert repository.load_note(note.id).folder_id is None


def test_saved_auto_order_reloads_alongside_free_positions(tmp_path):
    document = DocumentModel()
    first = document.add_block(-150, 10, 240, 40, text="first")
    second = document.add_block(35, -90, 240, 60, text="second")
    document.auto_reference_width = 320
    document.apply_state(replace(document.state(), layout_mode="auto", auto_order=(second.id, first.id)))
    snapshot = document.snapshot(uuid4(), "两套布局")
    with NoteRepository(tmp_path) as repository:
        repository.save_snapshot(snapshot)
        stored = repository.load_note(snapshot.id)
    reloaded = DocumentModel.from_snapshot(stored)
    assert reloaded.snapshot(snapshot.id, snapshot.title) == snapshot
    assert reloaded.auto_placements()[1].y == 76
    assert reloaded.blocks[first.id].x == -150


def test_disk_full_and_sqlite_failure_preserve_revision_content_and_index(tmp_path, monkeypatch):
    note = example_note()
    with NoteRepository(tmp_path) as repository:
        repository.save_snapshot(note)
        new_image = replace(note.blocks[1], image=b"new image bytes")
        updated = replace(note, revision=note.revision + 1, blocks=(note.blocks[0], new_image))

        def disk_full(_file_descriptor):
            raise OSError(errno.ENOSPC, "simulated disk full")

        with monkeypatch.context() as patch:
            patch.setattr("dnotes.storage.assets.os.fsync", disk_full)
            with pytest.raises(DnotesError) as failure:
                repository.save_snapshot(updated)
            assert failure.value.code == "storage_io"
            assert repository.load_note(note.id) == note
            assert len(list(repository.assets.root.iterdir())) == 1

        with connect(repository.path) as db:
            db.execute(
                """CREATE TRIGGER test_failed_index BEFORE INSERT ON search_text
                   BEGIN SELECT RAISE(ABORT, 'index write failed'); END"""
            )
        with pytest.raises(DnotesError) as failure:
            repository.save_snapshot(updated)
        assert failure.value.code == "storage_io"
        assert repository.load_note(note.id) == note
        with connect(repository.path) as db:
            assert db.execute("SELECT count(*) FROM search_text").fetchone()[0] == 3
            assert db.execute("SELECT count(*) FROM assets").fetchone()[0] == 1
            db.execute("DROP TRIGGER test_failed_index")
        assert repository.save_snapshot(updated)
        assert repository.load_note(note.id) == updated


@pytest.mark.parametrize("failure", ["transient", "locked", "collision", "disk_full"])
def test_backup_rename_preserves_data_and_bounds_retries(tmp_path, monkeypatch, failure):
    destination = tmp_path / "backup"
    note = example_note()
    rename = Path.rename
    attempts = []
    delays = []

    def simulate_lock(source, target):
        if target != destination:
            return rename(source, target)
        attempts.append(source)
        if failure == "transient" and len(attempts) > 2:
            return rename(source, target)
        if failure == "collision":
            destination.mkdir()
            (destination / "existing").write_bytes(b"previous")
        if failure == "disk_full":
            raise OSError(errno.ENOSPC, "disk full")
        error = PermissionError("temporarily locked")
        error.winerror = 5 if len(attempts) == 1 else 32
        raise error

    with NoteRepository(tmp_path / "data") as repository:
        repository.save_snapshot(note)
        monkeypatch.setattr(Path, "rename", simulate_lock)
        monkeypatch.setattr(database, "sleep", delays.append)
        if failure == "transient":
            assert repository.backup(destination) == destination
            assert (destination / "manifest.json").is_file()
            assert len(attempts) == 3 and len(delays) == 2
        else:
            with pytest.raises(DnotesError) as exc:
                repository.backup(destination)
            assert exc.value.code == ("backup_exists" if failure == "collision" else "storage_io")
            if failure == "collision":
                assert (destination / "existing").read_bytes() == b"previous"
            else:
                assert not destination.exists()
            assert len(attempts) == (5 if failure == "locked" else 1)
        assert len(set(attempts)) == 1 and sum(delays) < 0.5
        assert not list(tmp_path.glob(".backup-*"))
        assert repository.load_note(note.id) == note


def test_wal_backup_contains_only_referenced_assets_including_history(tmp_path):
    note = example_note()
    with NoteRepository(tmp_path / "data") as repository:
        repository.save_snapshot(note)
        history_data = b"history-only bytes"
        history = repository.assets.put(history_data)
        orphan = repository.assets.put(b"unreferenced")
        revision_id = str(uuid4())
        with connect(repository.path) as db:
            db.execute("INSERT INTO assets VALUES (?, ?, 'application/octet-stream', ?, NULL, NULL)",
                       (history, f"assets/{history}", len(history_data)))
            db.execute("INSERT INTO revisions VALUES (?, ?, 1, '{}', '2026-12-14T00:00:00Z', 'test')",
                       (revision_id, str(note.id)))
            db.execute("INSERT INTO revision_assets VALUES (?, ?)", (revision_id, history))
            db.execute("BEGIN")
            db.execute("SELECT count(*) FROM notes").fetchone()
            newest = replace(note, revision=note.revision + 1, title="WAL 中已提交标题")
            repository.save_snapshot(newest)
            backup = repository.backup(tmp_path / "backup")
            with pytest.raises(DnotesError, match="已存在"):
                repository.backup(backup)

    current = hashlib.sha256(note.blocks[1].image).hexdigest()
    assert json.loads((backup / "manifest.json").read_text(encoding="utf-8")) == {
        "schema_version": 1, "assets": sorted([current, history]),
        "database_sha256": hashlib.sha256((backup / "notes.db").read_bytes()).hexdigest(),
    }
    assert (backup / "assets" / history).read_bytes() == history_data
    assert not (backup / "assets" / orphan).exists()
    with NoteRepository(backup) as restored:
        assert restored.load_note(note.id) == newest

    cutoff = datetime.now(UTC) - timedelta(minutes=1)
    with NoteRepository(tmp_path / "data") as repository:
        former_time = cutoff.timestamp() - 1
        for digest in (history, current, orphan):
            os.utime(repository.assets.path(digest), (former_time, former_time))
        fresh = repository.assets.put(b"new orphan")
        assert repository.collect_unreferenced(cutoff) == (orphan,)
        assert not repository.assets.path(orphan).exists()
        assert all(repository.assets.path(digest).is_file() for digest in (history, current, fresh))


def test_failed_migration_rolls_back_and_retains_pre_upgrade_backup(tmp_path, monkeypatch):
    note = example_note()
    with NoteRepository(tmp_path) as repository:
        repository.save_snapshot(note)
    v1 = schema.MIGRATIONS
    with monkeypatch.context() as patch:
        patch.setattr(schema, "MIGRATIONS", (*v1, ("CREATE TABLE new_table (value TEXT)", "INVALID SQL")))
        with pytest.raises(DnotesError) as failure:
            NoteRepository(tmp_path)
        assert failure.value.code == "migration_failed"

    with NoteRepository(tmp_path) as repository:
        assert repository.load_note(note.id) == note
        with connect(repository.path) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 1
            assert db.execute("SELECT name FROM sqlite_master WHERE name = 'new_table'").fetchone() is None
    backup, = (tmp_path / "backups").iterdir()
    with NoteRepository(backup) as previous:
        assert previous.load_note(note.id) == note

    monkeypatch.setattr(schema, "MIGRATIONS", (*v1, ("CREATE TABLE new_table (value TEXT)",)))
    with NoteRepository(tmp_path) as upgraded:
        assert upgraded.load_note(note.id) == note
        with connect(upgraded.path) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 2


def test_exclusive_data_directory_and_corrupt_assets(tmp_path):
    note = example_note()
    with NoteRepository(tmp_path) as repository:
        with pytest.raises(DnotesError) as conflict:
            NoteRepository(tmp_path)
        assert conflict.value.code == "data_in_use"
        repository.save_snapshot(note)
        asset, = repository.assets.root.iterdir()
        asset.write_bytes(b"damaged")
        with pytest.raises(DnotesError) as corrupt:
            repository.load_note(note.id)
        assert corrupt.value.code == "asset_corrupt"
    with NoteRepository(tmp_path) as reopened:
        assert reopened.list_notes() == ((note.id, note.title),)


def test_future_and_unversioned_databases_are_preserved(tmp_path):
    target = tmp_path / "notes.db"
    with connect(target) as db:
        db.execute("CREATE TABLE other_app(value TEXT)")
        db.execute("INSERT INTO other_app VALUES ('keep')")
    initial = target.read_bytes()
    with pytest.raises(DnotesError) as unversioned:
        NoteRepository(tmp_path)
    assert unversioned.value.code == "schema_unknown"
    assert target.read_bytes() == initial
    with connect(target) as db:
        db.execute("PRAGMA user_version = 99")
    with pytest.raises(DnotesError) as future:
        NoteRepository(tmp_path)
    assert future.value.code == "schema_version"
    with sqlite3.connect(target) as db:
        assert db.execute("SELECT value FROM other_app").fetchone()[0] == "keep"
        assert db.execute("PRAGMA user_version").fetchone()[0] == 99


def test_interrupted_writer_releases_lock_and_uncommitted_rows_roll_back(tmp_path):
    note = example_note()
    with NoteRepository(tmp_path) as repository:
        repository.save_snapshot(note)
    code = """
import os
import sys
from pathlib import Path
from dnotes.storage.database import connect
from dnotes.storage.repository import NoteRepository
repo = NoteRepository(Path(sys.argv[1]))
with connect(repo.path) as db:
    db.execute("BEGIN IMMEDIATE")
    db.execute("UPDATE notes SET title = 'uncommitted' WHERE id = ?", (sys.argv[2],))
    os._exit(35)
"""
    process = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path), str(note.id)],
        capture_output=True, timeout=10,
    )
    assert process.returncode == 35, process.stderr.decode(errors="replace")
    with NoteRepository(tmp_path) as repository:
        assert repository.load_note(note.id) == note


def test_history_snapshot_guards_revision_and_keeps_only_required_resources(tmp_path):
    note = replace(example_note(), auto_reference_width=680)
    with NoteRepository(tmp_path) as repository:
        repository.save_snapshot(note)
        with pytest.raises(DnotesError) as stale:
            repository.archive_revision(note.id, note.revision - 1, "manual")
        assert stale.value.code == "history_revision_changed"
        assert not repository.list_revisions(note.id)
        first = repository.archive_revision(note.id, note.revision, "manual")
        digest = hashlib.sha256(note.blocks[1].image).hexdigest()
        with connect(repository.path) as db:
            snapshot = json.loads(db.execute(
                "SELECT snapshot_json FROM revisions WHERE id = ?", (str(first.id),),
            ).fetchone()[0])
            assert snapshot["auto_reference_width"] == 680
            assert {p["mode"] for p in snapshot["placements"]} == {"free", "auto"}
            assert db.execute("SELECT asset_hash FROM revision_assets").fetchone()[0] == digest

        updated = replace(note, revision=note.revision + 1, blocks=(note.blocks[0],))
        repository.save_snapshot(updated)
        from datetime import timedelta
        cutoff = datetime.now(UTC) + timedelta(seconds=1)
        assert repository.collect_unreferenced(cutoff) == ()
        for _ in range(30):
            repository.archive_revision(note.id, updated.revision, "interval")
        kept = repository.list_revisions(note.id)
        assert len(kept) == 30 and all(entry.id != first.id for entry in kept)
        assert repository.collect_unreferenced(cutoff) == (digest,)


def test_manual_history_deduplicates_and_restore_is_atomic(tmp_path, monkeypatch):
    note = example_note()
    with NoteRepository(tmp_path) as repository:
        repository.save_snapshot(note)
        assert not repository.list_revisions(note.id)
        repository.submit_snapshot(note, "manual").result()
        first, = repository.list_revisions(note.id)
        unchanged = replace(note, revision=note.revision + 1)
        repository.submit_snapshot(unchanged, "manual").result()
        assert repository.list_revisions(note.id) == (first,)

        current = replace(unchanged, revision=unchanged.revision + 1, layout_mode="auto", blocks=note.blocks[:1])
        repository.submit_snapshot(current, "manual").result()
        assert len(repository.list_revisions(note.id)) == 2

        def fail(*_args):
            raise sqlite3.OperationalError("simulated restore failure")

        with monkeypatch.context() as patch:
            patch.setattr(repository, "_write_block", fail)
            with pytest.raises(DnotesError):
                repository.restore_revision(note.id, first.id, current.revision)
            assert repository.load_note(note.id) == current
            assert len(repository.list_revisions(note.id)) == 2
        restored = repository.restore_revision(note.id, first.id, current.revision)
        assert restored == replace(note, revision=current.revision + 1)
        assert repository.load_note(note.id) == restored
        assert repository.list_revisions(note.id)[0].reason == "before_restore"
