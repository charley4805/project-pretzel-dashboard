"""Panels with no real data must say so instead of returning zeros."""
import asyncio

import httpx
import pytest
from fastapi.testclient import TestClient

from app import knot
from app.main import app
from app.metrics import pct_delta

client = TestClient(app)
client.post("/api/auth/login", json={"email": "Admin@Example.com", "password": "correct horse"})


def test_pct_delta_has_no_fake_baseline():
    assert pct_delta(5, 0) is None          # used to be +400% (0 treated as 1)
    assert pct_delta(0, 0) is None
    assert pct_delta(1, 0) is None          # used to be "↓0%"
    assert pct_delta(15, 10) == 50.0
    assert pct_delta(5, 10) == -50.0


@pytest.mark.parametrize("path,key", [
    ("/api/admin/analytics/knot-metrics", None),
    ("/api/admin/analytics/knot-trade-breakdown", "trades"),
    ("/api/admin/marketing/search-terms", "terms"),
    ("/api/admin/sales/knot-billing", "events"),
])
def test_knot_panels_report_why_when_not_configured(monkeypatch, path, key):
    monkeypatch.delenv("KNOT_API_URL", raising=False)
    body = client.get(path).json()
    assert body["available"] is False
    assert "KNOT_API_URL" in body["reason"]
    if key:
        assert body[key] == []


def test_campaigns_say_ad_platforms_are_not_connected():
    body = client.get("/api/admin/marketing/campaigns").json()
    assert body == {"campaigns": [], "available": False, "reason": body["reason"]}
    assert "not connected" in body["reason"]


def _fake_knot(monkeypatch, handler):
    monkeypatch.setenv("KNOT_API_URL", "http://knot.test/")
    monkeypatch.setenv("KNOT_ANALYTICS_SECRET", "shh")
    real = httpx.AsyncClient
    monkeypatch.setattr(knot.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


def test_knot_missing_endpoint_is_named(monkeypatch):
    _fake_knot(monkeypatch, lambda req: httpx.Response(404))
    data, reason = asyncio.run(knot.knot_get("/api/admin/metrics"))
    assert data is None and reason == "PretzelKnot has no /api/admin/metrics endpoint yet"


def test_knot_success_passes_data_and_secret(monkeypatch):
    seen = {}

    def handler(req):
        seen["url"], seen["secret"] = str(req.url), req.headers.get("X-Dashboard-Secret")
        return httpx.Response(200, json={"total_contractors": 7})

    _fake_knot(monkeypatch, handler)
    body = client.get("/api/admin/analytics/knot-metrics").json()
    assert body["available"] is True and body["total_contractors"] == 7
    assert seen == {"url": "http://knot.test/api/admin/metrics", "secret": "shh"}


def test_seeded_support_and_lead_records_are_flagged_sample():
    convs = client.get("/api/admin/agents/support/conversations").json()
    leads = client.get("/api/admin/agents/leads/pipeline").json()
    # Other tests add real records to the shared in-memory store; check the seeds.
    seeded_convs = [c for c in convs if c["id"] in {str(i) for i in range(1, 16)}]
    seeded_leads = [l for l in leads if l["id"] in {"l1", "l2", "l3"}]
    assert len(seeded_convs) == 15 and all(c.get("sample") is True for c in seeded_convs)
    assert len(seeded_leads) == 3 and all(l.get("sample") is True for l in seeded_leads)


def test_health_is_measured_not_hardcoded(monkeypatch):
    # Tests run with no DATABASE_URL and no KNOT_API_URL: both must show it.
    monkeypatch.delenv("KNOT_API_URL", raising=False)
    services = {s["name"]: s for s in client.get("/api/admin/analytics/health").json()["services"]}
    assert services["Pretzel.io database"]["status"] == "down"
    assert services["PretzelKnot API"]["status"] == "not_configured"
    assert all("uptime" not in s for s in services.values())


def test_insight_text_handles_missing_baseline():
    from app.api.routes.admin_analytics import _delta_str
    assert _delta_str(None) == "no baseline"
    assert _delta_str(12.5) == "+12.5%"
