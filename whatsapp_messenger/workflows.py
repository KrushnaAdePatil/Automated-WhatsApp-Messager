"""Business notification workflows: CSV import, templates, reminders, and audit exports."""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Any

from .database import Database
from .scheduler import MessengerService
from .validators import ValidationError

DEFAULT_BUSINESS_TEMPLATES: list[dict[str, str]] = [
    {
        "name": "appointment_reminder",
        "category": "reminder",
        "body": (
            "Hello {name}, this is a friendly reminder of your appointment with {company} "
            "on {appointment_date} at {appointment_time}. Reply CONFIRM if you will attend."
        ),
    },
    {
        "name": "payment_due_alert",
        "category": "billing",
        "body": (
            "Hi {name}, invoice #{invoice_id} for {amount} is due on {due_date}. "
            "Please reach out if you need any assistance."
        ),
    },
    {
        "name": "order_dispatched",
        "category": "logistics",
        "body": (
            "Great news {name}! Your order #{order_id} has been dispatched via {carrier}. "
            "Tracking reference: {tracking_code}."
        ),
    },
    {
        "name": "team_daily_standup",
        "category": "internal",
        "body": (
            "Good morning {name}! Reminder: {meeting_title} starts at {meeting_time}. "
            "Agenda: {agenda}"
        ),
    },
]


def seed_business_templates(db: Database, *, overwrite: bool = False) -> list[dict[str, Any]]:
    """Install built-in business notification templates if missing."""
    created_or_updated: list[dict[str, Any]] = []
    for tpl in DEFAULT_BUSINESS_TEMPLATES:
        existing = db.get_template_by_name(tpl["name"])
        if existing and not overwrite:
            created_or_updated.append(existing)
            continue
        created_or_updated.append(
            db.upsert_template(
                name=tpl["name"],
                body=tpl["body"],
                category=tpl["category"],
            )
        )
    return created_or_updated


def import_contacts_csv(
    service: MessengerService,
    csv_path: str | Path,
    *,
    group_name: str | None = None,
    default_region: str | None = None,
) -> dict[str, Any]:
    """Import contacts from a CSV file and optionally assign them to a recipient group."""
    path = Path(csv_path).expanduser().resolve()
    if not path.exists() or not path.is_file():
        raise ValidationError(f"CSV file not found: {path}")

    region = default_region or service.config.default_country_code
    group: dict[str, Any] | None = None
    if group_name:
        group = service.db.get_group_by_name(group_name)
        if group is None:
            group = service.db.create_group(
                group_name, description=f"Imported from {path.name}"
            )

    imported: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            raise ValidationError("CSV file has no header row.")

        normalized_fields = {f.strip().lower(): f for f in reader.fieldnames}
        if "name" not in normalized_fields or "phone" not in normalized_fields:
            raise ValidationError("CSV must contain 'name' and 'phone' columns.")

        for row_num, raw_row in enumerate(reader, start=2):
            row = {k.strip().lower(): (v or "").strip() for k, v in raw_row.items() if k}
            name = row.get("name", "")
            phone = row.get("phone", "")
            email = row.get("email", "")
            tags_raw = row.get("tags", "")
            tags = [t.strip() for t in tags_raw.split(";") if t.strip()]
            opted_out = row.get("opted_out", "").lower() in {"1", "true", "yes"}
            extra_meta = {
                k: v
                for k, v in row.items()
                if k not in {"name", "phone", "email", "tags", "opted_out"} and v != ""
            }

            try:
                contact = service.db.upsert_contact(
                    name=name,
                    phone=phone,
                    email=email,
                    tags=tags,
                    metadata=extra_meta,
                    opted_out=opted_out,
                    default_region=region,
                )
                if group is not None:
                    service.db.add_contact_to_group(group["id"], contact["id"])
                imported.append(contact)
            except ValidationError as exc:
                errors.append({"row": str(row_num), "phone": phone, "error": str(exc)})

    service.db.log_event(
        "INFO",
        "csv_imported",
        f"Imported {len(imported)} contacts from {path.name} ({len(errors)} errors)",
    )
    return {
        "imported_count": len(imported),
        "error_count": len(errors),
        "group": group["name"] if group else None,
        "contacts": imported,
        "errors": errors,
    }


def schedule_appointment_reminder(
    service: MessengerService,
    *,
    contact_phone: str,
    scheduled_at: str | datetime,
    company: str,
    appointment_date: str,
    appointment_time: str,
    engine: str | None = None,
    media_path: str | Path | None = None,
) -> dict[str, Any]:
    """Schedule a personalized appointment reminder using the appointment_reminder template."""
    seed_business_templates(service.db)
    return service.schedule_message(
        title=f"Appointment Reminder ({contact_phone})",
        job_type="reminder",
        engine=engine,
        target_type="phone",
        target_value=contact_phone,
        template_name="appointment_reminder",
        media_path=media_path,
        scheduled_at=scheduled_at,
        variables={
            "company": company,
            "appointment_date": appointment_date,
            "appointment_time": appointment_time,
        },
    )


def export_dispatch_report_csv(
    db: Database, job_id: int, output_path: str | Path
) -> Path:
    """Export per-recipient delivery statuses and errors for a job to CSV."""
    job = db.get_job(job_id)
    if job is None:
        raise ValidationError(f"Job id={job_id} not found.")
    items = db.get_dispatch_items(job_id)
    out = Path(output_path).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    fieldnames = [
        "job_id",
        "job_title",
        "dispatch_item_id",
        "recipient_label",
        "recipient_target",
        "status",
        "attempts",
        "engine_used",
        "sent_at",
        "last_error",
    ]
    with out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        for item in items:
            writer.writerow(
                {
                    "job_id": job["id"],
                    "job_title": job["title"],
                    "dispatch_item_id": item["id"],
                    "recipient_label": item["recipient_label"],
                    "recipient_target": item["recipient_target"],
                    "status": item["status"],
                    "attempts": item["attempts"],
                    "engine_used": item["engine_used"],
                    "sent_at": item["sent_at"],
                    "last_error": item["last_error"],
                }
            )
    return out
