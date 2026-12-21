"""Single-writer note persistence with revision and resource integrity checks."""

import html
import json
import math
import msvcrt
import re
import sqlite3
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Callable
from uuid import UUID, uuid4

from dnotes.domain.document import CODE_LANGUAGES, Block, NoteSnapshot, Placement, parse_code_size
from dnotes.domain.errors import DnotesError
from dnotes.domain.layout import AUTO_WIDTH
from dnotes.domain.ocr import OcrRecord
from dnotes.domain.rich_text import sanitize_html
from dnotes.domain.table import MIN_COLUMN_WIDTH, parse_cell_styles, parse_row_heights, rectangular_rows, to_tsv
from dnotes.storage import database, history
from dnotes.storage.assets import AssetStore


@dataclass(frozen=True)
class FolderEntry:
    id: UUID
    name: str
    parent_id: UUID | None


@dataclass(frozen=True)
class NoteEntry:
    id: UUID
    title: str
    folder_id: UUID | None


@dataclass(frozen=True)
class SearchHit:
    note_id: UUID
    block_id: UUID | None
    title: str
    kind: str
    snippet: str


SUBTREE = """WITH RECURSIVE subtree(id) AS (
    SELECT id FROM folders WHERE id = ? AND deleted_at IS NULL
    UNION SELECT f.id FROM folders f JOIN subtree s ON f.parent_id = s.id
    WHERE f.deleted_at IS NULL
)"""


def _geometry(values: tuple[float, float, float, float]) -> None:
    if not all(math.isfinite(value) and abs(value) <= 10_000_000 for value in values):
        raise DnotesError("geometry", "内容块坐标或尺寸无效。", True)
    if values[2] <= 0 or values[3] <= 0:
        raise DnotesError("geometry", "内容块宽度和高度必须为正。", True)


def _image_mime(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"BM"):
        return "image/bmp"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


def _table_payload(rows, widths) -> tuple[tuple[tuple[str, ...], ...], tuple[float, ...]]:
    try:
        if not isinstance(rows, (list, tuple)) or any(not isinstance(row, (list, tuple)) for row in rows):
            raise ValueError("Invalid table rows")
        rows = rectangular_rows(rows)
        widths = tuple(widths)
        if len(widths) != len(rows[0]) or any(
            type(width) not in (int, float) or not math.isfinite(width) or width < MIN_COLUMN_WIDTH
            for width in widths
        ):
            raise ValueError("Invalid column widths")
        return rows, widths
    except (TypeError, ValueError) as error:
        raise DnotesError("table_data", "表格内容或列宽无效。", False) from error


class NoteRepository:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.path = self.root / "notes.db"
        self.assets = AssetStore(self.root / "assets")
        self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dnotes-storage")
        self._lock_file = None
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            self._lock_file = (self.root / ".writer.lock").open("a+b")
            self._lock_file.seek(0)
            try:
                msvcrt.locking(self._lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise DnotesError("data_in_use", "此数据目录已被另一个写入实例使用。", True) from error
            self._submit(database.initialize, self.root, self.assets).result()
        except BaseException as error:
            self.close()
            if isinstance(error, OSError):
                raise DnotesError("data_directory", "无法打开笔记数据目录。", True) from error
            raise

    def __enter__(self) -> "NoteRepository":
        return self

    def __exit__(self, *_args) -> None:
        self.close()

    def close(self) -> None:
        self._writer.shutdown(wait=True)
        if self._lock_file is not None:
            self._lock_file.close()
            self._lock_file = None

    def _run(self, operation: Callable, *args):
        try:
            with database.connect(self.path) as connection:
                return operation(connection, *args)
        except (OSError, sqlite3.Error) as error:
            raise DnotesError("storage_io", "笔记数据操作失败，请检查数据目录和可用空间。", True) from error

    def _submit(self, operation: Callable, *args) -> Future:
        return self._writer.submit(self._run, operation, *args)

    def submit_snapshot(self, snapshot: NoteSnapshot, history_reason: str | None = None) -> Future[bool]:
        return self._submit(self._save_snapshot, snapshot, history_reason)

    def save_snapshot(self, snapshot: NoteSnapshot) -> bool:
        """Return False when an equal or newer revision is already stored."""
        return self.submit_snapshot(snapshot).result()

    def import_note(self, snapshot: NoteSnapshot, ocr: tuple[OcrRecord, ...], *, index=None) -> None:
        self._submit(self._import_note, snapshot, ocr, index).result()

    def _import_note(self, connection, snapshot: NoteSnapshot, ocr: tuple[OcrRecord, ...], index) -> None:
        if connection.execute("SELECT 1 FROM notes WHERE id = ?", (str(snapshot.id),)).fetchone():
            raise DnotesError("import_id", "导入笔记标识重复。", False)
        self._save_snapshot(connection, snapshot, imported_ocr=ocr, import_index=index)

    def _save_snapshot(
        self, connection: sqlite3.Connection, snapshot: NoteSnapshot, history_reason: str | None = None,
        *, before_restore: int | None = None, imported_ocr: tuple[OcrRecord, ...] = (), import_index=None,
    ) -> bool:
        note_id = str(snapshot.id)
        current = connection.execute(
            "SELECT revision, deleted_at FROM notes WHERE id = ?", (note_id,),
        ).fetchone()
        if current is not None and (current["deleted_at"] or current["revision"] >= snapshot.revision):
            if history_reason and not current["deleted_at"] and current["revision"] == snapshot.revision:
                with database.transaction(connection):
                    history.archive_in_transaction(
                        connection, snapshot.id, snapshot.revision, history_reason, only_changed=True,
                    )
            return False
        if type(snapshot.auto_reference_width) is not int or not 0 < snapshot.auto_reference_width <= 10_000_000:
            raise DnotesError("auto_width", "自动排版参考宽度无效。", True)

        block_ids = {block.id for block in snapshot.blocks}
        if len(block_ids) != len(snapshot.blocks):
            raise DnotesError("duplicate_block", "笔记包含重复的内容块标识。", True)
        auto_ids = {placement.block_id for placement in snapshot.auto_placements}
        if not auto_ids <= block_ids or len(auto_ids) != len(snapshot.auto_placements):
            raise DnotesError("auto_placement", "自动排版位置引用无效。", True)
        asset_hashes = {}
        for block in snapshot.blocks:
            _geometry((block.x, block.y, block.width, block.height))
            if block.image is not None:
                asset_hashes[block.id] = self.assets.put(block.image)
        now = datetime.now(UTC).isoformat()
        with database.transaction(connection):
            if before_restore is not None:
                history.archive_in_transaction(connection, snapshot.id, before_restore, "before_restore")
            folder = str(snapshot.folder_id) if snapshot.folder_id else None
            self._check_folder(connection, folder)
            connection.execute(
                """INSERT INTO notes(id, folder_id, title, revision, layout_mode, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET folder_id=excluded.folder_id, title=excluded.title,
                       revision=excluded.revision, layout_mode=excluded.layout_mode,
                       updated_at=excluded.updated_at""",
                (note_id, folder, snapshot.title,
                 snapshot.revision, snapshot.layout_mode, now, now),
            )
            connection.execute("DELETE FROM blocks WHERE note_id = ?", (note_id,))
            for order, block in enumerate(snapshot.blocks):
                self._write_block(connection, note_id, block, asset_hashes.get(block.id), order, now)
            for placement in snapshot.auto_placements:
                self._write_placement(connection, placement, "auto")
            if not {record.asset_hash for record in imported_ocr} <= set(asset_hashes.values()):
                raise DnotesError("import_ocr", "OCR 结果引用了笔记未包含的图片。", False)
            for record in imported_ocr:
                self._write_ocr(connection, record, now, replace_existing=False)
            if import_index is not None:
                self._place_entry(connection, "note", snapshot.id, snapshot.folder_id, import_index)
            connection.execute(
                """INSERT INTO settings(key, value_json) VALUES (?, ?)
                   ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json""",
                (f"note/{note_id}/auto_reference_width", json.dumps(snapshot.auto_reference_width)),
            )
            if history_reason:
                history.archive_in_transaction(
                    connection, snapshot.id, snapshot.revision, history_reason, only_changed=True,
                )
        return True

    @staticmethod
    def _write_placement(connection: sqlite3.Connection, placement: Placement, mode: str) -> None:
        geometry = placement.x, placement.y, placement.width, placement.height
        _geometry(geometry)
        connection.execute(
            """INSERT INTO placements(block_id, mode, x, y, width, height, order_index)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (str(placement.block_id), mode, *geometry, placement.order_index),
        )

    def _write_block(
        self, connection: sqlite3.Connection, note_id: str, block: Block,
        digest: str | None, order: int, now: str,
    ) -> None:
        payload = {"schema_version": 1, **block.sizing_options()}
        kind = block.kind
        searchable = block.text
        if kind == "text":
            markup = sanitize_html(block.rich_html) if block.rich_html else html.escape(block.text).replace("\n", "<br>")
            payload.update(html=markup, plain_text=block.text)
            if block.adaptive_width:
                payload["adaptive_width"] = True
        elif kind == "code":
            if block.code_language not in CODE_LANGUAGES:
                raise DnotesError("code_language", "代码块高亮语言无效。", True)
            payload.update(language=block.code_language, text=block.text)
        elif kind == "table":
            rows, widths = _table_payload(block.table_rows, block.column_widths)
            payload.update(rows=rows, column_widths=widths)
            if block.cell_styles:
                payload["cell_styles"] = [asdict(style) for style in block.cell_styles]
            searchable = to_tsv(rows)
        elif kind == "image":
            payload.update(alt=block.text, display_mode="fit")
            width, height = block.image_size or (None, None)
            if block.image_size is not None and (width <= 0 or height <= 0):
                raise DnotesError("asset_dimensions", "图片资源像素尺寸无效。", True)
            connection.execute(
                """INSERT INTO assets(hash, relative_path, mime, bytes, pixel_w, pixel_h)
                   VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(hash) DO UPDATE SET
                     pixel_w = coalesce(assets.pixel_w, excluded.pixel_w),
                     pixel_h = coalesce(assets.pixel_h, excluded.pixel_h)""",
                (digest, f"assets/{digest}", _image_mime(block.image), len(block.image), width, height),
            )
        connection.execute(
            """INSERT INTO blocks(id, note_id, type, payload_json, asset_hash, z_index, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (str(block.id), note_id, kind, json.dumps(payload, ensure_ascii=False), digest, order, now),
        )
        self._write_placement(
            connection, Placement(block.id, block.x, block.y, block.width, block.height, order), "free",
        )
        connection.execute(
            "INSERT INTO search_text(block_id, text) VALUES (?, ?)",
            (str(block.id), self._with_ocr_text(connection, digest, searchable)),
        )

    @staticmethod
    def _with_ocr_text(connection: sqlite3.Connection, digest: str | None, base: str) -> str:
        if not digest:
            return base
        texts = [row["text"] for row in connection.execute(
            """SELECT DISTINCT text FROM ocr_results WHERE asset_hash = ?
               AND status = 'success' AND text <> '' ORDER BY text""", (digest,),
        )]
        return "\n".join(text for text in [base, *texts] if text)

    def _write_ocr(
        self, connection: sqlite3.Connection, record: OcrRecord, now: str, *, replace_existing: bool,
    ) -> None:
        conflict = (
            "DO UPDATE SET status=excluded.status, text=excluded.text, boxes_json=excluded.boxes_json, updated_at=excluded.updated_at"
            if replace_existing else "DO NOTHING"
        )
        connection.execute(
            """INSERT INTO ocr_results(asset_hash, engine_version, model_hash, status, text, boxes_json, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(asset_hash, engine_version, model_hash) """ + conflict,
            (record.asset_hash, record.engine_version, record.model_hash, record.status,
             record.text, record.boxes_json, now),
        )
        for block in connection.execute("SELECT id, payload_json FROM blocks WHERE asset_hash = ?", (record.asset_hash,)):
            base = json.loads(block["payload_json"]).get("alt", "")
            connection.execute("UPDATE search_text SET text = ? WHERE block_id = ?",
                               (self._with_ocr_text(connection, record.asset_hash, base), block["id"]))

    def note_ocr(self, note_id: UUID) -> tuple[OcrRecord, ...]:
        return self._submit(self._note_ocr, note_id).result()

    @staticmethod
    def _note_ocr(connection: sqlite3.Connection, note_id: UUID) -> tuple[OcrRecord, ...]:
        return tuple(
            OcrRecord(row["asset_hash"], row["engine_version"], row["model_hash"], row["status"],
                      row["text"] or "", row["boxes_json"] or "[]")
            for row in connection.execute(
                """SELECT o.* FROM ocr_results o WHERE o.asset_hash IN
                   (SELECT asset_hash FROM blocks WHERE note_id = ?) ORDER BY asset_hash, engine_version, model_hash""",
                (str(note_id),),
            )
        )

    def asset_ocr(self, digest: str) -> tuple[OcrRecord, ...]:
        return self._submit(self._asset_ocr, digest).result()

    @staticmethod
    def _asset_ocr(connection: sqlite3.Connection, digest: str) -> tuple[OcrRecord, ...]:
        return tuple(
            OcrRecord(row["asset_hash"], row["engine_version"], row["model_hash"], row["status"],
                      row["text"] or "", row["boxes_json"] or "[]")
            for row in connection.execute(
                "SELECT * FROM ocr_results WHERE asset_hash = ? ORDER BY updated_at DESC, engine_version, model_hash",
                (digest,),
            )
        )

    def submit_ocr(self, note_id: UUID, block_id: UUID, record: OcrRecord) -> Future[bool]:
        return self._submit(self._store_ocr, note_id, block_id, record)

    def _store_ocr(
        self, connection: sqlite3.Connection, note_id: UUID, block_id: UUID, record: OcrRecord,
    ) -> bool:
        with database.transaction(connection):
            live = connection.execute(
                """SELECT 1 FROM blocks b JOIN notes n ON n.id = b.note_id
                   WHERE b.id = ? AND b.note_id = ? AND b.type = 'image'
                   AND b.asset_hash = ? AND n.deleted_at IS NULL""",
                (str(block_id), str(note_id), record.asset_hash),
            ).fetchone()
            if not live:
                return False
            self._write_ocr(connection, record, datetime.now(UTC).isoformat(), replace_existing=True)
        return True

    def submit_search(self, text: str, offset: int = 0, limit: int = 50) -> Future[tuple[SearchHit, ...]]:
        return self._submit(self._search, text.strip(), max(0, offset), max(1, min(100, limit)))

    @staticmethod
    def _search(connection: sqlite3.Connection, text: str, offset: int, limit: int) -> tuple[SearchHit, ...]:
        if not text:
            return ()
        return tuple(
            SearchHit(UUID(row["note_id"]), UUID(row["block_id"]) if row["block_id"] else None,
                      row["title"], row["kind"], row["snippet"])
            for row in connection.execute(
                """WITH hits AS (
                     SELECT n.id AS note_id, NULL AS block_id, n.title, 'note' AS kind, n.title AS body,
                            n.updated_at, -1 AS order_index FROM notes n
                     WHERE n.deleted_at IS NULL AND instr(lower(n.title), lower(?)) > 0
                     UNION ALL
                     SELECT n.id, b.id, n.title, b.type, s.text, n.updated_at, b.z_index
                     FROM search_text s JOIN blocks b ON s.block_id = b.id JOIN notes n ON n.id = b.note_id
                     WHERE n.deleted_at IS NULL AND instr(lower(s.text), lower(?)) > 0
                   )
                   SELECT *, substr(body, max(1, instr(lower(body), lower(?)) - 25), 100) AS snippet
                   FROM hits ORDER BY updated_at DESC, note_id, order_index, block_id LIMIT ? OFFSET ?""",
                (text, text, text, limit, offset),
            )
        )

    def load_note(self, note_id: UUID) -> NoteSnapshot | None:
        return self._submit(self._load_note, note_id).result()

    def _load_note(self, connection: sqlite3.Connection, note_id: UUID) -> NoteSnapshot | None:
        row = connection.execute(
            "SELECT * FROM notes WHERE id = ? AND deleted_at IS NULL", (str(note_id),),
        ).fetchone()
        if row is None:
            return None
        rows = connection.execute(
            """SELECT b.*, p.x, p.y, p.width, p.height, a.pixel_w, a.pixel_h FROM blocks b
               LEFT JOIN placements p ON p.block_id = b.id AND p.mode = 'free'
               LEFT JOIN assets a ON a.hash = b.asset_hash
               WHERE b.note_id = ? ORDER BY b.z_index""",
            (str(note_id),),
        )
        blocks = tuple(self._read_block(item) for item in rows)
        auto = tuple(
            Placement(UUID(p["block_id"]), p["x"], p["y"], p["width"], p["height"], p["order_index"])
            for p in connection.execute(
                """SELECT p.* FROM placements p JOIN blocks b ON b.id = p.block_id
                   WHERE b.note_id = ? AND p.mode = 'auto' ORDER BY p.order_index, p.block_id""",
                (str(note_id),),
            )
        )
        folder = UUID(row["folder_id"]) if row["folder_id"] else None
        setting = connection.execute(
            "SELECT value_json FROM settings WHERE key = ?", (f"note/{note_id}/auto_reference_width",),
        ).fetchone()
        try:
            width = json.loads(setting["value_json"]) if setting else AUTO_WIDTH
        except json.JSONDecodeError as error:
            raise DnotesError("auto_width", "自动排版参考宽度无效。", False) from error
        if type(width) is not int or not 0 < width <= 10_000_000:
            raise DnotesError("auto_width", "自动排版参考宽度无效。", False)
        return NoteSnapshot(
            note_id, row["title"], row["revision"], blocks, folder, row["layout_mode"], auto, width,
        )

    def _read_block(self, item) -> Block:
        geometry = item["x"], item["y"], item["width"], item["height"]
        if None in geometry:
            raise DnotesError("missing_placement", "内容块缺少自由布局位置。", False)
        _geometry(geometry)
        try:
            payload = json.loads(item["payload_json"])
        except json.JSONDecodeError as error:
            raise DnotesError("block_data", "内容块数据已损坏。", False) from error
        kind = item["type"]
        if not isinstance(payload, dict) or payload.get("schema_version") != 1:
            raise DnotesError("block_version", "此内容块需要兼容的 Dnotes 版本。", False)
        block_id = UUID(item["id"])
        if kind == "table":
            values, widths = _table_payload(payload.get("rows"), payload.get("column_widths"))
            try:
                styles = parse_cell_styles(payload.get("cell_styles", []), values)
                minima = parse_row_heights(payload, len(values), geometry[3])
            except ValueError as error:
                raise DnotesError("table_data", str(error), False) from error
            return Block(block_id, *geometry, table_rows=values, column_widths=widths, cell_styles=styles,
                         row_min_heights=minima)
        if kind not in ("image", "text", "code"):
            raise DnotesError("block_version", "此内容块需要兼容的 Dnotes 版本。", False)
        text = payload.get({"image": "alt", "text": "plain_text", "code": "text"}[kind])
        if not isinstance(text, str):
            raise DnotesError("block_data", "内容块数据已损坏。", False)
        if kind == "image":
            digest = item["asset_hash"]
            if not digest:
                raise DnotesError("asset_missing", "图片块缺少资源引用。", False)
            size = item["pixel_w"], item["pixel_h"]
            return Block(block_id, *geometry, text, self.assets.read(digest), None if None in size else size)
        if kind == "code":
            language = payload.get("language")
            if language not in CODE_LANGUAGES:
                raise DnotesError("code_language", "代码块高亮语言无效。", False)
            try:
                size = parse_code_size(payload, geometry[3])
            except ValueError as error:
                raise DnotesError("code_size", str(error), False) from error
            return Block(block_id, *geometry, text, code_language=language, **size)
        markup = payload.get("html")
        if not isinstance(markup, str) or markup == html.escape(text).replace("\n", "<br>"):
            markup = None
        return Block(block_id, *geometry, text, rich_html=sanitize_html(markup) if markup else None,
                     adaptive_width=payload.get("adaptive_width") is True)

    def list_notes(self) -> tuple[tuple[UUID, str], ...]:
        return self._submit(self._list_notes).result()

    @staticmethod
    def _list_notes(connection: sqlite3.Connection) -> tuple[tuple[UUID, str], ...]:
        return tuple(
            (UUID(row["id"]), row["title"])
            for row in connection.execute(
                "SELECT id, title FROM notes WHERE deleted_at IS NULL ORDER BY updated_at DESC, id",
            )
        )

    def catalog(self) -> tuple[tuple[FolderEntry, ...], tuple[NoteEntry, ...]]:
        return self._submit(self._catalog).result()

    @staticmethod
    def _catalog(connection: sqlite3.Connection) -> tuple[tuple[FolderEntry, ...], tuple[NoteEntry, ...]]:
        folders = tuple(
            FolderEntry(UUID(row["id"]), row["name"], UUID(row["parent_id"]) if row["parent_id"] else None)
            for row in connection.execute(
                """SELECT id, name, parent_id FROM folders WHERE deleted_at IS NULL
                   ORDER BY sort_order, name COLLATE NOCASE, id""",
            )
        )
        notes = tuple(
            NoteEntry(UUID(row["id"]), row["title"], UUID(row["folder_id"]) if row["folder_id"] else None)
            for row in connection.execute(
                """SELECT id, title, folder_id FROM notes WHERE deleted_at IS NULL
                   ORDER BY title COLLATE NOCASE, id""",
            )
        )
        return folders, notes

    def library_items(self) -> list[FolderEntry | NoteEntry]:
        return self._submit(self._library_items).result()

    @staticmethod
    def _entry_key(entry):
        return ("folder/" if isinstance(entry, FolderEntry) else "note/") + str(entry.id)

    @classmethod
    def _library_items(cls, connection):
        folders, notes = cls._catalog(connection)
        order = cls._read_setting(connection, "library/order")
        if not isinstance(order, dict):
            order = {}

        def position(entry):
            rank = order.get(cls._entry_key(entry))
            return rank if type(rank) is int and rank >= 0 else float("inf")

        # Stable sorting keeps the original folder/name order for untouched siblings.
        return sorted((*folders, *notes), key=position)

    @classmethod
    def _place_entry(cls, connection, kind, item_id, parent_id, index):
        """Persist sibling positions inside the same transaction as the move/import."""
        entries = cls._library_items(connection)
        key = f"{kind}/{item_id}"
        order = cls._read_setting(connection, "library/order")
        if not isinstance(order, dict):
            order = {}
        live = {cls._entry_key(entry) for entry in entries}
        if key not in live:
            raise DnotesError("item_missing", "拖动的项目已不存在。", True)
        order = {k: v for k, v in order.items() if k in live and k != key}
        if index is not None:
            siblings = [
                cls._entry_key(entry) for entry in entries
                if (entry.parent_id if isinstance(entry, FolderEntry) else entry.folder_id) == parent_id
                and cls._entry_key(entry) != key
            ]
            if not 0 <= index <= len(siblings):
                raise DnotesError("item_position", "目标位置已变化，请重新拖动。", True)
            siblings.insert(index, key)
            order.update({identity: i for i, identity in enumerate(siblings)})
        connection.execute(
            """INSERT INTO settings(key, value_json) VALUES ('library/order', ?)
               ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json""",
            (json.dumps(order),),
        )

    @staticmethod
    def _name(name: str) -> str:
        name = name.strip()
        if not name:
            raise DnotesError("empty_name", "名称不能为空。", True)
        return name

    @staticmethod
    def _check_folder(connection: sqlite3.Connection, folder: str | None) -> None:
        if folder is not None and not connection.execute(
            "SELECT 1 FROM folders WHERE id = ? AND deleted_at IS NULL", (folder,),
        ).fetchone():
            raise DnotesError("folder_missing", "目标文件夹不存在。", True)

    def create_folder(self, name: str, parent_id: UUID | None = None) -> UUID:
        return self._submit(self._create_folder, self._name(name), parent_id).result()

    @classmethod
    def _create_folder(cls, connection: sqlite3.Connection, name: str, parent_id: UUID | None) -> UUID:
        folder = uuid4()
        parent = str(parent_id) if parent_id else None
        with database.transaction(connection):
            cls._check_folder(connection, parent)
            connection.execute(
                "INSERT INTO folders(id, parent_id, name, sort_order) VALUES (?, ?, ?, 0)",
                (str(folder), parent, name),
            )
        return folder

    def rename_folder(self, folder_id: UUID, name: str) -> None:
        self._submit(self._rename_folder, folder_id, self._name(name)).result()

    @classmethod
    def _rename_folder(cls, connection: sqlite3.Connection, folder_id: UUID, name: str) -> None:
        with database.transaction(connection):
            cls._check_folder(connection, str(folder_id))
            connection.execute("UPDATE folders SET name = ? WHERE id = ?", (name, str(folder_id)))

    def move_folder(self, folder_id: UUID, parent_id: UUID | None, *, index=None) -> None:
        self._submit(self._move_folder, folder_id, parent_id, index).result()

    @classmethod
    def _move_folder(cls, connection, folder_id: UUID, parent_id: UUID | None, index) -> None:
        parent = str(parent_id) if parent_id else None
        with database.transaction(connection):
            cls._check_folder(connection, str(folder_id))
            cls._check_folder(connection, parent)
            if parent and connection.execute(
                SUBTREE + " SELECT 1 FROM subtree WHERE id = ?", (str(folder_id), parent),
            ).fetchone():
                raise DnotesError("folder_cycle", "不能将文件夹移到自身或其子文件夹。", True)
            changed = connection.execute(
                "UPDATE folders SET parent_id = ? WHERE id = ? AND parent_id IS NOT ?",
                (parent, str(folder_id), parent),
            ).rowcount
            if changed or index is not None:
                cls._place_entry(connection, "folder", folder_id, parent_id, index)

    def folder_contents(self, folder_id: UUID) -> tuple[int, tuple[UUID, ...]]:
        return self._submit(self._folder_contents, folder_id).result()

    @staticmethod
    def _folder_contents(connection: sqlite3.Connection, folder_id: UUID) -> tuple[int, tuple[UUID, ...]]:
        key = str(folder_id)
        folder_count = connection.execute(SUBTREE + " SELECT count(*) FROM subtree", (key,)).fetchone()[0]
        note_ids = tuple(UUID(row["id"]) for row in connection.execute(
            SUBTREE + " SELECT id FROM notes WHERE deleted_at IS NULL AND folder_id IN (SELECT id FROM subtree)",
            (key,),
        ))
        return max(0, folder_count - 1), note_ids

    def delete_folder(self, folder_id: UUID) -> None:
        self._submit(self._delete_folder, folder_id).result()

    @staticmethod
    def _delete_folder(connection: sqlite3.Connection, folder_id: UUID) -> None:
        key = str(folder_id)
        now = datetime.now(UTC).isoformat()
        with database.transaction(connection):
            connection.execute(
                SUBTREE + " UPDATE notes SET deleted_at = ? WHERE deleted_at IS NULL AND folder_id IN (SELECT id FROM subtree)",
                (key, now),
            )
            connection.execute(SUBTREE + " UPDATE folders SET deleted_at = ? WHERE id IN (SELECT id FROM subtree)",
                               (key, now))

    def rename_note(self, note_id: UUID, title: str) -> None:
        self._submit(self._rename_note, note_id, self._name(title)).result()

    @staticmethod
    def _rename_note(connection: sqlite3.Connection, note_id: UUID, title: str) -> None:
        with database.transaction(connection):
            connection.execute(
                """UPDATE notes SET title = ?, revision = revision + 1, updated_at = ?
                   WHERE id = ? AND deleted_at IS NULL AND title <> ?""",
                (title, datetime.now(UTC).isoformat(), str(note_id), title),
            )

    def settings(self, key: str):
        return self._submit(self._read_setting, key).result()

    @staticmethod
    def _read_setting(connection: sqlite3.Connection, key: str):
        row = connection.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
        if row:
            try:
                return json.loads(row["value_json"])
            except json.JSONDecodeError:
                return None
        return None

    def save_settings(self, key: str, value) -> None:
        self._submit(self._write_setting, key, json.dumps(value, ensure_ascii=False)).result()

    @staticmethod
    def _write_setting(connection: sqlite3.Connection, key: str, value: str) -> None:
        with database.transaction(connection):
            connection.execute(
                """INSERT INTO settings(key, value_json) VALUES (?, ?)
                   ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json""",
                (key, value),
            )

    def move_note(self, note_id: UUID, folder_id: UUID | None, *, index=None) -> bool:
        return self._submit(self._move_note, note_id, folder_id, index).result()

    @staticmethod
    def _move_note(connection, note_id: UUID, folder_id: UUID | None, index) -> bool:
        folder = str(folder_id) if folder_id else None
        with database.transaction(connection):
            NoteRepository._check_folder(connection, folder)
            cursor = connection.execute(
                """UPDATE notes SET folder_id = ?, revision = revision + 1, updated_at = ?
                   WHERE id = ? AND deleted_at IS NULL AND folder_id IS NOT ?""",
                (folder, datetime.now(UTC).isoformat(), str(note_id), folder),
            )
            if cursor.rowcount or index is not None:
                NoteRepository._place_entry(connection, "note", note_id, folder_id, index)
                return True
            return False

    def backup(self, destination: Path) -> Path:
        return self._submit(database.backup, self.assets, destination.resolve()).result()

    def archive_revision(self, note_id: UUID, expected_revision: int, reason: str) -> history.RevisionEntry:
        return self._submit(history.archive, note_id, expected_revision, reason).result()

    def list_revisions(self, note_id: UUID) -> tuple[history.RevisionEntry, ...]:
        return self._submit(history.revisions, note_id).result()

    def restore_revision(self, note_id: UUID, revision_id: UUID, expected_revision: int) -> NoteSnapshot:
        return self._submit(self._restore_revision, note_id, revision_id, expected_revision).result()

    def _restore_revision(
        self, connection: sqlite3.Connection, note_id: UUID, revision_id: UUID, expected_revision: int,
    ) -> NoteSnapshot:
        current = connection.execute(
            "SELECT * FROM notes WHERE id = ? AND deleted_at IS NULL", (str(note_id),),
        ).fetchone()
        if not current or current["revision"] != expected_revision:
            raise DnotesError("history_revision_changed", "笔记修订已变化，请在保存完成后重试。", True)
        data = history.revision_data(connection, note_id, revision_id)
        references = {row["asset_hash"] for row in connection.execute(
            "SELECT asset_hash FROM revision_assets WHERE revision_id = ?", (str(revision_id),),
        )}
        try:
            free = {p["block_id"]: p for p in data["placements"] if p["mode"] == "free"}
            auto = tuple(
                Placement(UUID(p["block_id"]), p["x"], p["y"], p["width"], p["height"], p["order_index"])
                for p in data["placements"] if p["mode"] == "auto"
            )
            blocks = []
            for item in data["blocks"]:
                size = {"pixel_w": None, "pixel_h": None}
                digest = item["asset_hash"]
                if digest is not None:
                    if digest not in references:
                        raise ValueError("Missing historical resource reference")
                    row = connection.execute("SELECT pixel_w, pixel_h FROM assets WHERE hash = ?", (digest,)).fetchone()
                    if row is None:
                        raise ValueError("Missing historical resource")
                    size = dict(row)
                blocks.append(self._read_block({**item, **free[item["id"]], **size}))
            width = data["auto_reference_width"] or AUTO_WIDTH
            mode = data["note"]["layout_mode"]
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise DnotesError("history_corrupt", "历史版本数据无效。", False) from error
        folder = UUID(current["folder_id"]) if current["folder_id"] else None
        restored = NoteSnapshot(
            note_id, current["title"], expected_revision + 1, tuple(blocks), folder, mode, auto, width,
        )
        self._save_snapshot(connection, restored, before_restore=expected_revision)
        return restored

    def collect_unreferenced(self, older_than: datetime) -> tuple[str, ...]:
        """Maintenance runs on the writer queue; pending snapshots own their image bytes."""
        if older_than.utcoffset() is None:
            raise ValueError("Asset cleanup cutoff must include a timezone")
        return self._submit(self._collect_unreferenced, older_than.timestamp()).result()

    def _collect_unreferenced(self, connection: sqlite3.Connection, cutoff: float) -> tuple[str, ...]:
        if not self.assets.root.exists():
            return ()
        referenced = {row["hash"] for row in connection.execute(database.REFERENCED_ASSETS)}
        removable = tuple(sorted(
            path.name for path in self.assets.root.iterdir()
            if path.is_file() and re.fullmatch(r"[0-9a-f]{64}", path.name)
            and path.name not in referenced and path.stat().st_mtime < cutoff
        ))
        with database.transaction(connection):
            connection.executemany("DELETE FROM assets WHERE hash = ?", ((digest,) for digest in removable))
        for digest in removable:
            self.assets.path(digest).unlink(missing_ok=True)
        return removable
