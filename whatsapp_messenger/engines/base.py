"""Base abstractions and errors for WhatsApp delivery engines."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


class DeliveryError(RuntimeError):
    """Base error raised when a WhatsApp dispatch fails."""

    retryable: bool = True


class TransientDeliveryError(DeliveryError):
    """Temporary error (network glitch, timeout, browser busy) safe to retry."""

    retryable = True


class PermanentDeliveryError(DeliveryError):
    """Non-retryable error (invalid number, unsupported media, missing file)."""

    retryable = False


@dataclass(frozen=True)
class MessagePayload:
    """Normalized message dispatch request passed to an engine."""

    target: str
    message: str = ""
    media_path: Path | None = None
    media_type: str = ""
    is_group_chat: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SendResult:
    """Outcome of a single dispatch attempt."""

    success: bool
    engine: str
    target: str
    details: str = ""


class WhatsAppEngine(ABC):
    """Abstract interface implemented by Selenium, PyWhatKit, and Mock engines."""

    name: str = "base"

    @abstractmethod
    def send(self, payload: MessagePayload) -> SendResult:
        """Deliver a single message payload synchronously."""

    def health_check(self) -> dict[str, Any]:
        """Return diagnostic readiness information for this engine."""
        return {"engine": self.name, "ready": True}

    def close(self) -> None:
        """Release underlying browser or session resources if held."""
        return None
