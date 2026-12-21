"""SQLite setup, migration, and database-and-asset backups."""

import hashlib
import json
import sqlite3
import tempfile
from time import sleep
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from dnotes.domain.errors import DnotesError
from dnotes.storage import schema
from dnotes.storage.assets import AssetStore

REFERENCED_ASSETS = """
    SELECT asset_hash AS hash FROM blocks WHERE asset_hash IS NOT NULL
    UNION SELECT asset_hash AS hash FROM revision_assets
"""


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(path, timeout=5, isolation_level=None)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA synchronous = FULL")
        yield connection


@contextmanager
def transaction(connection: sqlite3.Connection) -> Iterator[None]:
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def _publish_backup(package: Path, destination: Path) -> None:
    # On Windows, a newly written directory can briefly be locked even after
    # SQLite closes. Retry only the final rename, never replace a prior backup.
    delays = iter((0.025, 0.05, 0.1, 0.2))
    while True:
        try:
            package.rename(destination)
            return
        except OSError as error:
            if destination.exists():
                raise DnotesError("backup_exists", "备份目标已存在。", True) from error
            delay = next(delays, None)
            if delay is None or getattr(error, "winerror", None) not in (5, 32):
                raise
            sleep(delay)


def backup(connection: sqlite3.Connection, assets: AssetStore, destination: Path) -> Path:
    if destination.exists():
        raise DnotesError("backup_exists", "备份目标已存在。", True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".backup-") as staging:
        package = Path(staging) / "package"
        package.mkdir()
        with connect(package / "notes.db") as copy:
            connection.backup(copy)
            version = copy.execute("PRAGMA user_version").fetchone()[0]
            digests = [row["hash"] for row in copy.execute(REFERENCED_ASSETS + " ORDER BY hash")]
        backup_assets = AssetStore(package / "assets")
        for digest in digests:
            backup_assets.put(assets.read(digest))
        with (package / "notes.db").open("rb") as file:
            database_hash = hashlib.file_digest(file, "sha256").hexdigest()
        manifest = {"schema_version": version, "database_sha256": database_hash, "assets": digests}
        (package / "manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8",
        )
        _publish_backup(package, destination)
    return destination


def initialize(connection: sqlite3.Connection, root: Path, assets: AssetStore) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if not 0 <= version <= len(schema.MIGRATIONS):
        raise DnotesError("schema_version", "此数据目录需要兼容的 Dnotes 版本。", False)
    if version == 0 and connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' LIMIT 1"
    ).fetchone():
        raise DnotesError("schema_unknown", "无法识别此数据库，请保留文件以便恢复。", False)
    if connection.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
        raise DnotesError("wal_unavailable", "此数据目录无法启用 SQLite WAL。", True)
    if version == len(schema.MIGRATIONS):
        return
    if version:
        backup(connection, assets, root / "backups" / f"schema-{version}-{uuid4().hex}")
    try:
        with transaction(connection):
            for target in range(version + 1, len(schema.MIGRATIONS) + 1):
                for statement in schema.MIGRATIONS[target - 1]:
                    connection.execute(statement)
                connection.execute(f"PRAGMA user_version = {target}")
    except sqlite3.Error as error:
        raise DnotesError("migration_failed", "数据库升级失败，已回滚，请保留升级前备份。", False) from error
