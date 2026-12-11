"""SQLite persistence layer for contacts, groups, templates, scheduled jobs, and dispatch logs."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .validators import (
    ValidationError,
    normalize_phone,
    parse_scheduled_datetime,
    utc_now_iso,
    validate_recurrence,
)


class Database:
    """Thread-safe SQLite repository for the Automated WhatsApp Messenger."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                phone TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '[]',
                metadata TEXT NOT NULL DEFAULT '{}',
                opted_out INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL DEFAULT '',
                whatsapp_group_name TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS group_members (
                group_id INTEGER NOT NULL REFERENCES groups(id) ON DELETE CASCADE,
                contact_id INTEGER NOT NULL REFERENCES contacts(id) ON DELETE CASCADE,
                added_at TEXT NOT NULL,
                PRIMARY KEY (group_id, contact_id)
            );

            CREATE TABLE IF NOT EXISTS templates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL DEFAULT 'general',
                body TEXT NOT NULL,
                default_media_path TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                job_type TEXT NOT NULL DEFAULT 'message',
                engine TEXT NOT NULL DEFAULT 'selenium',
                target_type TEXT NOT NULL,
                target_value TEXT NOT NULL,
                message_body TEXT NOT NULL DEFAULT '',
                template_id INTEGER REFERENCES templates(id) ON DELETE SET NULL,
                media_path TEXT NOT NULL DEFAULT '',
                media_type TEXT NOT NULL DEFAULT '',
                scheduled_at TEXT NOT NULL,
                recurrence TEXT NOT NULL DEFAULT 'none',
                recurrence_end_at TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'scheduled',
                max_retries INTEGER NOT NULL DEFAULT 3,
                delay_min_sec REAL NOT NULL DEFAULT 4.0,
                delay_max_sec REAL NOT NULL DEFAULT 9.0,
                metadata TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                last_run_at TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS dispatch_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                contact_id INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
                recipient_label TEXT NOT NULL,
                recipient_target TEXT NOT NULL,
                rendered_message TEXT NOT NULL,
                media_path TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                next_retry_at TEXT NOT NULL DEFAULT '',
                last_error TEXT NOT NULL DEFAULT '',
                sent_at TEXT NOT NULL DEFAULT '',
                engine_used TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS activity_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                level TEXT NOT NULL,
                job_id INTEGER,
                dispatch_item_id INTEGER,
                event TEXT NOT NULL,
                details TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_jobs_status_sched ON jobs(status, scheduled_at);
            CREATE INDEX IF NOT EXISTS idx_dispatch_job_status ON dispatch_items(job_id, status);
            CREATE INDEX IF NOT EXISTS idx_activity_created ON activity_logs(created_at DESC);
            """
        )
        self._conn.commit()

    @staticmethod
    def _row_to_contact(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        d["tags"] = json.loads(d["tags"] or "[]")
        d["metadata"] = json.loads(d["metadata"] or "{}")
        d["opted_out"] = bool(d["opted_out"])
        return d

    @staticmethod
    def _row_to_job(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        d["metadata"] = json.loads(d["metadata"] or "{}")
        return d

    # ------------------------------------------------------------------
    # Contacts
    # ------------------------------------------------------------------

    def upsert_contact(
        self,
        name: str,
        phone: str,
        *,
        email: str = "",
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        opted_out: bool = False,
        default_region: str = "US",
    ) -> dict[str, Any]:
        if not name or not name.strip():
            raise ValidationError("Contact name cannot be empty.")
        normalized_phone = normalize_phone(phone, default_region=default_region)
        now = utc_now_iso()
        tags_json = json.dumps(tags or [])
        meta_json = json.dumps(metadata or {})

        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM contacts WHERE phone = ?", (normalized_phone,)
            ).fetchone()
            if existing:
                self._conn.execute(
                    """
                    UPDATE contacts
                    SET name = ?, email = ?, tags = ?, metadata = ?, opted_out = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        name.strip(),
                        email.strip(),
                        tags_json,
                        meta_json,
                        int(opted_out),
                        now,
                        existing["id"],
                    ),
                )
                contact_id = existing["id"]
            else:
                cur = self._conn.execute(
                    """
                    INSERT INTO contacts (name, phone, email, tags, metadata, opted_out, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        name.strip(),
                        normalized_phone,
                        email.strip(),
                        tags_json,
                        meta_json,
                        int(opted_out),
                        now,
                        now,
                    ),
                )
                contact_id = cur.lastrowid
            self._conn.commit()
            return self.get_contact(contact_id)  # type: ignore[return-value]

    def get_contact(self, contact_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM contacts WHERE id = ?", (contact_id,)
            ).fetchone()
            return self._row_to_contact(row)

    def get_contact_by_phone(
        self, phone: str, default_region: str = "US"
    ) -> dict[str, Any] | None:
        normalized = normalize_phone(phone, default_region=default_region)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM contacts WHERE phone = ?", (normalized,)
            ).fetchone()
            return self._row_to_contact(row)

    def list_contacts(self, search: str = "", include_opted_out: bool = True) -> list[dict[str, Any]]:
        with self._lock:
            query = "SELECT * FROM contacts WHERE 1=1"
            params: list[Any] = []
            if not include_opted_out:
                query += " AND opted_out = 0"
            if search.strip():
                like = f"%{search.strip()}%"
                query += " AND (name LIKE ? OR phone LIKE ? OR tags LIKE ?)"
                params.extend([like, like, like])
            query += " ORDER BY name COLLATE NOCASE ASC"
            rows = self._conn.execute(query, params).fetchall()
            return [self._row_to_contact(r) for r in rows if r is not None]

    def set_contact_opt_out(self, contact_id: int, opted_out: bool) -> dict[str, Any] | None:
        with self._lock:
            self._conn.execute(
                "UPDATE contacts SET opted_out = ?, updated_at = ? WHERE id = ?",
                (int(opted_out), utc_now_iso(), contact_id),
            )
            self._conn.commit()
            return self.get_contact(contact_id)

    def delete_contact(self, contact_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM contacts WHERE id = ?", (contact_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Groups
    # ------------------------------------------------------------------

    def create_group(
        self,
        name: str,
        *,
        description: str = "",
        whatsapp_group_name: str = "",
    ) -> dict[str, Any]:
        if not name or not name.strip():
            raise ValidationError("Group name cannot be empty.")
        now = utc_now_iso()
        with self._lock:
            try:
                cur = self._conn.execute(
                    """
                    INSERT INTO groups (name, description, whatsapp_group_name, created_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (name.strip(), description.strip(), whatsapp_group_name.strip(), now),
                )
                self._conn.commit()
                return self.get_group(cur.lastrowid)  # type: ignore[return-value]
            except sqlite3.IntegrityError as exc:
                raise ValidationError(f"Group '{name}' already exists.") from exc

    def get_group(self, group_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM groups WHERE id = ?", (group_id,)).fetchone()
            if row is None:
                return None
            d = dict(row)
            d["members"] = self.get_group_members(group_id)
            d["member_count"] = len(d["members"])
            return d

    def get_group_by_name(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id FROM groups WHERE LOWER(name) = LOWER(?)", (name.strip(),)
            ).fetchone()
            return self.get_group(row["id"]) if row else None

    def list_groups(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT g.*, COUNT(gm.contact_id) AS member_count
                FROM groups g
                LEFT JOIN group_members gm ON g.id = gm.group_id
                GROUP BY g.id
                ORDER BY g.name COLLATE NOCASE ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def add_contact_to_group(self, group_id: int, contact_id: int) -> None:
        with self._lock:
            if not self.get_group(group_id):
                raise ValidationError(f"Group id={group_id} not found.")
            if not self.get_contact(contact_id):
                raise ValidationError(f"Contact id={contact_id} not found.")
            self._conn.execute(
                """
                INSERT OR IGNORE INTO group_members (group_id, contact_id, added_at)
                VALUES (?, ?, ?)
                """,
                (group_id, contact_id, utc_now_iso()),
            )
            self._conn.commit()

    def remove_contact_from_group(self, group_id: int, contact_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM group_members WHERE group_id = ? AND contact_id = ?",
                (group_id, contact_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def get_group_members(self, group_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT c.* FROM contacts c
                JOIN group_members gm ON gm.contact_id = c.id
                WHERE gm.group_id = ?
                ORDER BY c.name COLLATE NOCASE ASC
                """,
                (group_id,),
            ).fetchall()
            return [self._row_to_contact(r) for r in rows if r is not None]

    def delete_group(self, group_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM groups WHERE id = ?", (group_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Templates
    # ------------------------------------------------------------------

    def upsert_template(
        self,
        name: str,
        body: str,
        *,
        category: str = "general",
        default_media_path: str = "",
    ) -> dict[str, Any]:
        if not name or not name.strip():
            raise ValidationError("Template name cannot be empty.")
        if not body or not body.strip():
            raise ValidationError("Template body cannot be empty.")
        now = utc_now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT id FROM templates WHERE LOWER(name) = LOWER(?)", (name.strip(),)
            ).fetchone()
            if existing:
                self._conn.execute(
                    """
                    UPDATE templates
                    SET name = ?, category = ?, body = ?, default_media_path = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        name.strip(),
                        category.strip(),
                        body,
                        default_media_path.strip(),
                        now,
                        existing["id"],
                    ),
                )
                tpl_id = existing["id"]
            else:
                cur = self._conn.execute(
                    """
                    INSERT INTO templates (name, category, body, default_media_path, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        name.strip(),
                        category.strip(),
                        body,
                        default_media_path.strip(),
                        now,
                        now,
                    ),
                )
                tpl_id = cur.lastrowid
            self._conn.commit()
            return self.get_template(tpl_id)  # type: ignore[return-value]

    def get_template(self, template_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM templates WHERE id = ?", (template_id,)
            ).fetchone()
            return dict(row) if row else None

    def get_template_by_name(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM templates WHERE LOWER(name) = LOWER(?)", (name.strip(),)
            ).fetchone()
            return dict(row) if row else None

    def list_templates(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM templates ORDER BY category ASC, name COLLATE NOCASE ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_template(self, template_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM templates WHERE id = ?", (template_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ------------------------------------------------------------------
    # Scheduled Jobs & Dispatch Items
    # ------------------------------------------------------------------

    def create_job(
        self,
        *,
        title: str,
        target_type: str,
        target_value: str,
        message_body: str = "",
        job_type: str = "message",
        engine: str = "selenium",
        template_id: int | None = None,
        media_path: str = "",
        media_type: str = "",
        scheduled_at: str | datetime | None = None,
        recurrence: str = "none",
        recurrence_end_at: str | datetime | None = None,
        max_retries: int = 3,
        delay_min_sec: float = 4.0,
        delay_max_sec: float = 9.0,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not title or not title.strip():
            raise ValidationError("Job title cannot be empty.")
        if not message_body and not media_path and not template_id:
            raise ValidationError("Provide either a message body, template, or media attachment.")

        sched_utc = parse_scheduled_datetime(scheduled_at).isoformat()
        rec_rule = validate_recurrence(recurrence)
        rec_end = (
            parse_scheduled_datetime(recurrence_end_at).isoformat()
            if recurrence_end_at
            else ""
        )
        now = utc_now_iso()

        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO jobs (
                    title, job_type, engine, target_type, target_value,
                    message_body, template_id, media_path, media_type,
                    scheduled_at, recurrence, recurrence_end_at, status,
                    max_retries, delay_min_sec, delay_max_sec, metadata,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'scheduled', ?, ?, ?, ?, ?, ?)
                """,
                (
                    title.strip(),
                    job_type,
                    engine,
                    target_type,
                    target_value,
                    message_body,
                    template_id,
                    media_path,
                    media_type,
                    sched_utc,
                    rec_rule,
                    rec_end,
                    max_retries,
                    delay_min_sec,
                    delay_max_sec,
                    json.dumps(metadata or {}),
                    now,
                    now,
                ),
            )
            job_id = cur.lastrowid
            self._conn.commit()
            self.log_event("INFO", "job_created", f"Scheduled job #{job_id}: {title}", job_id=job_id)
            return self.get_job(job_id)  # type: ignore[return-value]

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            job = self._row_to_job(row)
            if job is None:
                return None
            job["dispatch_summary"] = self.get_job_dispatch_summary(job_id)
            return job

    def list_jobs(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            query = "SELECT * FROM jobs"
            params: list[Any] = []
            if status:
                query += " WHERE status = ?"
                params.append(status)
            query += " ORDER BY scheduled_at DESC, id DESC LIMIT ?"
            params.append(limit)
            rows = self._conn.execute(query, params).fetchall()
            jobs = []
            for r in rows:
                j = self._row_to_job(r)
                if j is not None:
                    j["dispatch_summary"] = self.get_job_dispatch_summary(j["id"])
                    jobs.append(j)
            return jobs

    def get_due_jobs(self, as_of: datetime | None = None) -> list[dict[str, Any]]:
        now_iso = (as_of or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM jobs
                WHERE status IN ('scheduled', 'running')
                  AND scheduled_at <= ?
                ORDER BY scheduled_at ASC, id ASC
                """,
                (now_iso,),
            ).fetchall()
            return [j for r in rows if (j := self._row_to_job(r)) is not None]

    def update_job(self, job_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "status",
            "scheduled_at",
            "last_run_at",
            "message_body",
            "title",
            "recurrence",
            "recurrence_end_at",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_job(job_id)
        updates["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [job_id]
        with self._lock:
            self._conn.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", values)
            self._conn.commit()
            return self.get_job(job_id)

    def cancel_job(self, job_id: int) -> bool:
        with self._lock:
            job = self.get_job(job_id)
            if not job or job["status"] in {"completed", "cancelled"}:
                return False
            now = utc_now_iso()
            self._conn.execute(
                "UPDATE jobs SET status = 'cancelled', updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            self._conn.execute(
                """
                UPDATE dispatch_items
                SET status = 'cancelled', updated_at = ?
                WHERE job_id = ? AND status IN ('pending', 'sending')
                """,
                (now, job_id),
            )
            self._conn.commit()
            self.log_event("WARNING", "job_cancelled", f"Cancelled job #{job_id}", job_id=job_id)
            return True

    def add_dispatch_items(self, job_id: int, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        now = utc_now_iso()
        with self._lock:
            for item in items:
                self._conn.execute(
                    """
                    INSERT INTO dispatch_items (
                        job_id, contact_id, recipient_label, recipient_target,
                        rendered_message, media_path, status, last_error,
                        created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        item.get("contact_id"),
                        item["recipient_label"],
                        item["recipient_target"],
                        item.get("rendered_message", ""),
                        item.get("media_path", ""),
                        item.get("status", "pending"),
                        item.get("last_error", ""),
                        now,
                        now,
                    ),
                )
            self._conn.commit()
            return self.get_dispatch_items(job_id)

    def get_dispatch_items(self, job_id: int) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM dispatch_items WHERE job_id = ? ORDER BY id ASC",
                (job_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def update_dispatch_item(self, item_id: int, **fields: Any) -> None:
        allowed = {
            "status",
            "attempts",
            "next_retry_at",
            "last_error",
            "sent_at",
            "engine_used",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return
        updates["updated_at"] = utc_now_iso()
        assignments = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [item_id]
        with self._lock:
            self._conn.execute(
                f"UPDATE dispatch_items SET {assignments} WHERE id = ?", values
            )
            self._conn.commit()

    def get_job_dispatch_summary(self, job_id: int) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT status, COUNT(*) AS cnt
                FROM dispatch_items
                WHERE job_id = ?
                GROUP BY status
                """,
                (job_id,),
            ).fetchall()
            counts = {
                "total": 0,
                "pending": 0,
                "sending": 0,
                "sent": 0,
                "failed": 0,
                "skipped": 0,
                "cancelled": 0,
            }
            for r in rows:
                st = r["status"]
                cnt = r["cnt"]
                counts[st] = cnt
                counts["total"] += cnt
            return counts

    # ------------------------------------------------------------------
    # Activity Logs & Metrics
    # ------------------------------------------------------------------

    def log_event(
        self,
        level: str,
        event: str,
        details: str = "",
        *,
        job_id: int | None = None,
        dispatch_item_id: int | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO activity_logs (level, job_id, dispatch_item_id, event, details, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (level.upper(), job_id, dispatch_item_id, event, details, utc_now_iso()),
            )
            self._conn.commit()

    def list_logs(self, limit: int = 100, job_id: int | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if job_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM activity_logs WHERE job_id = ? ORDER BY id DESC LIMIT ?",
                    (job_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM activity_logs ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_metrics(self) -> dict[str, Any]:
        with self._lock:
            contacts_count = self._conn.execute("SELECT COUNT(*) FROM contacts").fetchone()[0]
            opted_out_count = self._conn.execute(
                "SELECT COUNT(*) FROM contacts WHERE opted_out = 1"
            ).fetchone()[0]
            groups_count = self._conn.execute("SELECT COUNT(*) FROM groups").fetchone()[0]
            templates_count = self._conn.execute("SELECT COUNT(*) FROM templates").fetchone()[0]

            job_rows = self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status"
            ).fetchall()
            jobs_by_status = {r["status"]: r["cnt"] for r in job_rows}

            item_rows = self._conn.execute(
                "SELECT status, COUNT(*) AS cnt FROM dispatch_items GROUP BY status"
            ).fetchall()
            items_by_status = {r["status"]: r["cnt"] for r in item_rows}

            sent = items_by_status.get("sent", 0)
            failed = items_by_status.get("failed", 0)
            attempted = sent + failed
            delivery_rate = round((sent / attempted) * 100, 1) if attempted else 100.0

            return {
                "contacts": contacts_count,
                "opted_out_contacts": opted_out_count,
                "groups": groups_count,
                "templates": templates_count,
                "jobs_by_status": jobs_by_status,
                "dispatches_by_status": items_by_status,
                "delivery_success_rate_pct": delivery_rate,
                "total_sent": sent,
                "total_failed": failed,
            }
