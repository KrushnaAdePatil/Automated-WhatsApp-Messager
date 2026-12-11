"""Deterministic mock engine for dry-run campaigns and automated testing."""

from __future__ import annotations

import threading
from typing import Any

from .base import (
    MessagePayload,
    PermanentDeliveryError,
    SendResult,
    TransientDeliveryError,
    WhatsAppEngine,
)


class MockWhatsAppEngine(WhatsAppEngine):
    """Records sent payloads in memory without opening a browser."""

    name = "mock"

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.sent_payloads: list[MessagePayload] = []
        self.transient_fail_targets: dict[str, int] = {}
        self.permanent_fail_targets: set[str] = set()

    def fail_transient(self, target: str, times: int = 1) -> None:
        with self._lock:
            self.transient_fail_targets[target] = times

    def fail_permanent(self, target: str) -> None:
        with self._lock:
            self.permanent_fail_targets.add(target)

    def send(self, payload: MessagePayload) -> SendResult:
        with self._lock:
            if payload.target in self.permanent_fail_targets:
                raise PermanentDeliveryError(f"Simulated permanent failure for {payload.target}")

            remaining = self.transient_fail_targets.get(payload.target, 0)
            if remaining > 0:
                self.transient_fail_targets[payload.target] = remaining - 1
                raise TransientDeliveryError(
                    f"Simulated transient failure for {payload.target} ({remaining} remaining)"
                )

            self.sent_payloads.append(payload)
            return SendResult(
                success=True,
                engine=self.name,
                target=payload.target,
                details="Dispatched via MockWhatsAppEngine",
            )

    def health_check(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "ready": True,
            "sent_count": len(self.sent_payloads),
        }
