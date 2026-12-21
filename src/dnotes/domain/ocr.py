"""Stored OCR results shared by note exchange and OCR adapters."""

from dataclasses import dataclass


@dataclass(frozen=True)
class OcrRecord:
    asset_hash: str
    engine_version: str
    model_hash: str
    status: str
    text: str
    boxes_json: str = "[]"
