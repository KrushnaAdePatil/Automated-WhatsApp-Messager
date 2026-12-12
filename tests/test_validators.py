"""Tests for phone normalization, media validation, template rendering, and datetime parsing."""

from datetime import timezone
from pathlib import Path

import pytest

from whatsapp_messenger.validators import (
    ValidationError,
    detect_local_region,
    detect_media_type,
    inspect_phone_number,
    normalize_phone,
    parse_scheduled_datetime,
    render_template,
    validate_media_file,
    validate_recurrence,
)


def test_normalize_phone_e164_and_local():
    assert normalize_phone("+1 (415) 555-2671") == "+14155552671"
    assert normalize_phone("4155552671", default_region="US") == "+14155552671"
    assert normalize_phone("9876543210", default_region="IN") == "+919876543210"
    assert normalize_phone("919876543210", default_region="US") == "+919876543210"


def test_inspect_phone_number_auto_detects_region():
    in_info = inspect_phone_number("+91 98765 43210")
    assert in_info["valid"] is True
    assert in_info["region_code"] == "IN"
    assert in_info["country_code"] == 91
    assert in_info["country_name"] == "India"
    assert in_info["e164"] == "+919876543210"

    uk_info = inspect_phone_number("+442079460123")
    assert uk_info["valid"] is True
    assert uk_info["region_code"] == "GB"
    assert uk_info["country_code"] == 44

    local_reg = detect_local_region()
    assert len(local_reg) == 2 and local_reg.isalpha()


def test_normalize_phone_rejects_invalid():
    with pytest.raises(ValidationError):
        normalize_phone("")
    with pytest.raises(ValidationError):
        normalize_phone("12345")


def test_validate_media_file(tmp_path: Path):
    img = tmp_path / "promo.png"
    img.write_bytes(b"fake-png-bytes")
    resolved, kind = validate_media_file(img)
    assert resolved == img.resolve()
    assert kind == "image"

    pdf = tmp_path / "invoice.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    _, pdf_kind = validate_media_file(pdf)
    assert pdf_kind == "document"

    assert detect_media_type("clip.mp4") == "video"
    assert detect_media_type("voice.mp3") == "audio"


def test_validate_media_file_errors(tmp_path: Path):
    empty = tmp_path / "empty.jpg"
    empty.write_bytes(b"")
    with pytest.raises(ValidationError, match="empty"):
        validate_media_file(empty)

    bad = tmp_path / "script.exe"
    bad.write_bytes(b"mz")
    with pytest.raises(ValidationError, match="Unsupported"):
        validate_media_file(bad)

    with pytest.raises(ValidationError, match="does not exist"):
        validate_media_file(tmp_path / "missing.png")


def test_render_template():
    rendered = render_template("Hi {name}, your invoice #{id} is due.", {"name": "Alice", "id": 42})
    assert rendered == "Hi Alice, your invoice #42 is due."

    # Non-strict leaves unknown placeholders intact
    partial = render_template("Hi {name}, code={code}", {"name": "Bob"})
    assert partial == "Hi Bob, code={code}"

    with pytest.raises(ValidationError):
        render_template("Hi {name}", {}, strict=True)


def test_parse_scheduled_datetime_and_recurrence():
    dt = parse_scheduled_datetime("2026-12-10T18:30:00+00:00")
    assert dt.tzinfo == timezone.utc
    assert dt.year == 2026 and dt.hour == 18

    local_dt = parse_scheduled_datetime("2026-12-10 18:30")
    assert local_dt.tzinfo == timezone.utc

    with pytest.raises(ValidationError):
        parse_scheduled_datetime("not-a-date")

    assert validate_recurrence("DAILY") == "daily"
    assert validate_recurrence("interval_minutes:15") == "interval_minutes:15"
    with pytest.raises(ValidationError):
        validate_recurrence("interval_minutes:0")
