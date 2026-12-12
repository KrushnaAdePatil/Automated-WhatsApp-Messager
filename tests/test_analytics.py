"""Tests for pure-Python data analysis, demo seeding, and chat thread API."""

from pathlib import Path

from whatsapp_messenger.analytics import build_analytics_report, seed_demo_data
from whatsapp_messenger.config import AppConfig
from whatsapp_messenger.engines import EngineRegistry, MockWhatsAppEngine
from whatsapp_messenger.scheduler import MessengerService
from whatsapp_messenger.web import create_app


def test_analytics_report_and_demo_seed(tmp_path: Path):
    cfg = AppConfig(base_dir=tmp_path, default_engine="mock", min_bulk_delay_sec=0, max_bulk_delay_sec=0)
    mock = MockWhatsAppEngine()
    svc = MessengerService(cfg, engines=EngineRegistry(cfg, custom_engines={"mock": mock}))
    try:
        # Empty report returns actionable empty-state insight
        empty_report = build_analytics_report(svc.db)
        assert empty_report["summary"]["total_dispatches"] == 0
        assert len(empty_report["insights"]) == 1

        # Seed demo data
        seeded = seed_demo_data(svc)
        assert seeded["contacts"] == 5
        assert seeded["groups"] == 2
        assert seeded["jobs"] == 5

        # Idempotent second call
        seeded_again = seed_demo_data(svc)
        assert seeded_again["jobs"] == 5

        report = build_analytics_report(svc.db, days=14)
        s = report["summary"]
        assert s["sent"] >= 4
        assert s["skipped"] >= 1
        assert s["pending"] >= 5
        assert s["delivery_success_rate_pct"] == 100.0
        assert len(report["daily_trend"]) == 14
        assert len(report["hourly_distribution"]) == 24
        assert len(report["engine_comparison"]) >= 1
        assert len(report["insights"]) >= 2
    finally:
        svc.close()


def test_chats_and_analytics_api_endpoints(tmp_path: Path):
    cfg = AppConfig(base_dir=tmp_path, default_engine="mock", min_bulk_delay_sec=0, max_bulk_delay_sec=0)
    mock = MockWhatsAppEngine()
    svc = MessengerService(cfg, engines=EngineRegistry(cfg, custom_engines={"mock": mock}))
    app = create_app(cfg, service=svc, start_scheduler=False)
    client = app.test_client()

    seed_resp = client.post("/api/demo/seed")
    assert seed_resp.status_code == 200

    chats_resp = client.get("/api/chats")
    assert chats_resp.status_code == 200
    chats = chats_resp.get_json()
    assert len(chats) >= 5
    assert any(c["kind"] == "group" for c in chats)
    assert any(c["kind"] == "whatsapp_group" for c in chats)

    ana_resp = client.get("/api/analytics")
    assert ana_resp.status_code == 200
    ana = ana_resp.get_json()
    assert ana["summary"]["total_dispatches"] > 0
    assert "daily_trend" in ana

    svc.close()
