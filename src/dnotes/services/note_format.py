"""Versioned .dnotes exchange. Archive members are read without extraction."""

import json
import math
import re
import stat
import zipfile
from dataclasses import asdict
from hashlib import sha256
from importlib.metadata import version
from pathlib import Path
from uuid import UUID, uuid4

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QImageReader

from dnotes.domain.document import CODE_LANGUAGES, Block, NoteSnapshot, Placement, parse_code_size
from dnotes.domain.layout import AUTO_WIDTH
from dnotes.domain.ocr import OcrRecord
from dnotes.domain.rich_text import sanitize_html
from dnotes.domain.table import MIN_COLUMN_WIDTH, parse_cell_styles, parse_row_heights, rectangular_rows
from dnotes.services.export import atomic_destination

FORMAT_VERSION = 1
MAX_MEMBER_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_FILES = 10_000
MAX_COORDINATE = 10_000_000
MAX_BLOCKS = 10_000
_DIGEST = re.compile(r"[0-9a-f]{64}")
_MEMBER = re.compile(r"(?:manifest\.json|note\.json|assets/[0-9a-f]{64})")


def _json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _unique_object(entries):
    result = {}
    for key, value in entries:
        if key in result:
            raise ValueError("文件包含重复的 JSON 字段。")
        result[key] = value
    return result


def _invalid_number(_):
    raise ValueError("文件包含无效数字。")


def _json(data: bytes):
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_number)


def _hash(data: bytes) -> str:
    return sha256(data).hexdigest()


def _validate_limits(entries: list[tuple[str, int]]) -> None:
    if len(entries) > MAX_FILES or sum(size for _, size in entries) > MAX_ARCHIVE_BYTES:
        raise ValueError("Dnotes 文件的文件数量或总数据量超过上限。")
    if any(not 0 <= size <= MAX_MEMBER_BYTES for _, size in entries):
        raise ValueError("Dnotes 文件含有超过大小限制的文件。")


def export_note(
    snapshot: NoteSnapshot, destination: Path, *, ocr: tuple[OcrRecord, ...] = (), overwrite: bool = False,
) -> None:
    assets = {}
    blocks = []
    for block in snapshot.blocks:
        digest = None
        if block.image is not None:
            digest = _hash(block.image)
            assets[digest] = block.image
        blocks.append({
            "id": str(block.id), "kind": block.kind, "text": block.text,
            "x": block.x, "y": block.y, "width": block.width, "height": block.height,
            "image": digest, "image_size": block.image_size, "html": block.rich_html,
            "language": block.code_language, "rows": block.table_rows, "column_widths": block.column_widths,
            "cell_styles": [asdict(style) for style in block.cell_styles],
            "adaptive_width": block.adaptive_width,
            **block.sizing_options(),
        })
    note = {
        "title": snapshot.title, "layout_mode": snapshot.layout_mode,
        "auto_reference_width": snapshot.auto_reference_width,
        "blocks": blocks,
        "auto_placements": [{**asdict(p), "block_id": str(p.block_id)} for p in snapshot.auto_placements],
        "ocr": [asdict(record) for record in ocr if record.asset_hash in assets],
    }
    if len(blocks) > MAX_BLOCKS:
        raise ValueError("Dnotes 文件包含过多内容块。")
    members = {"note.json": _json_bytes(note), **{f"assets/{key}": data for key, data in assets.items()}}
    manifest = {
        "format_version": FORMAT_VERSION, "app_version": version("dnotes"),
        "files": {name: {"size": len(data), "sha256": _hash(data)} for name, data in members.items()},
    }
    manifest_data = _json_bytes(manifest)
    _validate_limits([("manifest.json", len(manifest_data)), *((name, len(data)) for name, data in members.items())])
    with atomic_destination(destination, overwrite) as path:
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("manifest.json", manifest_data)
            for name, data in members.items():
                archive.writestr(name, data)


def _archive_contents(archive: zipfile.ZipFile) -> tuple[dict, dict[str, bytes]]:
    infos = archive.infolist()
    names = {info.filename for info in infos}
    if len(names) != len(infos) or not {"manifest.json", "note.json"} <= names:
        raise ValueError("Dnotes 文件的目录结构无效。")
    _validate_limits([(info.filename, info.file_size) for info in infos])
    for info in infos:
        if (
            info.orig_filename != info.filename or _MEMBER.fullmatch(info.filename) is None
            or stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1
            or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            or (info.file_size > 1024 * 1024 and info.file_size > 500 * max(1, info.compress_size))
        ):
            raise ValueError("Dnotes 文件包含不安全的成员。")

    def read(name: str) -> bytes:
        info = archive.getinfo(name)
        with archive.open(info) as member:
            data = member.read(info.file_size + 1)
        if len(data) != info.file_size:
            raise ValueError("Dnotes 文件成员大小不符。")
        return data

    manifest = _json(read("manifest.json"))
    if type(manifest["format_version"]) is not int or manifest["format_version"] != FORMAT_VERSION:
        raise ValueError("Dnotes 文件格式版本不受支持。")
    if not isinstance(manifest["app_version"], str) or set(manifest["files"]) != names - {"manifest.json"}:
        raise ValueError("Dnotes 文件清单无效。")
    members = {}
    for name, expected in manifest["files"].items():
        data = read(name)
        digest = _hash(data)
        if type(expected["size"]) is not int or expected["size"] != len(data) or expected["sha256"] != digest:
            raise ValueError("Dnotes 文件成员校验失败。")
        if name.startswith("assets/") and name != f"assets/{digest}":
            raise ValueError("图片资源散列与路径不一致。")
        members[name] = data
    note = _json(members.pop("note.json"))
    return note, {name.removeprefix("assets/"): data for name, data in members.items()}


def _image_size(data: bytes) -> tuple[int, int]:
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    if bytes(reader.format()) not in (b"png", b"jpeg", b"jpg", b"bmp", b"webp"):
        raise ValueError("Dnotes 文件包含不支持的图片格式。")
    image = reader.read()
    if image.isNull():
        raise ValueError("无法读取 Dnotes 文件中的图片。")
    return image.width(), image.height()


def _geometry(row: dict) -> tuple[float, float, float, float]:
    values = tuple(row[name] for name in ("x", "y", "width", "height"))
    if any(type(value) not in (int, float) or not math.isfinite(value) or abs(value) > MAX_COORDINATE for value in values):
        raise ValueError("Dnotes 文件中的布局数据无效。")
    if min(values[2:]) <= 0:
        raise ValueError("Dnotes 文件中的布局尺寸无效。")
    return values


def _read_note(note: dict, assets: dict[str, bytes], folder_id: UUID | None) -> tuple[NoteSnapshot, tuple[OcrRecord, ...]]:
    title, mode, width = note["title"], note["layout_mode"], note["auto_reference_width"]
    if not isinstance(title, str) or not title.strip() or mode not in ("free", "grid", "auto"):
        raise ValueError("Dnotes 文件中的笔记信息无效。")
    if type(width) is not int or not 0 < width <= MAX_COORDINATE:
        raise ValueError("自动排版参考宽度无效。")
    items = note["blocks"]
    if not isinstance(items, list) or len(items) > MAX_BLOCKS:
        raise ValueError("Dnotes 文件包含过多内容块。")
    sizes = {digest: _image_size(data) for digest, data in assets.items()}
    ids: dict[UUID, UUID] = {}
    blocks = []
    used_assets = set()
    for row in items:
        original_id = UUID(row["id"])
        if original_id in ids:
            raise ValueError("Dnotes 文件包含重复的内容块标识。")
        block_id = ids[original_id] = uuid4()
        kind, text = row["kind"], row["text"]
        if not isinstance(text, str):
            raise ValueError("内容块文本无效。")
        geometry = _geometry(row)
        if kind == "text":
            markup = sanitize_html(row["html"]) if row["html"] is not None else None
            block = Block(block_id, *geometry, text, rich_html=markup,
                          adaptive_width=row.get("adaptive_width") is True)
        elif kind == "code" and row["language"] in CODE_LANGUAGES:
            block = Block(block_id, *geometry, text, code_language=row["language"],
                          **parse_code_size(row, geometry[3]))
        elif kind == "image":
            digest = row["image"]
            size = sizes[digest]
            if row["image_size"] is not None and tuple(row["image_size"]) != size:
                raise ValueError("Dnotes 文件中的图片尺寸与实际资源不一致。")
            used_assets.add(digest)
            block = Block(block_id, *geometry, text, assets[digest], size)
        elif kind == "table":
            if not isinstance(row["rows"], list) or any(not isinstance(cells, list) for cells in row["rows"]):
                raise ValueError("Dnotes 文件中的表格结构无效。")
            rows = rectangular_rows(row["rows"])
            columns = tuple(row["column_widths"])
            if len(columns) != len(rows[0]) or any(
                type(column) not in (int, float) or not math.isfinite(column) or column < MIN_COLUMN_WIDTH
                for column in columns
            ) or not math.isclose(sum(columns), geometry[2]):
                raise ValueError("Dnotes 文件中的表格列宽无效。")
            styles = parse_cell_styles(row.get("cell_styles", []), rows)
            block = Block(block_id, *geometry, table_rows=rows, column_widths=columns, cell_styles=styles,
                          row_min_heights=parse_row_heights(row, len(rows), geometry[3]))
        else:
            raise ValueError("Dnotes 文件包含不支持的内容块。")
        blocks.append(block)
    if used_assets != set(assets):
        raise ValueError("Dnotes 文件包含多余的图片资源。")
    placements = []
    seen = set()
    for row in note["auto_placements"]:
        block_id = ids[UUID(row["block_id"])]
        index = row["order_index"]
        if block_id in seen or type(index) is not int or not 0 <= index < MAX_BLOCKS:
            raise ValueError("自动排版位置无效。")
        seen.add(block_id)
        placements.append(Placement(block_id, *_geometry(row), index))
    records = _read_ocr(note["ocr"], used_assets)
    return NoteSnapshot(uuid4(), title, 0, tuple(blocks), folder_id, mode, tuple(placements), width), records


def _read_ocr(values, assets: set[str]) -> tuple[OcrRecord, ...]:
    records = []
    seen = set()
    for item in values:
        record = OcrRecord(**item)
        key = record.asset_hash, record.engine_version, record.model_hash
        if (
            record.asset_hash not in assets or key in seen
            or not isinstance(record.engine_version, str) or not record.engine_version
            or not isinstance(record.model_hash, str) or not _DIGEST.fullmatch(record.model_hash)
            or record.status not in ("success", "no_text", "failed") or not isinstance(record.text, str)
            or not isinstance(json.loads(record.boxes_json, parse_constant=_invalid_number), list)
        ):
            raise ValueError("Dnotes 文件中的 OCR 结果无效。")
        seen.add(key)
        records.append(record)
    return tuple(records)


def import_note(path: Path, folder_id: UUID | None = None) -> tuple[NoteSnapshot, tuple[OcrRecord, ...]]:
    try:
        if path.stat().st_size > MAX_ARCHIVE_BYTES + 8 * 1024 * 1024:
            raise ValueError("Dnotes 文件超过归档大小限制。")
        with zipfile.ZipFile(path) as archive:
            note, assets = _archive_contents(archive)
        return _read_note(note, assets, folder_id)
    except (zipfile.BadZipFile, UnicodeError, KeyError, TypeError, AttributeError, OverflowError, RecursionError) as error:
        raise ValueError("Dnotes 文件格式无效。") from error
