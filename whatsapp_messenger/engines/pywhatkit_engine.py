"""PyWhatKit WhatsApp engine wrapper."""

from __future__ import annotations

import logging
import threading
from typing import Any

from ..config import AppConfig
from ..validators import detect_media_type
from .base import (
    MessagePayload,
    PermanentDeliveryError,
    SendResult,
    TransientDeliveryError,
    WhatsAppEngine,
)

logger = logging.getLogger(__name__)


class PyWhatKitEngine(WhatsAppEngine):
    """Dispatches WhatsApp text and image messages using PyWhatKit."""

    name = "pywhatkit"

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self._lock = threading.RLock()

    @staticmethod
    def _load_pywhatkit() -> Any:
        try:
            import pywhatkit  # noqa: PLC0415

            return pywhatkit
        except ImportError as exc:
            raise PermanentDeliveryError(
                "pywhatkit is not installed. Run pip install pywhatkit."
            ) from exc
        except Exception as exc:
            # pywhatkit raises InternetException at import time if offline
            raise TransientDeliveryError(
                f"PyWhatKit failed to initialize (check internet connectivity): {exc}"
            ) from exc

    def send(self, payload: MessagePayload) -> SendResult:
        with self._lock:
            pwk = self._load_pywhatkit()
            wait_sec = max(8, int(self.config.pywhatkit_wait_time_sec))
            close_sec = max(2, int(self.config.pywhatkit_close_time_sec))

            if payload.media_path is not None:
                media_type = payload.media_type or detect_media_type(payload.media_path)
                if media_type != "image":
                    raise PermanentDeliveryError(
                        f"PyWhatKit only supports image attachments (got '{media_type}'). "
                        "Use engine='selenium' for documents, videos, and audio."
                    )
                try:
                    pwk.sendwhats_image(
                        receiver=payload.target,
                        img_path=str(payload.media_path.resolve()),
                        caption=payload.message or "",
                        wait_time=wait_sec,
                        tab_close=True,
                        close_time=close_sec,
                    )
                except Exception as exc:
                    raise TransientDeliveryError(f"PyWhatKit image dispatch failed: {exc}") from exc

                return SendResult(
                    success=True,
                    engine=self.name,
                    target=payload.target,
                    details="Dispatched image via PyWhatKit",
                )

            if not payload.message:
                raise PermanentDeliveryError("Message text cannot be empty when no media is attached.")

            try:
                if payload.is_group_chat:
                    pwk.sendwhatmsg_to_group_instantly(
                        group_id=payload.target,
                        message=payload.message,
                        wait_time=wait_sec,
                        tab_close=True,
                        close_time=close_sec,
                    )
                else:
                    pwk.sendwhatmsg_instantly(
                        phone_no=payload.target,
                        message=payload.message,
                        wait_time=wait_sec,
                        tab_close=True,
                        close_time=close_sec,
                    )
            except Exception as exc:
                raise TransientDeliveryError(f"PyWhatKit text dispatch failed: {exc}") from exc

            return SendResult(
                success=True,
                engine=self.name,
                target=payload.target,
                details="Dispatched text via PyWhatKit",
            )

    def health_check(self) -> dict[str, Any]:
        return {
            "engine": self.name,
            "ready": True,
            "wait_time_sec": self.config.pywhatkit_wait_time_sec,
            "supports_documents": False,
        }
