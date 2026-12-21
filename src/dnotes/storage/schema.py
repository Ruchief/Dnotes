"""Numbered SQLite migrations. Earlier migration definitions are immutable."""

MIGRATIONS = (
    (
        """CREATE TABLE folders (
            id TEXT PRIMARY KEY NOT NULL, parent_id TEXT REFERENCES folders(id),
            name TEXT NOT NULL, sort_order INTEGER NOT NULL, deleted_at TEXT
        )""",
        """CREATE TABLE notes (
            id TEXT PRIMARY KEY NOT NULL, folder_id TEXT REFERENCES folders(id),
            title TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision >= 0),
            layout_mode TEXT NOT NULL CHECK(layout_mode IN ('free', 'grid', 'auto')),
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, deleted_at TEXT
        )""",
        """CREATE TABLE assets (
            hash TEXT PRIMARY KEY NOT NULL, relative_path TEXT NOT NULL UNIQUE,
            mime TEXT NOT NULL, bytes INTEGER NOT NULL CHECK(bytes > 0),
            pixel_w INTEGER, pixel_h INTEGER
        )""",
        """CREATE TABLE blocks (
            id TEXT PRIMARY KEY NOT NULL, note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            type TEXT NOT NULL, payload_json TEXT NOT NULL,
            asset_hash TEXT REFERENCES assets(hash), z_index INTEGER NOT NULL, updated_at TEXT NOT NULL
        )""",
        """CREATE TABLE placements (
            block_id TEXT NOT NULL REFERENCES blocks(id) ON DELETE CASCADE,
            mode TEXT NOT NULL CHECK(mode IN ('free', 'auto')),
            x REAL NOT NULL, y REAL NOT NULL, width REAL NOT NULL CHECK(width > 0),
            height REAL NOT NULL CHECK(height > 0), order_index INTEGER NOT NULL,
            PRIMARY KEY(block_id, mode)
        )""",
        """CREATE TABLE ocr_results (
            asset_hash TEXT NOT NULL REFERENCES assets(hash) ON DELETE CASCADE,
            engine_version TEXT NOT NULL, model_hash TEXT NOT NULL,
            status TEXT NOT NULL, text TEXT, boxes_json TEXT, updated_at TEXT NOT NULL,
            PRIMARY KEY(asset_hash, engine_version, model_hash)
        )""",
        """CREATE TABLE revisions (
            id TEXT PRIMARY KEY NOT NULL, note_id TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
            revision INTEGER NOT NULL, snapshot_json TEXT NOT NULL,
            created_at TEXT NOT NULL, reason TEXT NOT NULL
        )""",
        """CREATE TABLE revision_assets (
            revision_id TEXT NOT NULL REFERENCES revisions(id) ON DELETE CASCADE,
            asset_hash TEXT NOT NULL REFERENCES assets(hash),
            PRIMARY KEY(revision_id, asset_hash)
        )""",
        """CREATE TABLE settings (key TEXT PRIMARY KEY NOT NULL, value_json TEXT NOT NULL)""",
        """CREATE TABLE search_text (
            block_id TEXT PRIMARY KEY NOT NULL REFERENCES blocks(id) ON DELETE CASCADE,
            text TEXT NOT NULL
        )""",
        "CREATE INDEX folders_parent ON folders(parent_id)",
        "CREATE INDEX notes_folder ON notes(folder_id, deleted_at)",
        "CREATE INDEX blocks_note ON blocks(note_id)",
        "CREATE INDEX blocks_asset ON blocks(asset_hash)",
        "CREATE INDEX revisions_note ON revisions(note_id, created_at)",
        "CREATE INDEX revision_assets_asset ON revision_assets(asset_hash)",
        "CREATE INDEX placements_mode ON placements(mode, block_id)",
    ),
)
