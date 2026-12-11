"""Configuration management for Automated WhatsApp Messenger."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .validators import detect_local_region


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw is not None else default


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    return float(raw) if raw is not None else default


@dataclass
class AppConfig:
    """Runtime configuration with environment variable support."""

    base_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get("WAM_DATA_DIR", Path.cwd() / "data")
        ).resolve()
    )
    db_path: Path | None = None
    chrome_profile_dir: Path | None = None
    media_dir: Path | None = None
    log_dir: Path | None = None

    default_country_code: str = field(
        default_factory=lambda: os.environ.get(
            "WAM_DEFAULT_COUNTRY_CODE", detect_local_region()
        )
    )
    default_engine: str = field(
        default_factory=lambda: os.environ.get("WAM_ENGINE", "selenium")
    )
    headless: bool = field(default_factory=lambda: _env_bool("WAM_HEADLESS", False))

    # Selenium / WhatsApp Web timeouts (seconds)
    login_timeout_sec: int = field(
        default_factory=lambda: _env_int("WAM_LOGIN_TIMEOUT_SEC", 90)
    )
    action_timeout_sec: int = field(
        default_factory=lambda: _env_int("WAM_ACTION_TIMEOUT_SEC", 25)
    )
    pywhatkit_wait_time_sec: int = field(
        default_factory=lambda: _env_int("WAM_PYWHATKIT_WAIT_SEC", 15)
    )
    pywhatkit_close_time_sec: int = field(
        default_factory=lambda: _env_int("WAM_PYWHATKIT_CLOSE_SEC", 4)
    )

    # Reliability & rate-limiting controls
    min_bulk_delay_sec: float = field(
        default_factory=lambda: _env_float("WAM_MIN_DELAY_SEC", 4.0)
    )
    max_bulk_delay_sec: float = field(
        default_factory=lambda: _env_float("WAM_MAX_DELAY_SEC", 9.0)
    )
    max_retries: int = field(
        default_factory=lambda: _env_int("WAM_MAX_RETRIES", 3)
    )
    retry_backoff_sec: float = field(
        default_factory=lambda: _env_float("WAM_RETRY_BACKOFF_SEC", 15.0)
    )
    scheduler_poll_sec: float = field(
        default_factory=lambda: _env_float("WAM_POLL_INTERVAL_SEC", 2.0)
    )

    def __post_init__(self) -> None:
        self.base_dir = Path(self.base_dir).resolve()
        if self.db_path is None:
            env_db = os.environ.get("WAM_DB_PATH")
            self.db_path = Path(env_db).resolve() if env_db else self.base_dir / "messenger.db"
        else:
            self.db_path = Path(self.db_path).resolve()

        if self.chrome_profile_dir is None:
            env_prof = os.environ.get("WAM_CHROME_PROFILE_DIR")
            self.chrome_profile_dir = (
                Path(env_prof).resolve()
                if env_prof
                else self.base_dir / "chrome_profile"
            )
        else:
            self.chrome_profile_dir = Path(self.chrome_profile_dir).resolve()

        if self.media_dir is None:
            self.media_dir = self.base_dir / "media"
        else:
            self.media_dir = Path(self.media_dir).resolve()

        if self.log_dir is None:
            self.log_dir = self.base_dir / "logs"
        else:
            self.log_dir = Path(self.log_dir).resolve()

    def ensure_directories(self) -> None:
        """Create required data directories if they do not exist."""
        for directory in (
            self.base_dir,
            self.db_path.parent,
            self.chrome_profile_dir,
            self.media_dir,
            self.log_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
