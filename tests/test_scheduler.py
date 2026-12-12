"""Tests for scheduling, bulk groups, opt-out compliance, retries, and recurrence."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from whatsapp_messenger.config import AppConfig
from whatsapp_messenger.engines import EngineRegistry, MockWhatsAppEngine
from whatsapp_messenger.scheduler import MessengerService, SchedulerWorker, compute_next_occurrence


@pytest.fixture()
def env(tmp_path: Path):
    cfg = AppConfig(
        base_dir=tmp_path,
        default_engine="mock",
        min_bulk_delay_sec=0.0,
        max_bulk_delay_sec=0.0,
        retry_backoff_sec=0.0,
        max_retries=3,
    )
    mock_engine = MockWhatsAppEngine()
    registry = EngineRegistry(cfg, custom_engines={"mock": mock_engine})
    service = MessengerService(cfg, engines=registry)
    yield service, mock_engine
    service.close()


def test_schedule_future_message_and_worker_execution(env):
    service, mock_engine = env
    future_time = datetime.now(timezone.utc) + timedelta(minutes=10)

    job = service.schedule_message(
        title="Future Reminder",
        job_type="reminder",
        target_type="phone",
        target_value="+14155552671",
        message_body="Meeting in 15m!",
        scheduled_at=future_time,
    )
    assert job["status"] == "scheduled"

    # Not due yet
    processed_early = service.process_due_jobs(as_of=datetime.now(timezone.utc))
    assert processed_early == []
    assert len(mock_engine.sent_payloads) == 0

    # Due when clock reaches future_time
    processed_due = service.process_due_jobs(as_of=future_time + timedelta(seconds=1))
    assert len(processed_due) == 1
    assert processed_due[0]["status"] == "completed"
    assert len(mock_engine.sent_payloads) == 1
    assert mock_engine.sent_payloads[0].message == "Meeting in 15m!"


def test_bulk_group_personalization_and_opt_out(env):
    service, mock_engine = env
    c1 = service.db.upsert_contact("Alice", "+14155552671", metadata={"plan": "Pro"})
    c2 = service.db.upsert_contact("Bob", "+14155552672", metadata={"plan": "Starter"}, opted_out=True)
    c3 = service.db.upsert_contact("Carol", "+14155552673", metadata={"plan": "Enterprise"})

    grp = service.db.create_group("Customers")
    for c in (c1, c2, c3):
        service.db.add_contact_to_group(grp["id"], c["id"])

    job = service.send_now(
        title="Plan Renewal Alert",
        job_type="campaign",
        target_type="group",
        target_value="Customers",
        message_body="Hi {name}, your {plan} plan renews tomorrow.",
    )

    assert job["status"] == "completed"
    assert job["dispatch_summary"]["sent"] == 2
    assert job["dispatch_summary"]["skipped"] == 1

    sent_messages = {p.target: p.message for p in mock_engine.sent_payloads}
    assert sent_messages["+14155552671"] == "Hi Alice, your Pro plan renews tomorrow."
    assert sent_messages["+14155552673"] == "Hi Carol, your Enterprise plan renews tomorrow."
    assert "+14155552672" not in sent_messages


def test_transient_retry_and_permanent_failure_handling(env):
    service, mock_engine = env
    mock_engine.fail_transient("+14155552671", times=2)
    mock_engine.fail_permanent("+14155552672")

    job = service.send_now(
        title="Bulk Reliability Test",
        target_type="bulk_phones",
        target_value="+14155552671, +14155552672, +14155552673",
        message_body="Alert!",
    )
    # 1st failed transient (retry pending), 2nd failed permanent, 3rd sent
    assert job["status"] == "running"

    # Retry tick 2 (still fails transient once more)
    job = service.run_job(job["id"])
    assert job["status"] == "running"

    # Retry tick 3 (succeeds!)
    job = service.run_job(job["id"])
    assert job["status"] == "partial_failure"
    assert job["dispatch_summary"]["sent"] == 2
    assert job["dispatch_summary"]["failed"] == 1


def test_recurring_reminder_schedules_next_occurrence(env):
    service, mock_engine = env
    start = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)
    end = datetime(2026, 12, 12, 9, 0, tzinfo=timezone.utc)

    job = service.schedule_message(
        title="Daily Standup Ping",
        job_type="reminder",
        target_type="whatsapp_group",
        target_value="Engineering Team",
        message_body="Standup in 5 minutes!",
        scheduled_at=start,
        recurrence="daily",
        recurrence_end_at=end,
    )
    finished = service.run_job(job["id"])
    assert finished["status"] == "completed"
    assert mock_engine.sent_payloads[0].is_group_chat is True

    all_jobs = service.db.list_jobs()
    assert len(all_jobs) == 2
    next_job = [j for j in all_jobs if j["id"] != job["id"]][0]
    assert next_job["status"] == "scheduled"
    assert next_job["scheduled_at"].startswith("2026-12-11T09:00:00")


def test_monthly_recurrence_end_of_month_clamping():
    jan31 = datetime(2026, 1, 31, 10, 0, tzinfo=timezone.utc)
    feb = compute_next_occurrence(jan31, "monthly")
    assert (feb.year, feb.month, feb.day) == (2026, 2, 28)


def test_scheduler_worker_background_loop(env):
    service, mock_engine = env
    service.schedule_message(
        title="Worker Test",
        target_type="phone",
        target_value="+14155552671",
        message_body="From worker",
        scheduled_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    worker = SchedulerWorker(service, poll_interval_sec=0.05)
    processed = worker.run_once()
    assert len(processed) == 1
    assert len(mock_engine.sent_payloads) == 1
