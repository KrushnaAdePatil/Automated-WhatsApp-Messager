"""Tests for business workflows, CLI, and Flask Web Dashboard API."""

import csv
from pathlib import Path

import pytest

from whatsapp_messenger.cli import main as cli_main
from whatsapp_messenger.config import AppConfig
from whatsapp_messenger.engines import EngineRegistry, MockWhatsAppEngine
from whatsapp_messenger.scheduler import MessengerService
from whatsapp_messenger.web import create_app
from whatsapp_messenger.workflows import (
    export_dispatch_report_csv,
    import_contacts_csv,
    schedule_appointment_reminder,
    seed_business_templates,
)


def test_csv_import_appointment_reminder_and_export(tmp_path: Path):
    cfg = AppConfig(base_dir=tmp_path, default_engine="mock", min_bulk_delay_sec=0, max_bulk_delay_sec=0)
    mock = MockWhatsAppEngine()
    svc = MessengerService(cfg, engines=EngineRegistry(cfg, custom_engines={"mock": mock}))
    try:
        csv_file = tmp_path / "clients.csv"
        csv_file.write_text(
            "name,phone,email,tags,company\n"
            "Alice,+14155552671,a@ex.com,vip;renewal,Acme\n"
            "BadRow,123,bad@ex.com,,\n",
            encoding="utf-8",
        )
        res = import_contacts_csv(svc, csv_file, group_name="December Clients")
        assert res["imported_count"] == 1
        assert res["error_count"] == 1
        assert res["group"] == "December Clients"

        seed_business_templates(svc.db)
        job = schedule_appointment_reminder(
            svc,
            contact_phone="+14155552671",
            scheduled_at="2026-12-10T10:00:00+00:00",
            company="Acme Health",
            appointment_date="Dec 12",
            appointment_time="2:00 PM",
            engine="mock",
        )
        ran = svc.run_job(job["id"])
        assert ran["status"] == "completed"
        assert "Acme Health" in mock.sent_payloads[0].message

        out_csv = export_dispatch_report_csv(svc.db, job["id"], tmp_path / "report.csv")
        rows = list(csv.DictReader(out_csv.open(encoding="utf-8")))
        assert len(rows) == 1
        assert rows[0]["status"] == "sent"
    finally:
        svc.close()


def test_web_api_end_to_end(tmp_path: Path):
    cfg = AppConfig(base_dir=tmp_path, default_engine="mock", min_bulk_delay_sec=0, max_bulk_delay_sec=0)
    mock = MockWhatsAppEngine()
    svc = MessengerService(cfg, engines=EngineRegistry(cfg, custom_engines={"mock": mock}))
    app = create_app(cfg, service=svc, start_scheduler=False)
    client = app.test_client()

    # Dashboard HTML loads
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"Automated WhatsApp Messenger" in resp.data

    # Create contact & group
    c_resp = client.post("/api/contacts", json={"name": "Dana", "phone": "+14155552679"})
    assert c_resp.status_code == 201
    cid = c_resp.get_json()["id"]

    g_resp = client.post("/api/groups", json={"name": "Alerts", "member_ids": [cid]})
    assert g_resp.status_code == 201
    gid = g_resp.get_json()["id"]

    # Send immediately via API
    j_resp = client.post(
        "/api/jobs",
        json={
            "title": "API Alert",
            "target_type": "group",
            "target_value": str(gid),
            "message_body": "Hi {name}!",
            "engine": "mock",
            "send_now": True,
        },
    )
    assert j_resp.status_code == 201
    job = j_resp.get_json()
    assert job["status"] == "completed"
    assert mock.sent_payloads[0].message == "Hi Dana!"

    # Phone region auto-check endpoint (single & bulk)
    chk_single = client.get("/api/phone/check?phone=%2B919876543210").get_json()
    assert chk_single["valid"] is True
    assert chk_single["region_code"] == "IN"
    assert chk_single["country_code"] == 91

    chk_bulk = client.get("/api/phone/check?phone=%2B919876543210,%2B14155552671").get_json()
    assert chk_bulk["bulk"] is True
    assert chk_bulk["valid_count"] == 2

    # Export report
    exp_resp = client.get(f"/api/jobs/{job['id']}/export")
    assert exp_resp.status_code == 200
    assert b"Dana" in exp_resp.data

    svc.close()


def test_cli_smoke(tmp_path: Path, capsys):
    data_dir = str(tmp_path / "cli_data")
    assert cli_main(["--data-dir", data_dir, "template", "seed"]) == 0
    assert (
        cli_main(
            [
                "--data-dir",
                data_dir,
                "send",
                "--to",
                "+14155552671",
                "--message",
                "CLI Test",
                "--engine",
                "mock",
            ]
        )
        == 0
    )
    assert cli_main(["--data-dir", data_dir, "metrics"]) == 0
    out = capsys.readouterr().out
    assert "total_sent" in out
