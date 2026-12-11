"""Engine factory and registry."""

from __future__ import annotations

from ..config import AppConfig
from ..validators import ValidationError
from .base import (
    DeliveryError,
    MessagePayload,
    PermanentDeliveryError,
    SendResult,
    TransientDeliveryError,
    WhatsAppEngine,
)
from .mock_engine import MockWhatsAppEngine
from .pywhatkit_engine import PyWhatKitEngine
from .selenium_engine import SeleniumWhatsAppEngine


class EngineRegistry:
    """Lazy registry holding reusable engine instances by name."""

    def __init__(self, config: AppConfig, custom_engines: dict[str, WhatsAppEngine] | None = None) -> None:
        self.config = config
        self._engines: dict[str, WhatsAppEngine] = dict(custom_engines or {})

    def get(self, name: str | None = None) -> WhatsAppEngine:
        key = (name or self.config.default_engine).strip().lower()
        if key in self._engines:
            return self._engines[key]
        if key == "selenium":
            self._engines[key] = SeleniumWhatsAppEngine(self.config)
        elif key == "pywhatkit":
            self._engines[key] = PyWhatKitEngine(self.config)
        elif key == "mock":
            self._engines[key] = MockWhatsAppEngine()
        else:
            raise ValidationError(
                f"Unknown engine '{key}'. Supported engines: selenium, pywhatkit, mock."
            )
        return self._engines[key]

    def close_all(self) -> None:
        for engine in self._engines.values():
            engine.close()


__all__ = [
    "DeliveryError",
    "EngineRegistry",
    "MessagePayload",
    "MockWhatsAppEngine",
    "PermanentDeliveryError",
    "PyWhatKitEngine",
    "SeleniumWhatsAppEngine",
    "SendResult",
    "TransientDeliveryError",
    "WhatsAppEngine",
]
