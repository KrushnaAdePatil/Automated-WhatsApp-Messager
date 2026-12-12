"""Tests for SQLite persistence: contacts, groups, templates, jobs, and metrics."""

from pathlib import Path

import pytest

from whatsapp_messenger.database import Database
from whatsapp_messenger.validators import ValidationError


@pytest.fixture()
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "test.db")
    yield database
    database.close()


def test_contacts_and_groups_crud(db: Database):
    alice = db.upsert_contact("Alice Smith", "+14155552671", email="alice@example.com", tags=["vip"])
    bob = db.upsert_contact("Bob Jones", "4155552672", metadata={"company": "Acme"})

    assert alice["phone"] == "+14155552671"
    assert bob["phone"] == "+14155552672"
    assert len(db.list_contacts()) == 2
    assert len(db.list_contacts(search="vip")) == 1

    # Upsert by same phone updates existing contact
    updated = db.upsert_contact("Alice Updated", "+1 (415) 555-2671", opted_out=True)
    assert updated["id"] == alice["id"]
    assert updated["opted_out"] is True

    grp = db.create_group("VIP Clients", description="Top tier")
    db.add_contact_to_group(grp["id"], alice["id"])
    db.add_contact_to_group(grp["id"], bob["id"])

    loaded = db.get_group(grp["id"])
    assert loaded is not None
    assert loaded["member_count"] == 2

    with pytest.raises(ValidationError):
        db.create_group("VIP Clients")


def test_templates_and_jobs_metrics(db: Database):
    tpl = db.upsert_template("reminder", "Hello {name}", category="reminder")
    assert tpl["category"] == "reminder"

    job = db.create_job(
        title="Test Job",
        target_type="phone",
        target_value="+14155552671",
        message_body="Hi",
        engine="mock",
    )
    items = db.add_dispatch_items(
        job["id"],
        [
            {
                "recipient_label": "Alice",
                "recipient_target": "+14155552671",
                "rendered_message": "Hi Alice",
                "status": "pending",
            }
        ],
    )
    db.update_dispatch_item(items[0]["id"], status="sent", attempts=1, engine_used="mock")
    db.update_job(job["id"], status="completed")

    metrics = db.get_metrics()
    assert metrics["total_sent"] == 1
    assert metrics["total_failed"] == 0
    assert metrics["delivery_success_rate_pct"] == 100.0
