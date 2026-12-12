"""Pure-Python data analysis and delivery insights for Automated WhatsApp Messenger."""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from .database import Database
from .validators import parse_scheduled_datetime, utc_now_iso


def _safe_rate(numerator: int, denominator: int) -> float:
    return round((numerator / denominator) * 100.0, 1) if denominator > 0 else 0.0


def build_analytics_report(db: Database, *, days: int = 14) -> dict[str, Any]:
    """Compute delivery trends, engine benchmarks, hourly activity, and actionable insights."""
    metrics = db.get_metrics()
    jobs = db.list_jobs(limit=1000)

    all_items: list[dict[str, Any]] = []
    job_by_id: dict[int, dict[str, Any]] = {}
    for job in jobs:
        job_by_id[job["id"]] = job
        all_items.extend(db.get_dispatch_items(job["id"]))

    status_counts = Counter(item["status"] for item in all_items)
    sent_count = status_counts.get("sent", 0)
    failed_count = status_counts.get("failed", 0)
    pending_count = status_counts.get("pending", 0) + status_counts.get("sending", 0)
    skipped_count = status_counts.get("skipped", 0)
    cancelled_count = status_counts.get("cancelled", 0)

    attempted = sent_count + failed_count
    delivery_rate = _safe_rate(sent_count, attempted) if attempted else 100.0

    # Retry recovery: items that succeeded after >1 attempt
    recovered_on_retry = sum(
        1 for it in all_items if it["status"] == "sent" and (it.get("attempts") or 0) > 1
    )
    retried_total = sum(1 for it in all_items if (it.get("attempts") or 0) > 1)
    retry_recovery_rate = _safe_rate(recovered_on_retry, retried_total)

    attempts_list = [it["attempts"] for it in all_items if (it.get("attempts") or 0) > 0]
    avg_attempts = round(statistics.mean(attempts_list), 2) if attempts_list else 0.0

    # Engine performance comparison
    engine_stats_map: dict[str, dict[str, Any]] = {}
    for it in all_items:
        job = job_by_id.get(it["job_id"], {})
        eng = (it.get("engine_used") or job.get("engine") or "unknown").lower()
        bucket = engine_stats_map.setdefault(
            eng,
            {"engine": eng, "sent": 0, "failed": 0, "pending": 0, "skipped": 0, "attempts": []},
        )
        st = it["status"]
        if st == "sent":
            bucket["sent"] += 1
        elif st == "failed":
            bucket["failed"] += 1
        elif st in {"pending", "sending"}:
            bucket["pending"] += 1
        elif st == "skipped":
            bucket["skipped"] += 1
        if (it.get("attempts") or 0) > 0:
            bucket["attempts"].append(it["attempts"])

    engine_comparison: list[dict[str, Any]] = []
    for eng, b in sorted(engine_stats_map.items()):
        eng_attempted = b["sent"] + b["failed"]
        engine_comparison.append(
            {
                "engine": eng,
                "sent": b["sent"],
                "failed": b["failed"],
                "pending": b["pending"],
                "skipped": b["skipped"],
                "success_rate_pct": _safe_rate(b["sent"], eng_attempted) if eng_attempted else 100.0,
                "avg_attempts": round(statistics.mean(b["attempts"]), 2) if b["attempts"] else 0.0,
            }
        )

    # Daily trend for the last N days
    today = datetime.now(timezone.utc).date()
    day_keys = [(today - timedelta(days=offset)).isoformat() for offset in range(days - 1, -1, -1)]
    daily_map: dict[str, dict[str, int]] = {
        k: {"sent": 0, "failed": 0, "pending": 0, "skipped": 0} for k in day_keys
    }

    # Hourly 24h distribution (local time)
    hourly_map: dict[int, dict[str, int]] = {
        h: {"sent": 0, "failed": 0, "total": 0} for h in range(24)
    }

    local_tz = datetime.now().astimezone().tzinfo
    for it in all_items:
        ts_raw = it.get("sent_at") or it.get("updated_at") or it.get("created_at")
        if not ts_raw:
            continue
        dt_utc = parse_scheduled_datetime(ts_raw)
        day_str = dt_utc.date().isoformat()
        if day_str in daily_map:
            if it["status"] == "sent":
                daily_map[day_str]["sent"] += 1
            elif it["status"] == "failed":
                daily_map[day_str]["failed"] += 1
            elif it["status"] == "skipped":
                daily_map[day_str]["skipped"] += 1
            elif it["status"] in {"pending", "sending"}:
                daily_map[day_str]["pending"] += 1

        local_hour = dt_utc.astimezone(local_tz).hour
        if it["status"] in {"sent", "failed"}:
            hourly_map[local_hour]["total"] += 1
            hourly_map[local_hour][it["status"]] += 1

    daily_trend = [
        {
            "date": k,
            "label": k[5:],
            **daily_map[k],
        }
        for k in day_keys
    ]

    hourly_distribution = [
        {
            "hour": h,
            "label": f"{h:02d}:00",
            "sent": hourly_map[h]["sent"],
            "failed": hourly_map[h]["failed"],
            "total": hourly_map[h]["total"],
            "success_rate_pct": _safe_rate(hourly_map[h]["sent"], hourly_map[h]["total"]),
        }
        for h in range(24)
    ]

    # Workflow type & media mix
    job_type_counts = Counter(j["job_type"] for j in jobs)
    media_mix = Counter((j["media_type"] or "text_only") for j in jobs)

    # Top recipient activity
    recipient_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"label": "", "target": "", "sent": 0, "failed": 0, "pending": 0}
    )
    for it in all_items:
        rec = recipient_stats[it["recipient_target"]]
        rec["label"] = it["recipient_label"]
        rec["target"] = it["recipient_target"]
        if it["status"] == "sent":
            rec["sent"] += 1
        elif it["status"] == "failed":
            rec["failed"] += 1
        elif it["status"] in {"pending", "sending"}:
            rec["pending"] += 1

    top_recipients = sorted(
        recipient_stats.values(),
        key=lambda r: (r["sent"] + r["failed"] + r["pending"]),
        reverse=True,
    )[:8]

    # Failure root-cause frequency
    error_counts = Counter(
        it["last_error"].strip()
        for it in all_items
        if it["status"] == "failed" and it.get("last_error")
    )
    top_errors = [
        {"error": err, "count": cnt} for err, cnt in error_counts.most_common(6)
    ]

    # Automated data insights
    insights = _generate_insights(
        total_items=len(all_items),
        sent_count=sent_count,
        failed_count=failed_count,
        skipped_count=skipped_count,
        delivery_rate=delivery_rate,
        recovered_on_retry=recovered_on_retry,
        retried_total=retried_total,
        hourly_distribution=hourly_distribution,
        engine_comparison=engine_comparison,
        top_errors=top_errors,
    )

    return {
        "generated_at": utc_now_iso(),
        "summary": {
            "total_jobs": len(jobs),
            "total_dispatches": len(all_items),
            "sent": sent_count,
            "failed": failed_count,
            "pending": pending_count,
            "skipped": skipped_count,
            "cancelled": cancelled_count,
            "delivery_success_rate_pct": delivery_rate,
            "retry_recovery_rate_pct": retry_recovery_rate,
            "recovered_on_retry": recovered_on_retry,
            "avg_attempts": avg_attempts,
            "contacts": metrics["contacts"],
            "opted_out_contacts": metrics["opted_out_contacts"],
            "groups": metrics["groups"],
            "templates": metrics["templates"],
        },
        "status_breakdown": [
            {"status": "Sent", "count": sent_count, "color": "#00a884"},
            {"status": "Scheduled / Pending", "count": pending_count, "color": "#53bdeb"},
            {"status": "Skipped (Opt-Out)", "count": skipped_count, "color": "#f59e0b"},
            {"status": "Failed", "count": failed_count, "color": "#ef4444"},
        ],
        "engine_comparison": engine_comparison,
        "daily_trend": daily_trend,
        "hourly_distribution": hourly_distribution,
        "job_type_mix": dict(job_type_counts),
        "media_mix": dict(media_mix),
        "top_recipients": top_recipients,
        "top_errors": top_errors,
        "insights": insights,
    }


def _generate_insights(
    *,
    total_items: int,
    sent_count: int,
    failed_count: int,
    skipped_count: int,
    delivery_rate: float,
    recovered_on_retry: int,
    retried_total: int,
    hourly_distribution: list[dict[str, Any]],
    engine_comparison: list[dict[str, Any]],
    top_errors: list[dict[str, Any]],
) -> list[str]:
    if total_items == 0:
        return [
            "No message dispatches recorded yet. Send a message, schedule a reminder, or click 'Load Sample Data' to explore analytics."
        ]

    insights: list[str] = [
        f"Overall delivery reliability is {delivery_rate}% across {sent_count + failed_count} completed dispatch attempts ({sent_count} delivered, {failed_count} failed)."
    ]

    if retried_total > 0:
        rec_pct = _safe_rate(recovered_on_retry, retried_total)
        insights.append(
            f"Automatic retry logic recovered {recovered_on_retry} of {retried_total} transient failures ({rec_pct}% recovery rate)."
        )

    if skipped_count > 0:
        insights.append(
            f"Opt-out (DND) compliance prevented {skipped_count} unwanted messages from being dispatched."
        )

    active_hours = [h for h in hourly_distribution if h["total"] > 0]
    if active_hours:
        peak = max(active_hours, key=lambda h: h["total"])
        insights.append(
            f"Peak dispatch activity occurs around {peak['label']} local time ({peak['total']} messages, {peak['success_rate_pct']}% success)."
        )

    if len(engine_comparison) > 1:
        best = max(engine_comparison, key=lambda e: (e["success_rate_pct"], e["sent"]))
        insights.append(
            f"Top-performing engine: '{best['engine']}' with {best['success_rate_pct']}% delivery reliability ({best['sent']} sent)."
        )

    if top_errors:
        insights.append(
            f"Most frequent failure reason ({top_errors[0]['count']}x): {top_errors[0]['error']}"
        )

    return insights


def seed_demo_data(service: Any) -> dict[str, Any]:
    """Populate realistic sample contacts, bulk groups, past dispatches, and scheduled reminders using the mock engine."""
    from .workflows import seed_business_templates

    seed_business_templates(service.db)

    sample_contacts = [
        ("Aarav Sharma", "+14155550101", "aarav@acme.io", ["vip", "billing"], {"company": "Acme Corp", "plan": "Enterprise", "amount": "$499", "invoice_id": "INV-2041", "due_date": "Dec 15", "appointment_date": "Dec 14", "appointment_time": "10:30 AM"}),
        ("Priya Nair", "+14155550102", "priya@northstar.co", ["vip", "appointment"], {"company": "NorthStar", "plan": "Pro", "amount": "$199", "invoice_id": "INV-2042", "due_date": "Dec 16", "appointment_date": "Dec 15", "appointment_time": "2:00 PM"}),
        ("Marcus Chen", "+14155550103", "marcus@cloudops.dev", ["team", "engineering"], {"company": "CloudOps", "plan": "Team", "meeting_title": "Release Sync", "meeting_time": "09:30 AM", "agenda": "QA sign-off"}),
        ("Elena Rostova", "+14155550104", "elena@brighthealth.org", ["clinic", "reminder"], {"company": "BrightHealth", "appointment_date": "Dec 13", "appointment_time": "11:00 AM"}),
        ("Liam O'Connor", "+14155550105", "liam@retailhub.com", ["logistics", "opted-out"], {"company": "RetailHub", "order_id": "ORD-8891", "carrier": "DHL", "tracking_code": "DHL99412"}),
    ]

    contacts_created = []
    for idx, (name, phone, email, tags, meta) in enumerate(sample_contacts):
        contacts_created.append(
            service.db.upsert_contact(
                name,
                phone,
                email=email,
                tags=tags,
                metadata=meta,
                opted_out=(idx == 4),
                default_region="US",
            )
        )

    vip_group = service.db.get_group_by_name("VIP Clients") or service.db.create_group(
        "VIP Clients", description="High-priority enterprise accounts"
    )
    for c in contacts_created[:3]:
        service.db.add_contact_to_group(vip_group["id"], c["id"])

    reminders_group = service.db.get_group_by_name("December Appointments") or service.db.create_group(
        "December Appointments", description="Upcoming consultation reminders"
    )
    for c in contacts_created:
        service.db.add_contact_to_group(reminders_group["id"], c["id"])

    # Only seed historical/sample jobs if none exist yet so clicking twice is idempotent
    if len(service.db.list_jobs(limit=5)) == 0:
        # 1. Completed bulk payment reminder campaign (mock)
        service.send_now(
            title="December Invoice Reminder",
            job_type="campaign",
            engine="mock",
            target_type="group",
            target_value="VIP Clients",
            template_name="payment_due_alert",
            delay_min_sec=0.0,
            delay_max_sec=0.0,
        )

        # 2. Completed individual appointment reminder
        service.send_now(
            title="Clinic Appointment Confirmation",
            job_type="reminder",
            engine="mock",
            target_type="phone",
            target_value="+14155550104",
            template_name="appointment_reminder",
            delay_min_sec=0.0,
            delay_max_sec=0.0,
        )

        # 3. Direct WhatsApp group standup notice
        service.send_now(
            title="Engineering Standup Ping",
            job_type="message",
            engine="mock",
            target_type="whatsapp_group",
            target_value="Engineering Release Group",
            message_body="Good morning team! Release sync starts in 10 minutes. Please review the checklist.",
            delay_min_sec=0.0,
            delay_max_sec=0.0,
        )

        # 4. Future scheduled recurring reminder (so users see scheduled clocks!)
        future_1 = datetime.now(timezone.utc) + timedelta(hours=3)
        future_2 = datetime.now(timezone.utc) + timedelta(days=1)
        service.schedule_message(
            title="Daily Appointment Reminders",
            job_type="reminder",
            engine="selenium",
            target_type="group",
            target_value="December Appointments",
            template_name="appointment_reminder",
            scheduled_at=future_1,
            recurrence="daily",
        )
        service.schedule_message(
            title="Weekly VIP Follow-up",
            job_type="campaign",
            engine="pywhatkit",
            target_type="phone",
            target_value="+14155550101",
            message_body="Hi {name}, checking in on your {plan} onboarding!",
            scheduled_at=future_2,
            recurrence="weekly",
        )

    return {
        "contacts": len(contacts_created),
        "groups": 2,
        "jobs": len(service.db.list_jobs()),
    }
