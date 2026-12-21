"""Reserved interface for a disabled local model provider."""

from typing import Protocol

from dnotes.domain.errors import DnotesError


class ModelProvider(Protocol):
    def capabilities(self) -> tuple[str, ...]: ...

    def analyze_image(self, image: bytes, options: dict | None = None): ...


class DisabledProvider:
    def capabilities(self) -> tuple[str, ...]:
        return ()

    def analyze_image(self, image: bytes, options: dict | None = None):
        raise DnotesError("model_disabled", "本地模型功能未启用。", False)
