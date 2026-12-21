"""In-memory document for the canvas prototype."""

from dataclasses import dataclass, replace
from uuid import UUID, uuid4

from dnotes.domain.layout import AUTO_WIDTH, Placement, auto_layout
from dnotes.domain.table import CellStyle

CODE_LANGUAGES = ("plain", "python", "sql")


def parse_code_size(payload, height) -> dict:
    fixed = payload.get("code_fixed_width", False)
    minimum = payload.get("code_min_height", 0)
    if type(fixed) is not bool or type(minimum) not in (float, int) or not 0 <= minimum <= height:
        raise ValueError("代码块尺寸无效。")
    return {"code_fixed_width": fixed, "code_min_height": minimum}


@dataclass(frozen=True)
class Block:
    id: UUID
    x: float
    y: float
    width: float
    height: float
    text: str = ""
    image: bytes | None = None
    image_size: tuple[int, int] | None = None
    rich_html: str | None = None
    code_language: str | None = None
    table_rows: tuple[tuple[str, ...], ...] | None = None
    column_widths: tuple[float, ...] = ()
    adaptive_width: bool = False
    cell_styles: tuple[CellStyle, ...] = ()
    row_min_heights: tuple[float, ...] = ()
    code_fixed_width: bool = False
    code_min_height: float = 0

    def sizing_options(self) -> dict:
        if self.kind == "table" and self.row_min_heights:
            return {"row_min_heights": self.row_min_heights}
        if self.kind == "code" and (self.code_fixed_width or self.code_min_height):
            return {"code_fixed_width": self.code_fixed_width, "code_min_height": self.code_min_height}
        return {}

    @property
    def kind(self) -> str:
        if self.table_rows is not None:
            return "table"
        if self.code_language is not None:
            return "code"
        return "image" if self.image is not None else "text"


@dataclass(frozen=True)
class NoteSnapshot:
    id: UUID
    title: str
    revision: int
    blocks: tuple[Block, ...]
    folder_id: UUID | None = None
    layout_mode: str = "free"
    auto_placements: tuple[Placement, ...] = ()
    auto_reference_width: int = AUTO_WIDTH


@dataclass(frozen=True)
class DocumentState:
    blocks: tuple[Block, ...]
    layout_mode: str
    auto_order: tuple[UUID, ...] | None


class DocumentModel:
    def __init__(self) -> None:
        self.blocks: dict[UUID, Block] = {}
        self.revision = 0
        self.layout_mode = "free"
        self.auto_order: tuple[UUID, ...] | None = None
        self.auto_reference_width = AUTO_WIDTH

    def state(self) -> DocumentState:
        return DocumentState(tuple(self.blocks.values()), self.layout_mode, self.auto_order)

    @classmethod
    def from_snapshot(cls, snapshot: NoteSnapshot) -> "DocumentModel":
        model = cls()
        model.blocks = {block.id: block for block in snapshot.blocks}
        model.revision = snapshot.revision
        model.layout_mode = snapshot.layout_mode
        model.auto_reference_width = snapshot.auto_reference_width
        if snapshot.auto_placements or snapshot.layout_mode == "auto":
            order = sorted(snapshot.auto_placements, key=lambda p: (p.order_index, p.block_id))
            placed = {placement.block_id for placement in order}
            model.auto_order = tuple(p.block_id for p in order) + tuple(
                block.id for block in snapshot.blocks if block.id not in placed
            )
        return model

    def apply_state(self, state: DocumentState) -> None:
        self.blocks = {block.id: block for block in state.blocks}
        self.layout_mode = state.layout_mode
        self.auto_order = state.auto_order
        self.revision += 1

    def auto_placements(self) -> tuple[Placement, ...]:
        return auto_layout(self.blocks, self.auto_order or (), self.auto_reference_width)

    def snapshot(self, note_id: UUID, title: str) -> NoteSnapshot:
        return NoteSnapshot(
            note_id, title, self.revision, tuple(self.blocks.values()), layout_mode=self.layout_mode,
            auto_placements=self.auto_placements(), auto_reference_width=self.auto_reference_width,
        )

    def add_block(
        self, x: float, y: float, width: float, height: float,
        *, text: str = "", image: bytes | None = None,
        image_size: tuple[int, int] | None = None,
    ) -> Block:
        block = Block(uuid4(), x, y, width, height, text, image, image_size)
        self.blocks[block.id] = block
        if self.auto_order is not None:
            self.auto_order += (block.id,)
        self.revision += 1
        return block

    def edit_text(self, block_id: UUID, text: str, height: float) -> Block:
        old = self.blocks[block_id]
        if (old.text, old.height) == (text, height):
            return old
        block = replace(old, text=text, height=height)
        self.blocks[block_id] = block
        self.revision += 1
        return block

    def move_blocks(self, block_ids: set[UUID], dx: float, dy: float) -> None:
        if not block_ids or (dx == 0 and dy == 0):
            return
        for block_id in block_ids:
            block = self.blocks[block_id]
            self.blocks[block_id] = replace(block, x=block.x + dx, y=block.y + dy)
        self.revision += 1
