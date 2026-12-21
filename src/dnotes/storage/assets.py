"""Content-addressed files written before any database reference is committed."""

import hashlib
import os
import re
import tempfile
from pathlib import Path

from dnotes.domain.errors import DnotesError


class AssetStore:
    def __init__(self, root: Path) -> None:
        self.root = root

    def path(self, digest: str) -> Path:
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise DnotesError("asset_hash", "图片资源标识无效。", False)
        return self.root / digest

    def put(self, data: bytes) -> str:
        if not isinstance(data, bytes) or not data:
            raise DnotesError("asset_data", "图片资源没有可保存的数据。", True)
        digest = hashlib.sha256(data).hexdigest()
        path = self.path(digest)
        if path.exists():
            self.read(digest)
            return digest

        self.root.mkdir(parents=True, exist_ok=True)
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False, suffix=".tmp") as handle:
                temporary_path = Path(handle.name)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_path, path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
        return digest

    def read(self, digest: str) -> bytes:
        try:
            data = self.path(digest).read_bytes()
        except FileNotFoundError as error:
            raise DnotesError("asset_missing", "找不到笔记引用的图片资源。", False) from error
        if hashlib.sha256(data).hexdigest() != digest:
            raise DnotesError("asset_corrupt", "笔记图片资源校验失败。", False)
        return data
