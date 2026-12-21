"""Store immutable revisions and keep their image references reachable."""

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from dnotes.domain.errors import DnotesError
from dnotes.domain.layout import AUTO_WIDTH
from dnotes.storage.database import transaction

HISTORY_LIMIT = 30


@dataclass(frozen=True)
class RevisionEntry:
    id: UUID
    revision: int
    created_at: str
    reason: str


def archive(
    connection: sqlite3.Connection, note_id: UUID, expected_revision: int, reason: str,
) -> RevisionEntry:
    with transaction(connection):
        return archive_in_transaction(connection, note_id, expected_revision, reason)


def _content(snapshot: dict) -> tuple:
    blocks = [
        (block["id"], block["type"], json.loads(block["payload_json"]), block["asset_hash"], block["z_index"])
        for block in snapshot["blocks"]
    ]
    return (
        snapshot["note"]["layout_mode"], snapshot["auto_reference_width"] or AUTO_WIDTH,
        blocks, snapshot["placements"],
    )


def archive_in_transaction(
    connection: sqlite3.Connection, note_id: UUID, expected_revision: int, reason: str, *,
    only_changed: bool = False,
) -> RevisionEntry | None:
    if reason not in ("manual", "interval", "before_restore"):
        raise ValueError("Unknown history snapshot reason")
    key = str(note_id)
    note = connection.execute("SELECT * FROM notes WHERE id = ? AND deleted_at IS NULL", (key,)).fetchone()
    if note is None or note["revision"] != expected_revision:
        raise DnotesError("history_revision_changed", "笔记修订已变化，请在保存完成后重试。", True)
    blocks = [dict(row) for row in connection.execute(
        "SELECT * FROM blocks WHERE note_id = ? ORDER BY z_index, id", (key,),
    )]
    placements = [dict(row) for row in connection.execute(
        """SELECT p.* FROM placements p JOIN blocks b ON b.id = p.block_id
           WHERE b.note_id = ? ORDER BY p.mode, p.order_index, p.block_id""",
        (key,),
    )]
    setting = connection.execute(
        "SELECT value_json FROM settings WHERE key = ?", (f"note/{note_id}/auto_reference_width",),
    ).fetchone()
    snapshot = {
        "schema_version": 1, "note": dict(note), "blocks": blocks, "placements": placements,
        "auto_reference_width": json.loads(setting[0]) if setting else AUTO_WIDTH,
    }
    if only_changed:
        previous = connection.execute(
            "SELECT snapshot_json FROM revisions WHERE note_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (key,),
        ).fetchone()
        empty = ("free", AUTO_WIDTH, [], [])
        if _content(snapshot) == (_content(json.loads(previous[0])) if previous else empty):
            return None
    result = RevisionEntry(uuid4(), expected_revision, datetime.now(UTC).isoformat(), reason)
    connection.execute(
        "INSERT INTO revisions(id, note_id, revision, snapshot_json, created_at, reason) VALUES (?, ?, ?, ?, ?, ?)",
        (str(result.id), key, result.revision, json.dumps(snapshot, ensure_ascii=False), result.created_at, reason),
    )
    digests = sorted({block["asset_hash"] for block in blocks if block["asset_hash"] is not None})
    connection.executemany(
        "INSERT INTO revision_assets(revision_id, asset_hash) VALUES (?, ?)",
        ((str(result.id), digest) for digest in digests),
    )
    connection.execute(
        """DELETE FROM revisions WHERE id IN (
               SELECT id FROM revisions WHERE note_id = ?
               ORDER BY created_at DESC, rowid DESC LIMIT -1 OFFSET ?
           )""",
        (key, HISTORY_LIMIT),
    )
    return result


def revision_data(connection: sqlite3.Connection, note_id: UUID, revision_id: UUID) -> dict:
    record = connection.execute(
        "SELECT snapshot_json FROM revisions WHERE note_id = ? AND id = ?", (str(note_id), str(revision_id)),
    ).fetchone()
    if record is None:
        raise DnotesError("history_missing", "找不到所选历史版本。", True)
    try:
        snapshot = json.loads(record[0])
        if snapshot.get("schema_version") != 1 or snapshot["note"]["id"] != str(note_id):
            raise ValueError("Invalid history note")
        return snapshot
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise DnotesError("history_corrupt", "历史版本数据无效。", False) from error


def revisions(connection: sqlite3.Connection, note_id: UUID) -> tuple[RevisionEntry, ...]:
    return tuple(
        RevisionEntry(UUID(row["id"]), row["revision"], row["created_at"], row["reason"])
        for row in connection.execute(
            "SELECT * FROM revisions WHERE note_id = ? ORDER BY created_at DESC, rowid DESC",
            (str(note_id),),
        )
    )
