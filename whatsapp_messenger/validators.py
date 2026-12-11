"""Input validation, phone normalization, media detection, and template rendering."""

from __future__ import annotations

import locale
import string
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import phonenumbers
from phonenumbers import NumberParseException, PhoneNumberType, geocoder

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".3gp"}
AUDIO_EXTENSIONS = {".mp3", ".ogg", ".wav", ".m4a", ".aac", ".opus"}
DOCUMENT_EXTENSIONS = {
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".csv",
    ".txt",
    ".zip",
    ".json",
    ".xml",
}
ALLOWED_MEDIA_EXTENSIONS = (
    IMAGE_EXTENSIONS | VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | DOCUMENT_EXTENSIONS
)

VALID_ENGINES = {"selenium", "pywhatkit", "mock"}
VALID_TARGET_TYPES = {"phone", "contact", "group", "whatsapp_group", "bulk_phones"}
VALID_JOB_TYPES = {"message", "reminder", "campaign"}


class ValidationError(ValueError):
    """Raised when user-supplied message, contact, media, or schedule data is invalid."""


_NUMBER_TYPE_LABELS = {
    PhoneNumberType.MOBILE: "Mobile",
    PhoneNumberType.FIXED_LINE: "Landline",
    PhoneNumberType.FIXED_LINE_OR_MOBILE: "Mobile / Landline",
    PhoneNumberType.TOLL_FREE: "Toll-Free",
    PhoneNumberType.VOIP: "VoIP",
    PhoneNumberType.PERSONAL_NUMBER: "Personal",
    PhoneNumberType.UNKNOWN: "Unknown",
}

_TZ_NAME_TO_REGION = {
    "india": "IN",
    "ist": "IN",
    "calcutta": "IN",
    "kolkata": "IN",
    "london": "GB",
    "gmt standard": "GB",
    "tokyo": "JP",
    "singapore": "SG",
    "sydney": "AU",
    "melbourne": "AU",
    "dubai": "AE",
    "arabian": "AE",
    "berlin": "DE",
    "paris": "FR",
    "toronto": "CA",
}


def detect_local_region() -> str:
    """Infer ISO 3166-1 alpha-2 country code from local timezone offset or OS locale."""
    tz_names = " ".join(time.tzname).lower()
    for keyword, region in _TZ_NAME_TO_REGION.items():
        if keyword in tz_names:
            return region

    offset = datetime.now().astimezone().utcoffset()
    if offset is not None:
        total_minutes = int(offset.total_seconds() // 60)
        if total_minutes == 330:  # UTC+05:30 (IST / SLST)
            return "IN"
        if total_minutes == 540:  # UTC+09:00
            return "JP"

    loc = locale.getlocale()[0] or ""
    if "_" in loc:
        territory = loc.split("_", 1)[1][:2].upper()
        if len(territory) == 2 and territory.isalpha():
            return territory

    return "US"


def _country_name_for_region(region_code: str | None, parsed: Any = None) -> str:
    if parsed is not None:
        name = geocoder.country_name_for_number(parsed, "en")
        if name:
            return name
    return region_code or "Unknown"


def inspect_phone_number(
    phone: str, default_region: str | None = None
) -> dict[str, Any]:
    """Inspect a phone string and automatically detect its region, country, and validity."""
    fallback_region = (default_region or detect_local_region()).upper()
    raw = (phone or "").strip()
    if not raw:
        return {
            "input": phone,
            "valid": False,
            "possible": False,
            "region_code": fallback_region,
            "country_code": phonenumbers.country_code_for_region(fallback_region) or None,
            "country_name": "",
            "location": "",
            "number_type": "",
            "e164": "",
            "international": "",
            "national": "",
            "default_region": fallback_region,
            "error": "Enter a phone number.",
        }

    # Try international parse when '+' or '00' prefix is present; otherwise use default_region.
    has_intl_prefix = raw.startswith("+") or raw.startswith("00")
    parse_region = None if raw.startswith("+") else fallback_region

    parsed = None
    try:
        parsed = phonenumbers.parse(raw, parse_region)
    except NumberParseException as exc:
        err_msg = str(exc)
        # If user omitted '+' on a longer international number (e.g. 919876543210), try with '+'
        digits = "".join(ch for ch in raw if ch.isdigit())
        if not has_intl_prefix and len(digits) >= 11:
            try:
                alt = phonenumbers.parse(f"+{digits}", None)
                if phonenumbers.is_valid_number(alt):
                    parsed = alt
            except NumberParseException:
                pass
        if parsed is None:
            return {
                "input": raw,
                "valid": False,
                "possible": False,
                "region_code": fallback_region,
                "country_code": phonenumbers.country_code_for_region(fallback_region) or None,
                "country_name": "",
                "location": "",
                "number_type": "",
                "e164": "",
                "international": "",
                "national": "",
                "default_region": fallback_region,
                "error": err_msg,
            }

    # If national parse under fallback_region wasn't valid, check if user typed E.164 digits without '+'
    if not phonenumbers.is_valid_number(parsed) and not has_intl_prefix:
        digits = "".join(ch for ch in raw if ch.isdigit())
        if len(digits) >= 11:
            try:
                alt = phonenumbers.parse(f"+{digits}", None)
                if phonenumbers.is_valid_number(alt):
                    parsed = alt
            except NumberParseException:
                pass

    possible = phonenumbers.is_possible_number(parsed)
    valid = phonenumbers.is_valid_number(parsed)
    detected_region = phonenumbers.region_code_for_number(parsed) or (
        None if raw.startswith("+") else fallback_region
    )
    num_type = phonenumbers.number_type(parsed)
    location = geocoder.description_for_number(parsed, "en") or ""
    country_name = _country_name_for_region(detected_region, parsed)

    return {
        "input": raw,
        "valid": valid,
        "possible": possible,
        "region_code": detected_region or "",
        "country_code": parsed.country_code,
        "country_name": country_name,
        "location": location,
        "number_type": _NUMBER_TYPE_LABELS.get(num_type, "Other"),
        "e164": phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
        if valid
        else "",
        "international": phonenumbers.format_number(
            parsed, phonenumbers.PhoneNumberFormat.INTERNATIONAL
        )
        if possible
        else raw,
        "national": phonenumbers.format_number(
            parsed, phonenumbers.PhoneNumberFormat.NATIONAL
        )
        if possible
        else raw,
        "default_region": fallback_region,
        "error": ""
        if valid
        else f"Not a valid number for {country_name or detected_region or 'international'}.",
    }


def normalize_phone(phone: str, default_region: str | None = None) -> str:
    """Validate and normalize a phone number to strict E.164 format (e.g. +14155552671)."""
    if not phone or not str(phone).strip():
        raise ValidationError("Phone number cannot be empty.")

    info = inspect_phone_number(phone, default_region=default_region)
    if not info["valid"] or not info["e164"]:
        raise ValidationError(
            f"Invalid phone number '{phone}': {info['error'] or 'unrecognized format'}"
        )
    return info["e164"]


def detect_media_type(path: str | Path) -> str:
    """Detect WhatsApp media category from file extension."""
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXTENSIONS:
        return "image"
    if ext in VIDEO_EXTENSIONS:
        return "video"
    if ext in AUDIO_EXTENSIONS:
        return "audio"
    if ext in DOCUMENT_EXTENSIONS:
        return "document"
    raise ValidationError(
        f"Unsupported media file extension '{ext or '(none)'}'. "
        f"Supported: {sorted(ALLOWED_MEDIA_EXTENSIONS)}"
    )


def validate_media_file(path: str | Path) -> tuple[Path, str]:
    """Verify a media attachment exists, is non-empty, and return (resolved_path, media_type)."""
    if not path or not str(path).strip():
        raise ValidationError("Media file path cannot be empty.")

    resolved = Path(path).expanduser().resolve()
    if not resolved.exists():
        raise ValidationError(f"Media file does not exist: {resolved}")
    if not resolved.is_file():
        raise ValidationError(f"Media path is not a file: {resolved}")
    if resolved.stat().st_size == 0:
        raise ValidationError(f"Media file is empty (0 bytes): {resolved}")

    media_type = detect_media_type(resolved)
    return resolved, media_type


class _SafeFormatDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render_template(
    template_text: str,
    variables: dict[str, Any] | None = None,
    *,
    strict: bool = False,
) -> str:
    """Render {variable} placeholders in a message template."""
    if not template_text:
        return ""
    data = {k: ("" if v is None else v) for k, v in (variables or {}).items()}
    formatter = string.Formatter()

    if strict:
        try:
            return formatter.vformat(template_text, (), data)
        except KeyError as exc:
            raise ValidationError(f"Missing template variable: {exc}") from exc
        except ValueError as exc:
            raise ValidationError(f"Invalid template format string: {exc}") from exc

    try:
        return formatter.vformat(template_text, (), _SafeFormatDict(data))
    except ValueError as exc:
        raise ValidationError(f"Invalid template format string: {exc}") from exc


def parse_scheduled_datetime(value: str | datetime | None) -> datetime:
    """Parse ISO-8601 or common datetime strings into a UTC timezone-aware datetime."""
    if value is None:
        return datetime.now(timezone.utc)

    if isinstance(value, datetime):
        dt = value
    else:
        raw = str(value).strip()
        if not raw:
            return datetime.now(timezone.utc)
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    dt = datetime.strptime(raw, fmt)
                    break
                except ValueError:
                    continue
            else:
                raise ValidationError(
                    f"Invalid datetime '{value}'. Use ISO format like '2026-12-10T18:30' or '2026-12-10 18:30'."
                )

    if dt.tzinfo is None:
        local_tz = datetime.now().astimezone().tzinfo
        dt = dt.replace(tzinfo=local_tz)
    return dt.astimezone(timezone.utc)


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def validate_recurrence(recurrence: str) -> str:
    """Validate recurrence rule ('none', 'hourly', 'daily', 'weekly', 'monthly', 'interval_minutes:N')."""
    rule = (recurrence or "none").strip().lower()
    if rule in {"none", "hourly", "daily", "weekly", "monthly"}:
        return rule
    if rule.startswith("interval_minutes:"):
        try:
            minutes = int(rule.split(":", 1)[1])
        except ValueError as exc:
            raise ValidationError(f"Invalid interval_minutes rule: '{recurrence}'") from exc
        if minutes < 1:
            raise ValidationError("interval_minutes must be at least 1 minute.")
        return f"interval_minutes:{minutes}"
    raise ValidationError(
        f"Unsupported recurrence '{recurrence}'. "
        "Allowed: none, hourly, daily, weekly, monthly, interval_minutes:<N>"
    )
