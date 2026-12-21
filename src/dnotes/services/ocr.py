"""Local CPU OCR adapter and a cancellable, single-worker request queue."""

import json
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import file_digest, sha256
from importlib.metadata import PackageNotFoundError, version
from importlib.util import find_spec
from pathlib import Path
from uuid import UUID

from PySide6.QtCore import QBuffer, QIODevice, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QImageReader, QPainter

from dnotes.domain.errors import DnotesError
from dnotes.domain.ocr import OcrRecord
from dnotes.storage.repository import NoteRepository

_MANIFEST = Path(__file__).resolve().parent.parent / "resources" / "ocr_models" / "manifest.json"
_MAX_SIDE = 2000


class RapidOcrAdapter:
    def __init__(self) -> None:
        self._engine = None
        self._identity: tuple[str, str] | None = None
        self._models: dict[str, Path] = {}

    def identity(self) -> tuple[str, str]:
        if self._identity is not None:
            return self._identity
        try:
            manifest = json.loads(_MANIFEST.read_text(encoding="utf-8"))
            rapid_version, ort_version = version(manifest["package"]), version("onnxruntime")
            spec = find_spec("rapidocr_onnxruntime")
            if spec is None or not spec.origin or rapid_version != manifest["version"]:
                raise FileNotFoundError
            root = Path(spec.origin).parent / "models"
            models = {}
            combined = sha256()
            for name, model in sorted(manifest["models"].items()):
                path = root / model["file"]
                with path.open("rb") as handle:
                    digest = file_digest(handle, "sha256").hexdigest()
                if digest != model["sha256"]:
                    raise ValueError("OCR model hash mismatch")
                combined.update(f"{name}:{digest}\n".encode("ascii"))
                models[name] = path
        except (OSError, ValueError, KeyError, PackageNotFoundError) as error:
            raise DnotesError("ocr_models", "缺少或无法验证离线 OCR 资源，请补齐项目锁定的本地依赖。", True) from error
        self._models = models
        self._identity = f"RapidOCR/{rapid_version}+ONNXRuntime/{ort_version}", combined.hexdigest()
        return self._identity

    def _load_engine(self):
        if self._engine is None:
            import cv2
            from rapidocr_onnxruntime import RapidOCR

            cv2.setNumThreads(1)
            options = {f"{stage}_model_path": str(path) for stage, path in self._models.items()}
            self._engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1, **options)
        return self._engine

    @staticmethod
    def _image_input(data: bytes) -> tuple[bytes, float, float, QSize]:
        original = QBuffer()
        original.setData(data)
        original.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(original)
        size = reader.size()
        if not size.isValid() or size.isEmpty():
            raise DnotesError("ocr_image", "无法读取待识别的图片尺寸。", True)
        if max(size.width(), size.height()) > _MAX_SIDE:
            reader.setScaledSize(size.scaled(_MAX_SIDE, _MAX_SIDE, Qt.AspectRatioMode.KeepAspectRatio))
        image = reader.read()
        if image.isNull():
            raise DnotesError("ocr_image", "无法读取待识别的图片。", True)
        image.setDevicePixelRatio(1)
        if image.hasAlphaChannel():
            opaque = QImage(image.size(), QImage.Format.Format_RGB32)
            if opaque.isNull():
                raise DnotesError("ocr_image", "无法分配识别图片的内存。", True)
            opaque.fill(Qt.GlobalColor.white)
            painter = QPainter(opaque)
            painter.drawImage(0, 0, image)
            painter.end()
            image = opaque
        output = QBuffer()
        output.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(output, "PNG"):
            raise DnotesError("ocr_image", "无法准备待识别的图片。", True)
        return bytes(output.data()), size.width() / image.width(), size.height() / image.height(), size

    def recognize(self, digest: str, data: bytes) -> OcrRecord:
        engine_version, model_hash = self.identity()
        png, x_scale, y_scale, size = self._image_input(data)
        outputs, _ = self._load_engine()(png)
        lines = []
        boxes = []
        for polygon, text, score in outputs or ():
            if not text or not text.strip():
                continue
            lines.append(text)
            boxes.append({
                "text": text, "confidence": float(score),
                "polygon": [[min(size.width() - 1, max(0, float(x) * x_scale)),
                             min(size.height() - 1, max(0, float(y) * y_scale))] for x, y in polygon],
            })
        return OcrRecord(
            digest, engine_version, model_hash, "success" if lines else "no_text",
            "\n".join(lines), json.dumps(boxes, ensure_ascii=False, allow_nan=False),
        )


@dataclass(frozen=True)
class OcrJob:
    note_id: UUID
    block_id: UUID
    digest: str
    data: bytes
    retry: bool
    saved: Future[bool] | None = None


class OcrQueue(QObject):
    changed = Signal(object, object, str)
    recognized = Signal(object, object, object)

    def __init__(self, repository: NoteRepository, is_current, parent=None, *, adapter=None) -> None:
        super().__init__(parent)
        self.repository = repository
        self.is_current = is_current
        self._adapter = adapter or RapidOcrAdapter()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dnotes-ocr")
        self._waiting: deque[OcrJob] = deque()
        self._job: OcrJob | None = None
        self._inference: Future[OcrRecord] | None = None
        self._write: Future[bool] | None = None
        self._result: OcrRecord | None = None
        self._canceled = False
        self._closed = False
        self._poll = QTimer(self)
        self._poll.setInterval(30)
        self._poll.timeout.connect(self._check)

    def status(self, note_id: UUID, block_id: UUID) -> str | None:
        if self._job and not self._canceled and (self._job.note_id, self._job.block_id) == (note_id, block_id):
            return "正在保存识别结果" if self._write is not None else "识别中"
        if any((job.note_id, job.block_id) == (note_id, block_id) for job in self._waiting):
            return "等待识别"
        return None

    def submit(
        self, note_id: UUID, block_id: UUID, data: bytes, *,
        retry: bool = False, saved: Future[bool] | None = None,
    ) -> None:
        if self._closed or self.status(note_id, block_id) is not None:
            return
        self._waiting.append(OcrJob(note_id, block_id, sha256(data).hexdigest(), data, retry, saved))
        self.changed.emit(note_id, block_id, "等待识别")
        self._start_next()

    def cancel(self, note_id: UUID, block_id: UUID) -> None:
        if self._job and (self._job.note_id, self._job.block_id) == (note_id, block_id) and self._write is not None:
            return
        self._waiting = deque(job for job in self._waiting if (job.note_id, job.block_id) != (note_id, block_id))
        if self._job and (self._job.note_id, self._job.block_id) == (note_id, block_id) and self._write is None:
            self._canceled = True
            if self._inference is not None:
                self._inference.cancel()
        self.changed.emit(note_id, block_id, "识别已取消")

    def _start_next(self) -> None:
        if self._job is not None or self._closed:
            return
        while self._waiting:
            job = self._waiting.popleft()
            if not self.is_current(job):
                continue
            self._job = job
            self._inference = self._executor.submit(self._run, job)
            self.changed.emit(job.note_id, job.block_id, "识别中")
            self._poll.start()
            return
        self._poll.stop()

    def _run(self, job: OcrJob) -> OcrRecord:
        if job.saved is not None:
            job.saved.result()
        engine, model = self._adapter.identity()
        if not job.retry:
            for record in self.repository.asset_ocr(job.digest):
                if (record.engine_version, record.model_hash) == (engine, model) and record.status != "failed":
                    return record
        return self._adapter.recognize(job.digest, job.data)

    def _check(self) -> None:
        job = self._job
        if job is None:
            return
        try:
            if self._inference is not None and self._inference.done():
                future, self._inference = self._inference, None
                if self._canceled or not self.is_current(job):
                    self._complete()
                    return
                self._result = future.result()
                self._write = self.repository.submit_ocr(job.note_id, job.block_id, self._result)
            if self._write is not None and self._write.done():
                if self._write.result() and self.is_current(job):
                    self.recognized.emit(job.note_id, job.block_id, self._result)
                self._complete()
        except Exception as error:
            message = error.message if isinstance(error, DnotesError) else "识别失败，请检查图片或重试。"
            self.changed.emit(job.note_id, job.block_id, message)
            self._complete()

    def _complete(self) -> None:
        self._job = None
        self._inference = None
        self._write = None
        self._result = None
        self._canceled = False
        self._start_next()

    def close(self) -> None:
        self._closed = True
        self._waiting.clear()
        self._poll.stop()
        self._executor.shutdown(wait=False, cancel_futures=True)
