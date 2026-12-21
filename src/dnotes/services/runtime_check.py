"""Self-check for the frozen Qt and OCR runtime using generated test content."""

from hashlib import sha256

from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter

from dnotes.services.ocr import RapidOcrAdapter


def verify_runtime() -> int:
    if QGuiApplication.platformName() != "windows":
        return 1
    image = QImage(460, 110, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    try:
        font = QFont("Segoe UI")
        font.setPixelSize(42)
        painter.setFont(font)
        painter.drawText(20, 65, "Dnotes 42")
    finally:
        painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        return 1
    data = bytes(buffer.data())
    try:
        result = RapidOcrAdapter().recognize(sha256(data).hexdigest(), data)
    except Exception:
        return 1
    return 0 if result.status == "success" and "".join(result.text.split()) == "Dnotes42" else 1
