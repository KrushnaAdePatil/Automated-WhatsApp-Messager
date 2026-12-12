"""Persistent scheduling, bulk fan-out, retry handling, and background worker."""

from __future__ import annotations

import calendar
import json
import logging
import random
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .config import AppConfig
from .database import Database
from .engines import (
    DeliveryError,
    EngineRegistry,
    MessagePayload,
    PermanentDeliveryError,
    WhatsAppEngine,
)
from .validators import (
    VALID_ENGINES,
    VALID_JOB_TYPES,
    VALID_TARGET_TYPES,
    ValidationError,
    normalize_phone,
    parse_scheduled_datetime,
    render_template,
    utc_now_iso,
    validate_media_file,
    validate_recurrence,
)

logger = logging.getLogger(__name__)


def compute_next_occurrence(current_utc: datetime, recurrence: str) -> datetime:
    """Calculate the next UTC occurrence timestamp for a recurring job."""
    rule = validate_recurrence(recurrence)
    dt = current_utc.astimezone(timezone.utc)
    if rule == "hourly":
        return dt + timedelta(hours=1)
    if rule == "daily":
        return dt + timedelta(days=1)
    if rule == "weekly":
        return dt + timedelta(weeks=1)
    if rule == "monthly":
        month = dt.month + 1
        year = dt.year + (month - 1) // 12
        month = ((month - 1) % 12) + 1
        last_day = calendar.monthrange(year, month)[1]
        return dt.replace(year=year, month=month, day=min(dt.day, last_day))
    if rule.startswith("interval_minutes:"):
        minutes = int(rule.split(":", 1)[1])
        return dt + timedelta(minutes=minutes)
    raise ValidationError(f"Cannot compute next occurrence for recurrence '{recurrence}'.")


class MessengerService:
    """High-level orchestration for scheduling, resolving targets, and dispatching messages."""

    def __init__(
        self,
        config: AppConfig | None = None,
        *,
        db: Database | None = None,
        engines: EngineRegistry | None = None,
    ) -> None:
        self.config = config or AppConfig()
        self.config.ensure_directories()
        self.db = db or Database(self.config.db_path)  # type: ignore[arg-type]
        self.engines = engines or EngineRegistry(self.config)

    def close(self) -> None:
        self.engines.close_all()
        self.db.close()

    def _resolve_template_and_media(
        self,
        *,
        message_body: str,
        template_id: int | None,
        template_name: str | None,
        media_path: str | Path | None,
    ) -> tuple[str, int | None, str, str]:
        tpl: dict[str, Any] | None = None
        if template_id is not None:
            tpl = self.db.get_template(template_id)
            if tpl is None:
                raise ValidationError(f"Template id={template_id} not found.")
        elif template_name:
            tpl = self.db.get_template_by_name(template_name)
            if tpl is None:
                raise ValidationError(f"Template '{template_name}' not found.")

        resolved_body = message_body or (tpl["body"] if tpl else "")
        raw_media = str(media_path) if media_path else (tpl["default_media_path"] if tpl else "")
        resolved_media = ""
        resolved_media_type = ""
        if raw_media and raw_media.strip():
            m_path, m_type = validate_media_file(raw_media)
            resolved_media = str(m_path)
            resolved_media_type = m_type

        if not resolved_body and not resolved_media:
            raise ValidationError("Provide either a message body, template, or media attachment.")

        return resolved_body, (tpl["id"] if tpl else None), resolved_media, resolved_media_type

    def _build_dispatch_items(
        self,
        *,
        target_type: str,
        target_value: str,
        message_body: str,
        media_path: str,
        extra_vars: dict[str, Any],
        respect_opt_out: bool,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Validate target and expand it into per-recipient dispatch items."""
        if target_type == "phone":
            phone = normalize_phone(target_value, default_region=self.config.default_country_code)
            contact = self.db.get_contact_by_phone(
                phone, default_region=self.config.default_country_code
            )
            vars_map = self._contact_variables(contact, extra_vars, fallback_phone=phone)
            rendered = render_template(message_body, vars_map)
            if contact and contact["opted_out"] and respect_opt_out:
                item = {
                    "contact_id": contact["id"],
                    "recipient_label": contact["name"],
                    "recipient_target": phone,
                    "rendered_message": rendered,
                    "media_path": media_path,
                    "status": "skipped",
                    "last_error": "Contact opted out",
                }
            else:
                item = {
                    "contact_id": contact["id"] if contact else None,
                    "recipient_label": contact["name"] if contact else phone,
                    "recipient_target": phone,
                    "rendered_message": rendered,
                    "media_path": media_path,
                    "status": "pending",
                }
            return phone, [item]

        if target_type == "contact":
            try:
                cid = int(target_value)
            except ValueError as exc:
                raise ValidationError(f"Invalid contact id '{target_value}'.") from exc
            contact = self.db.get_contact(cid)
            if contact is None:
                raise ValidationError(f"Contact id={cid} not found.")
            vars_map = self._contact_variables(contact, extra_vars)
            rendered = render_template(message_body, vars_map)
            status = "skipped" if (contact["opted_out"] and respect_opt_out) else "pending"
            return str(cid), [
                {
                    "contact_id": cid,
                    "recipient_label": contact["name"],
                    "recipient_target": contact["phone"],
                    "rendered_message": rendered,
                    "media_path": media_path,
                    "status": status,
                    "last_error": "Contact opted out" if status == "skipped" else "",
                }
            ]

        if target_type == "group":
            group = None
            if str(target_value).isdigit():
                group = self.db.get_group(int(target_value))
            if group is None:
                group = self.db.get_group_by_name(str(target_value))
            if group is None:
                raise ValidationError(f"Recipient group '{target_value}' not found.")

            members = group["members"]
            if not members:
                raise ValidationError(f"Recipient group '{group['name']}' has no members.")

            items: list[dict[str, Any]] = []
            for member in members:
                vars_map = self._contact_variables(member, extra_vars)
                rendered = render_template(message_body, vars_map)
                status = "skipped" if (member["opted_out"] and respect_opt_out) else "pending"
                items.append(
                    {
                        "contact_id": member["id"],
                        "recipient_label": member["name"],
                        "recipient_target": member["phone"],
                        "rendered_message": rendered,
                        "media_path": media_path,
                        "status": status,
                        "last_error": "Contact opted out" if status == "skipped" else "",
                    }
                )
            return str(group["id"]), items

        if target_type == "whatsapp_group":
            group_title = str(target_value).strip()
            if not group_title:
                raise ValidationError("WhatsApp group title or invite ID cannot be empty.")
            rendered = render_template(message_body, extra_vars)
            return group_title, [
                {
                    "contact_id": None,
                    "recipient_label": group_title,
                    "recipient_target": group_title,
                    "rendered_message": rendered,
                    "media_path": media_path,
                    "status": "pending",
                }
            ]

        if target_type == "bulk_phones":
            raw_list = self._parse_bulk_phones(target_value)
            if not raw_list:
                raise ValidationError("Bulk phone list cannot be empty.")
            seen: set[str] = set()
            normalized_list: list[str] = []
            for raw_p in raw_list:
                norm = normalize_phone(raw_p, default_region=self.config.default_country_code)
                if norm not in seen:
                    seen.add(norm)
                    normalized_list.append(norm)

            items = []
            for phone in normalized_list:
                contact = self.db.get_contact_by_phone(
                    phone, default_region=self.config.default_country_code
                )
                vars_map = self._contact_variables(contact, extra_vars, fallback_phone=phone)
                rendered = render_template(message_body, vars_map)
                status = (
                    "skipped"
                    if (contact and contact["opted_out"] and respect_opt_out)
                    else "pending"
                )
                items.append(
                    {
                        "contact_id": contact["id"] if contact else None,
                        "recipient_label": contact["name"] if contact else phone,
                        "recipient_target": phone,
                        "rendered_message": rendered,
                        "media_path": media_path,
                        "status": status,
                        "last_error": "Contact opted out" if status == "skipped" else "",
                    }
                )
            return json.dumps(normalized_list), items

        raise ValidationError(f"Unsupported target_type '{target_type}'.")

    @staticmethod
    def _parse_bulk_phones(target_value: Any) -> list[str]:
        if isinstance(target_value, list):
            return [str(x).strip() for x in target_value if str(x).strip()]
        raw = str(target_value).strip()
        if raw.startswith("["):
            parsed = json.loads(raw)
            return [str(x).strip() for x in parsed if str(x).strip()]
        return [part.strip() for part in raw.replace("\n", ",").split(",") if part.strip()]

    @staticmethod
    def _contact_variables(
        contact: dict[str, Any] | None,
        extra_vars: dict[str, Any],
        *,
        fallback_phone: str = "",
    ) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        if contact:
            merged.update(contact.get("metadata") or {})
            merged["name"] = contact["name"]
            merged["phone"] = contact["phone"]
            merged["email"] = contact.get("email", "")
        else:
            merged["name"] = fallback_phone
            merged["phone"] = fallback_phone
            merged["email"] = ""
        merged.update(extra_vars)
        return merged

    def schedule_message(
        self,
        *,
        title: str,
        target_type: str,
        target_value: Any,
        message_body: str = "",
        job_type: str = "message",
        engine: str | None = None,
        template_id: int | None = None,
        template_name: str | None = None,
        media_path: str | Path | None = None,
        scheduled_at: str | datetime | None = None,
        recurrence: str = "none",
        recurrence_end_at: str | datetime | None = None,
        variables: dict[str, Any] | None = None,
        max_retries: int | None = None,
        delay_min_sec: float | None = None,
        delay_max_sec: float | None = None,
        respect_opt_out: bool = True,
    ) -> dict[str, Any]:
        """Validate, materialize recipients, and persist a scheduled or immediate job."""
        chosen_engine = (engine or self.config.default_engine).strip().lower()
        if chosen_engine not in VALID_ENGINES:
            raise ValidationError(
                f"Invalid engine '{chosen_engine}'. Choose from {sorted(VALID_ENGINES)}."
            )
        if target_type not in VALID_TARGET_TYPES:
            raise ValidationError(
                f"Invalid target_type '{target_type}'. Choose from {sorted(VALID_TARGET_TYPES)}."
            )
        if job_type not in VALID_JOB_TYPES:
            raise ValidationError(
                f"Invalid job_type '{job_type}'. Choose from {sorted(VALID_JOB_TYPES)}."
            )

        body, resolved_tpl_id, resolved_media, resolved_media_type = (
            self._resolve_template_and_media(
                message_body=message_body,
                template_id=template_id,
                template_name=template_name,
                media_path=media_path,
            )
        )

        if chosen_engine == "pywhatkit" and resolved_media_type and resolved_media_type != "image":
            raise ValidationError(
                f"PyWhatKit only supports image attachments (got '{resolved_media_type}'). "
                "Select engine='selenium' for documents, videos, or audio."
            )

        extra_vars = dict(variables or {})
        normalized_target, items = self._build_dispatch_items(
            target_type=target_type,
            target_value=target_value,
            message_body=body,
            media_path=resolved_media,
            extra_vars=extra_vars,
            respect_opt_out=respect_opt_out,
        )

        d_min = self.config.min_bulk_delay_sec if delay_min_sec is None else float(delay_min_sec)
        d_max = self.config.max_bulk_delay_sec if delay_max_sec is None else float(delay_max_sec)
        if d_min < 0 or d_max < d_min:
            raise ValidationError("delay_max_sec must be >= delay_min_sec >= 0.")

        job = self.db.create_job(
            title=title,
            job_type=job_type,
            engine=chosen_engine,
            target_type=target_type,
            target_value=normalized_target,
            message_body=body,
            template_id=resolved_tpl_id,
            media_path=resolved_media,
            media_type=resolved_media_type,
            scheduled_at=scheduled_at,
            recurrence=recurrence,
            recurrence_end_at=recurrence_end_at,
            max_retries=self.config.max_retries if max_retries is None else int(max_retries),
            delay_min_sec=d_min,
            delay_max_sec=d_max,
            metadata={"variables": extra_vars, "respect_opt_out": respect_opt_out},
        )
        self.db.add_dispatch_items(job["id"], items)
        return self.db.get_job(job["id"])  # type: ignore[return-value]

    def send_now(self, **kwargs: Any) -> dict[str, Any]:
        """Schedule a job for immediate execution and run it synchronously."""
        kwargs["scheduled_at"] = datetime.now(timezone.utc)
        job = self.schedule_message(**kwargs)
        return self.run_job(job["id"])

    def run_job(
        self, job_id: int, *, stop_event: threading.Event | None = None
    ) -> dict[str, Any]:
        """Execute all due dispatch items for a job with retries and rate-limit delays."""
        job = self.db.get_job(job_id)
        if job is None:
            raise ValidationError(f"Job id={job_id} not found.")
        if job["status"] in {"cancelled", "completed"}:
            return job

        engine: WhatsAppEngine = self.engines.get(job["engine"])
        self.db.update_job(job_id, status="running", last_run_at=utc_now_iso())

        items = self.db.get_dispatch_items(job_id)
        now = datetime.now(timezone.utc)
        is_group_chat = job["target_type"] == "whatsapp_group"

        pending_indices = [
            idx
            for idx, item in enumerate(items)
            if item["status"] == "pending"
            and (
                not item["next_retry_at"]
                or parse_scheduled_datetime(item["next_retry_at"]) <= now
            )
        ]

        for pos, idx in enumerate(pending_indices):
            if stop_event and stop_event.is_set():
                break

            item = items[idx]
            attempts = item["attempts"] + 1
            self.db.update_dispatch_item(item["id"], status="sending", attempts=attempts)

            payload = MessagePayload(
                target=item["recipient_target"],
                message=item["rendered_message"],
                media_path=Path(item["media_path"]) if item["media_path"] else None,
                media_type=job.get("media_type", ""),
                is_group_chat=is_group_chat,
                metadata=job.get("metadata", {}),
            )

            try:
                result = engine.send(payload)
                self.db.update_dispatch_item(
                    item["id"],
                    status="sent",
                    sent_at=utc_now_iso(),
                    engine_used=result.engine,
                    last_error="",
                    next_retry_at="",
                )
                self.db.log_event(
                    "INFO",
                    "dispatch_sent",
                    f"Sent to {item['recipient_label']} ({item['recipient_target']}) via {result.engine}",
                    job_id=job_id,
                    dispatch_item_id=item["id"],
                )
            except PermanentDeliveryError as exc:
                self.db.update_dispatch_item(
                    item["id"],
                    status="failed",
                    last_error=str(exc),
                    engine_used=engine.name,
                )
                self.db.log_event(
                    "ERROR",
                    "dispatch_failed_permanent",
                    f"Permanent failure for {item['recipient_target']}: {exc}",
                    job_id=job_id,
                    dispatch_item_id=item["id"],
                )
            except (DeliveryError, Exception) as exc:
                err_msg = str(exc)
                if attempts < job["max_retries"]:
                    backoff = self.config.retry_backoff_sec * (2 ** (attempts - 1))
                    next_retry = (
                        datetime.now(timezone.utc) + timedelta(seconds=backoff)
                    ).isoformat()
                    self.db.update_dispatch_item(
                        item["id"],
                        status="pending",
                        last_error=err_msg,
                        next_retry_at=next_retry,
                        engine_used=engine.name,
                    )
                    self.db.log_event(
                        "WARNING",
                        "dispatch_retry_scheduled",
                        f"Attempt {attempts}/{job['max_retries']} failed for {item['recipient_target']}; retry at {next_retry}: {err_msg}",
                        job_id=job_id,
                        dispatch_item_id=item["id"],
                    )
                else:
                    self.db.update_dispatch_item(
                        item["id"],
                        status="failed",
                        last_error=err_msg,
                        engine_used=engine.name,
                    )
                    self.db.log_event(
                        "ERROR",
                        "dispatch_failed_exhausted",
                        f"Exhausted {attempts} attempts for {item['recipient_target']}: {err_msg}",
                        job_id=job_id,
                        dispatch_item_id=item["id"],
                    )

            # Anti-rate-limit delay between recipients in bulk/group sends
            if pos < len(pending_indices) - 1 and job["delay_max_sec"] > 0:
                delay = random.uniform(job["delay_min_sec"], job["delay_max_sec"])
                if delay > 0:
                    if stop_event:
                        stop_event.wait(delay)
                    else:
                        time.sleep(delay)

        return self._finalize_job_state(job)

    def _finalize_job_state(self, job: dict[str, Any]) -> dict[str, Any]:
        job_id = job["id"]
        summary = self.db.get_job_dispatch_summary(job_id)

        if summary["pending"] > 0 or summary["sending"] > 0:
            self.db.update_job(job_id, status="running")
            return self.db.get_job(job_id)  # type: ignore[return-value]

        if summary["failed"] == 0:
            final_status = "completed"
        elif summary["sent"] > 0:
            final_status = "partial_failure"
        else:
            final_status = "failed"

        self.db.update_job(job_id, status=final_status)
        self.db.log_event(
            "INFO" if final_status == "completed" else "WARNING",
            "job_finished",
            f"Job #{job_id} finished with status '{final_status}' (sent={summary['sent']}, failed={summary['failed']}, skipped={summary['skipped']})",
            job_id=job_id,
        )

        if job["recurrence"] != "none":
            self._schedule_next_recurrence(job)

        return self.db.get_job(job_id)  # type: ignore[return-value]

    def _schedule_next_recurrence(self, job: dict[str, Any]) -> dict[str, Any] | None:
        current_dt = parse_scheduled_datetime(job["scheduled_at"])
        next_dt = compute_next_occurrence(current_dt, job["recurrence"])
        if job["recurrence_end_at"]:
            end_dt = parse_scheduled_datetime(job["recurrence_end_at"])
            if next_dt > end_dt:
                self.db.log_event(
                    "INFO",
                    "recurrence_ended",
                    f"Recurring series for job #{job['id']} reached end boundary {job['recurrence_end_at']}.",
                    job_id=job["id"],
                )
                return None

        meta = job.get("metadata") or {}
        next_job = self.schedule_message(
            title=job["title"],
            target_type=job["target_type"],
            target_value=job["target_value"],
            message_body=job["message_body"],
            job_type=job["job_type"],
            engine=job["engine"],
            template_id=job["template_id"],
            media_path=job["media_path"] or None,
            scheduled_at=next_dt,
            recurrence=job["recurrence"],
            recurrence_end_at=job["recurrence_end_at"] or None,
            variables=meta.get("variables"),
            max_retries=job["max_retries"],
            delay_min_sec=job["delay_min_sec"],
            delay_max_sec=job["delay_max_sec"],
            respect_opt_out=meta.get("respect_opt_out", True),
        )
        self.db.log_event(
            "INFO",
            "job_recurred",
            f"Scheduled next occurrence #{next_job['id']} at {next_dt.isoformat()}",
            job_id=next_job["id"],
        )
        return next_job

    def process_due_jobs(
        self, *, as_of: datetime | None = None, stop_event: threading.Event | None = None
    ) -> list[dict[str, Any]]:
        """Run all jobs whose scheduled_at <= as_of."""
        due_jobs = self.db.get_due_jobs(as_of=as_of)
        results: list[dict[str, Any]] = []
        for job in due_jobs:
            if stop_event and stop_event.is_set():
                break
            results.append(self.run_job(job["id"], stop_event=stop_event))
        return results


class SchedulerWorker:
    """Background daemon polling due scheduled jobs and reminders."""

    def __init__(self, service: MessengerService, poll_interval_sec: float | None = None) -> None:
        self.service = service
        self.poll_interval_sec = (
            service.config.scheduler_poll_sec
            if poll_interval_sec is None
            else float(poll_interval_sec)
        )
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.last_tick_at: str = ""
        self.last_error: str = ""

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        with self._lock:
            if self.is_running():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop, name="whatsapp-scheduler", daemon=True
            )
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            self._stop_event.set()
            thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=timeout)

    def run_once(self) -> list[dict[str, Any]]:
        self.last_tick_at = utc_now_iso()
        return self.service.process_due_jobs(stop_event=self._stop_event)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.run_once()
                self.last_error = ""
            except Exception as exc:
                self.last_error = str(exc)
                logger.exception("Scheduler tick error: %s", exc)
            self._stop_event.wait(self.poll_interval_sec)
