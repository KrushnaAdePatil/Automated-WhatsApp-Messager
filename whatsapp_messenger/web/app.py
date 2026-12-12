"""Flask web dashboard and REST API for Automated WhatsApp Messenger."""

from __future__ import annotations

import atexit
import time
from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, render_template, request, send_from_directory
from werkzeug.utils import secure_filename

from ..analytics import build_analytics_report, seed_demo_data
from ..config import AppConfig
from ..scheduler import MessengerService, SchedulerWorker
from ..validators import ValidationError, inspect_phone_number
from ..workflows import (
    export_dispatch_report_csv,
    import_contacts_csv,
    seed_business_templates,
)


def create_app(
    config: AppConfig | None = None,
    *,
    service: MessengerService | None = None,
    start_scheduler: bool = True,
) -> Flask:
    cfg = config or AppConfig()
    svc = service or MessengerService(cfg)
    seed_business_templates(svc.db)
    worker = SchedulerWorker(svc)

    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB upload cap
    app.extensions["messenger_service"] = svc
    app.extensions["scheduler_worker"] = worker

    if start_scheduler:
        worker.start()

        def _cleanup() -> None:
            worker.stop(timeout=2.0)
            svc.close()

        atexit.register(_cleanup)

    @app.errorhandler(ValidationError)
    def handle_validation_error(err: ValidationError) -> tuple[Response, int]:
        return jsonify({"error": str(err)}), 400

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/api/health")
    def api_health() -> Response:
        return jsonify(
            {
                "status": "ok",
                "scheduler_running": worker.is_running(),
                "last_tick_at": worker.last_tick_at,
                "last_error": worker.last_error,
                "default_country_code": svc.config.default_country_code,
                "metrics": svc.db.get_metrics(),
            }
        )

    @app.get("/api/phone/check")
    def api_phone_check() -> Response:
        raw_phone = request.args.get("phone", "")
        region_override = request.args.get("region") or svc.config.default_country_code
        if "," in raw_phone:
            parts = [p.strip() for p in raw_phone.split(",") if p.strip()]
            results = [inspect_phone_number(p, default_region=region_override) for p in parts]
            return jsonify(
                {
                    "bulk": True,
                    "default_region": region_override,
                    "total": len(results),
                    "valid_count": sum(1 for r in results if r["valid"]),
                    "results": results,
                }
            )
        return jsonify(inspect_phone_number(raw_phone, default_region=region_override))

    @app.post("/api/scheduler/toggle")
    def api_scheduler_toggle() -> Response:
        data = request.get_json(silent=True) or {}
        action = data.get("action", "toggle")
        if action == "start" or (action == "toggle" and not worker.is_running()):
            worker.start()
        elif action == "stop" or (action == "toggle" and worker.is_running()):
            worker.stop()
        return jsonify({"scheduler_running": worker.is_running()})

    @app.post("/api/scheduler/run-due")
    def api_scheduler_run_due() -> Response:
        jobs = worker.run_once()
        return jsonify({"processed_count": len(jobs), "jobs": jobs})

    # --- Contacts ---
    @app.get("/api/contacts")
    def api_list_contacts() -> Response:
        search = request.args.get("search", "")
        return jsonify(svc.db.list_contacts(search=search))

    @app.post("/api/contacts")
    def api_upsert_contact() -> tuple[Response, int]:
        data = request.get_json(force=True) or {}
        tags = data.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in tags.split(",") if t.strip()]
        contact = svc.db.upsert_contact(
            name=data.get("name", ""),
            phone=data.get("phone", ""),
            email=data.get("email", ""),
            tags=tags,
            metadata=data.get("metadata") or {},
            opted_out=bool(data.get("opted_out", False)),
            default_region=svc.config.default_country_code,
        )
        return jsonify(contact), 201

    @app.post("/api/contacts/<int:contact_id>/opt-out")
    def api_contact_opt_out(contact_id: int) -> tuple[Response, int]:
        data = request.get_json(silent=True) or {}
        opted_out = bool(data.get("opted_out", True))
        updated = svc.db.set_contact_opt_out(contact_id, opted_out)
        if not updated:
            return jsonify({"error": "Contact not found"}), 404
        return jsonify(updated), 200

    @app.delete("/api/contacts/<int:contact_id>")
    def api_delete_contact(contact_id: int) -> tuple[Response, int]:
        if not svc.db.delete_contact(contact_id):
            return jsonify({"error": "Contact not found"}), 404
        return jsonify({"deleted": True}), 200

    @app.post("/api/contacts/import-csv")
    def api_import_csv() -> tuple[Response, int]:
        if "file" not in request.files:
            raise ValidationError("No CSV file uploaded under 'file'.")
        uploaded = request.files["file"]
        if not uploaded.filename:
            raise ValidationError("Empty filename.")
        safe_name = f"{int(time.time())}_{secure_filename(uploaded.filename)}"
        dest = svc.config.media_dir / safe_name  # type: ignore[operator]
        uploaded.save(dest)
        group_name = request.form.get("group_name") or None
        result = import_contacts_csv(svc, dest, group_name=group_name)
        return jsonify(result), 200

    # --- Groups ---
    @app.get("/api/groups")
    def api_list_groups() -> Response:
        return jsonify(svc.db.list_groups())

    @app.post("/api/groups")
    def api_create_group() -> tuple[Response, int]:
        data = request.get_json(force=True) or {}
        group = svc.db.create_group(
            name=data.get("name", ""),
            description=data.get("description", ""),
            whatsapp_group_name=data.get("whatsapp_group_name", ""),
        )
        for cid in data.get("member_ids") or []:
            svc.db.add_contact_to_group(group["id"], int(cid))
        return jsonify(svc.db.get_group(group["id"])), 201

    @app.get("/api/groups/<int:group_id>")
    def api_get_group(group_id: int) -> tuple[Response, int]:
        group = svc.db.get_group(group_id)
        if not group:
            return jsonify({"error": "Group not found"}), 404
        return jsonify(group), 200

    @app.post("/api/groups/<int:group_id>/members")
    def api_add_group_member(group_id: int) -> tuple[Response, int]:
        data = request.get_json(force=True) or {}
        cid = int(data["contact_id"])
        svc.db.add_contact_to_group(group_id, cid)
        return jsonify(svc.db.get_group(group_id)), 200

    @app.delete("/api/groups/<int:group_id>/members/<int:contact_id>")
    def api_remove_group_member(group_id: int, contact_id: int) -> tuple[Response, int]:
        svc.db.remove_contact_from_group(group_id, contact_id)
        return jsonify(svc.db.get_group(group_id)), 200

    @app.delete("/api/groups/<int:group_id>")
    def api_delete_group(group_id: int) -> tuple[Response, int]:
        if not svc.db.delete_group(group_id):
            return jsonify({"error": "Group not found"}), 404
        return jsonify({"deleted": True}), 200

    # --- Templates ---
    @app.get("/api/templates")
    def api_list_templates() -> Response:
        return jsonify(svc.db.list_templates())

    @app.post("/api/templates")
    def api_upsert_template() -> tuple[Response, int]:
        data = request.get_json(force=True) or {}
        tpl = svc.db.upsert_template(
            name=data.get("name", ""),
            body=data.get("body", ""),
            category=data.get("category", "general"),
            default_media_path=data.get("default_media_path", ""),
        )
        return jsonify(tpl), 201

    @app.post("/api/templates/seed")
    def api_seed_templates() -> Response:
        return jsonify(seed_business_templates(svc.db))

    @app.delete("/api/templates/<int:template_id>")
    def api_delete_template(template_id: int) -> tuple[Response, int]:
        if not svc.db.delete_template(template_id):
            return jsonify({"error": "Template not found"}), 404
        return jsonify({"deleted": True}), 200

    # --- Media upload ---
    @app.post("/api/media/upload")
    def api_upload_media() -> tuple[Response, int]:
        if "file" not in request.files:
            raise ValidationError("No file provided under 'file'.")
        uploaded = request.files["file"]
        if not uploaded.filename:
            raise ValidationError("Uploaded file has an empty filename.")
        safe_name = f"{int(time.time())}_{secure_filename(uploaded.filename)}"
        dest = Path(svc.config.media_dir) / safe_name  # type: ignore[arg-type]
        uploaded.save(dest)
        return jsonify({"path": str(dest.resolve()), "filename": safe_name}), 201

    # --- Jobs & Dispatches ---
    @app.get("/api/jobs")
    def api_list_jobs() -> Response:
        status = request.args.get("status") or None
        return jsonify(svc.db.list_jobs(status=status))

    @app.get("/api/jobs/<int:job_id>")
    def api_get_job(job_id: int) -> tuple[Response, int]:
        job = svc.db.get_job(job_id)
        if not job:
            return jsonify({"error": "Job not found"}), 404
        job["items"] = svc.db.get_dispatch_items(job_id)
        return jsonify(job), 200

    @app.post("/api/jobs")
    def api_create_job() -> tuple[Response, int]:
        data: dict[str, Any] = request.get_json(force=True) or {}
        send_immediately = bool(data.get("send_now", False))
        kwargs: dict[str, Any] = {
            "title": data.get("title") or "WhatsApp Dispatch",
            "target_type": data.get("target_type", "phone"),
            "target_value": data.get("target_value", ""),
            "message_body": data.get("message_body", ""),
            "job_type": data.get("job_type", "message"),
            "engine": data.get("engine") or svc.config.default_engine,
            "template_id": data.get("template_id") or None,
            "media_path": data.get("media_path") or None,
            "scheduled_at": data.get("scheduled_at") or None,
            "recurrence": data.get("recurrence", "none"),
            "recurrence_end_at": data.get("recurrence_end_at") or None,
            "variables": data.get("variables") or {},
            "respect_opt_out": bool(data.get("respect_opt_out", True)),
        }
        if data.get("delay_min_sec") is not None:
            kwargs["delay_min_sec"] = float(data["delay_min_sec"])
        if data.get("delay_max_sec") is not None:
            kwargs["delay_max_sec"] = float(data["delay_max_sec"])

        if send_immediately:
            job = svc.send_now(**kwargs)
        else:
            job = svc.schedule_message(**kwargs)
        return jsonify(job), 201

    @app.post("/api/jobs/<int:job_id>/run")
    def api_run_job(job_id: int) -> Response:
        return jsonify(svc.run_job(job_id))

    @app.post("/api/jobs/<int:job_id>/cancel")
    def api_cancel_job(job_id: int) -> tuple[Response, int]:
        ok = svc.db.cancel_job(job_id)
        return jsonify({"cancelled": ok}), (200 if ok else 400)

    @app.get("/api/jobs/<int:job_id>/export")
    def api_export_job(job_id: int) -> Response:
        out_path = Path(svc.config.log_dir) / f"job_{job_id}_report.csv"  # type: ignore[arg-type]
        export_dispatch_report_csv(svc.db, job_id, out_path)
        return Response(
            out_path.read_text(encoding="utf-8"),
            mimetype="text/csv",
            headers={
                "Content-Disposition": f"attachment; filename=job_{job_id}_report.csv"
            },
        )

    @app.get("/api/logs")
    def api_logs() -> Response:
        limit = int(request.args.get("limit", 100))
        return jsonify(svc.db.list_logs(limit=limit))

    @app.get("/api/analytics")
    def api_analytics() -> Response:
        days = int(request.args.get("days", 14))
        return jsonify(build_analytics_report(svc.db, days=days))

    @app.post("/api/demo/seed")
    def api_demo_seed() -> Response:
        return jsonify(seed_demo_data(svc))

    @app.get("/api/media/<path:filename>")
    def api_serve_media(filename: str) -> Response:
        return send_from_directory(str(svc.config.media_dir), filename)

    @app.get("/api/chats")
    def api_chats() -> Response:
        """Build WhatsApp-style conversation threads for contacts, groups, and ad-hoc targets."""
        contacts = svc.db.list_contacts()
        groups = svc.db.list_groups()
        jobs = svc.db.list_jobs(limit=500)

        threads: dict[str, dict[str, Any]] = {}

        for c in contacts:
            key = f"phone:{c['phone']}"
            threads[key] = {
                "id": key,
                "kind": "contact",
                "target_type": "contact",
                "target_value": str(c["id"]),
                "title": c["name"],
                "subtitle": c["phone"],
                "opted_out": c["opted_out"],
                "tags": c["tags"],
                "messages": [],
            }

        for g in groups:
            key = f"group:{g['id']}"
            threads[key] = {
                "id": key,
                "kind": "group",
                "target_type": "group",
                "target_value": str(g["id"]),
                "title": g["name"],
                "subtitle": f"Bulk Group • {g['member_count']} members",
                "opted_out": False,
                "tags": [],
                "messages": [],
            }

        for job in reversed(jobs):
            items = svc.db.get_dispatch_items(job["id"])
            media_name = Path(job["media_path"]).name if job.get("media_path") else ""
            base_msg = {
                "job_id": job["id"],
                "job_title": job["title"],
                "job_type": job["job_type"],
                "engine": job["engine"],
                "recurrence": job["recurrence"],
                "scheduled_at": job["scheduled_at"],
                "media_name": media_name,
                "media_type": job.get("media_type", ""),
            }

            if job["target_type"] == "group":
                key = f"group:{job['target_value']}"
                if key in threads:
                    summary = job.get("dispatch_summary", {})
                    threads[key]["messages"].append(
                        {
                            **base_msg,
                            "id": f"job-{job['id']}",
                            "text": job["message_body"],
                            "status": _job_bubble_status(job["status"]),
                            "timestamp": job["last_run_at"] or job["scheduled_at"],
                            "summary": summary,
                        }
                    )
                continue

            if job["target_type"] == "whatsapp_group":
                key = f"wa_group:{job['target_value']}"
                if key not in threads:
                    threads[key] = {
                        "id": key,
                        "kind": "whatsapp_group",
                        "target_type": "whatsapp_group",
                        "target_value": job["target_value"],
                        "title": job["target_value"],
                        "subtitle": "WhatsApp Group Chat",
                        "opted_out": False,
                        "tags": [],
                        "messages": [],
                    }
                it = items[0] if items else {}
                threads[key]["messages"].append(
                    {
                        **base_msg,
                        "id": f"item-{it.get('id', job['id'])}",
                        "text": it.get("rendered_message") or job["message_body"],
                        "status": it.get("status", _job_bubble_status(job["status"])),
                        "timestamp": it.get("sent_at") or job["scheduled_at"],
                        "error": it.get("last_error", ""),
                    }
                )
                continue

            for it in items:
                key = f"phone:{it['recipient_target']}"
                if key not in threads:
                    threads[key] = {
                        "id": key,
                        "kind": "phone",
                        "target_type": "phone",
                        "target_value": it["recipient_target"],
                        "title": it["recipient_label"],
                        "subtitle": it["recipient_target"],
                        "opted_out": False,
                        "tags": [],
                        "messages": [],
                    }
                threads[key]["messages"].append(
                    {
                        **base_msg,
                        "id": f"item-{it['id']}",
                        "text": it["rendered_message"],
                        "status": it["status"],
                        "timestamp": it.get("sent_at") or job["scheduled_at"],
                        "error": it.get("last_error", ""),
                    }
                )

        ordered = sorted(
            threads.values(),
            key=lambda t: (
                t["messages"][-1]["timestamp"] if t["messages"] else "",
                t["title"].lower(),
            ),
            reverse=True,
        )
        return jsonify(ordered)

    return app


def _job_bubble_status(job_status: str) -> str:
    if job_status == "completed":
        return "sent"
    if job_status in {"failed", "partial_failure"}:
        return "failed"
    if job_status == "cancelled":
        return "cancelled"
    return "pending"
