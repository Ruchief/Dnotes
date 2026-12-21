"""Shared validation and TSV interchange for editable table blocks."""

import csv
import io
import math
import re
from dataclasses import dataclass

MAX_ROWS = 1000
MAX_COLUMNS = 100
MIN_COLUMN_WIDTH = 48
DEFAULT_COLUMN_WIDTH = 104

Cell = tuple[int, int]


def parse_dimensions(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"\s*([0-9]{1,4})\s*[*xX×]\s*([0-9]{1,3})\s*", value)
    if match:
        rows, columns = map(int, match.groups())
        if 1 <= rows <= MAX_ROWS and 1 <= columns <= MAX_COLUMNS:
            return rows, columns
    raise ValueError(f"请输入行数 × 列数，例如 3*5。行数为 1–{MAX_ROWS}，列数为 1–{MAX_COLUMNS}。")


def parse_row_heights(payload, count, height) -> tuple[float, ...]:
    values = payload.get("row_min_heights", [])
    if (not isinstance(values, list) or len(values) not in (0, count)
            or any(type(v) not in (int, float) or not 0 <= v <= height for v in values)
            or sum(values) > height + 1e-6):
        raise ValueError("表格行高无效。")
    return tuple(values)


@dataclass(frozen=True)
class CellStyle:
    row: int
    column: int
    family: str = ""
    size: float = 0
    color: str = ""
    bold: bool = False
    italic: bool = False
    underline: bool = False

    @property
    def cell(self) -> Cell:
        return self.row, self.column


def parse_cell_styles(raw, rows) -> tuple[CellStyle, ...]:
    invalid = "表格单元格样式无效。"
    if not isinstance(raw, list) or len(raw) > len(rows) * len(rows[0]):
        raise ValueError(invalid)
    result = {}
    for entry in raw:
        try:
            style = CellStyle(**entry)
        except TypeError as error:
            raise ValueError(invalid) from error
        if (
            type(style.row) is not int or not 0 <= style.row < len(rows)
            or type(style.column) is not int or not 0 <= style.column < len(rows[0])
            or style.cell in result
            or not isinstance(style.family, str) or len(style.family) > 256
            or type(style.size) not in (int, float) or not 0 <= style.size <= 512
            or not math.isfinite(style.size)
            or not isinstance(style.color, str) or style.color and not re.fullmatch("#[0-9a-fA-F]{6}", style.color)
            or any(type(flag) is not bool for flag in (style.bold, style.italic, style.underline))
        ):
            raise ValueError(invalid)
        result[style.cell] = style
    return tuple(result.values())


def rectangular_rows(rows) -> tuple[tuple[str, ...], ...]:
    rows = tuple(tuple(row) for row in rows)
    width = max((len(row) for row in rows), default=0)
    if not rows or not width:
        raise ValueError("表格至少需要一行一列。")
    if len(rows) > MAX_ROWS or width > MAX_COLUMNS:
        raise ValueError(f"表格最多支持 {MAX_ROWS} 行和 {MAX_COLUMNS} 列。")
    if any(not isinstance(cell, str) for row in rows for cell in row):
        raise ValueError("表格单元格必须为文本。")
    return tuple(row + ("",) * (width - len(row)) for row in rows)


def parse_tsv(text: str) -> tuple[tuple[str, ...], ...]:
    try:
        reader = csv.reader(io.StringIO(text, newline=""), delimiter="\t", strict=True)
        rows = []
        for row in reader:
            rows.append(row)
            if len(rows) > MAX_ROWS:
                raise ValueError(f"表格最多支持 {MAX_ROWS} 行。")
        return rectangular_rows(rows)
    except csv.Error as error:
        raise ValueError("无法解析剪贴板中的 TSV 表格。") from error


def to_tsv(rows: tuple[tuple[str, ...], ...]) -> str:
    output = io.StringIO(newline="")
    csv.writer(output, delimiter="\t", lineterminator="\r\n").writerows(rows)
    return output.getvalue()
