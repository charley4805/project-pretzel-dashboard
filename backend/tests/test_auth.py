"""Admin API auth: every /api/admin route needs the service token; hooks and /health don't."""
import os

os.environ["AGENT_ENABLE_LLM"] = "false"
os.environ["SOCIAL_AUTOPILOT_LOOP"] = "false"
os.environ["POSTIZ_WEBHOOK_SECRET"] = "hook-secret"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from conftest import ADMIN_HEADERS, TEST_ADMIN_TOKEN  # noqa: E402
from app.main import app  # noqa: E402

anon = TestClient(app)

ADMIN_PATHS = [
    "/api/admin/agents/overview",
    "/api/admin/agents/social/posts",
    "/api/admin/agents/settings",
    "/api/admin/social/feed",
    "/api/admin/inbox/stats",
    "/api/admin/sales/overview",
    "/api/admin/marketing/overview",
    "/api/admin/traffic/overview",
    "/api/admin/analytics/overview",
]


def _admin_routes():
    # The OpenAPI schema lists every mounted path, however the router tree is nested.
    return sorted(p for p in app.openapi()["paths"] if p.startswith("/api/admin"))


def test_every_admin_route_is_guarded():
    # Walk the real route table so a newly added router can't slip through unguarded.
    paths = _admin_routes()
    assert len(paths) > 30
    for path in paths:
        concrete = path.replace("{", "").replace("}", "")
        for method in ("get", "post", "put", "patch", "delete"):
            r = getattr(anon, method)(concrete)
            assert r.status_code in (401, 405), f"{method.upper()} {path} -> {r.status_code}"


@pytest.mark.parametrize("path", ADMIN_PATHS)
def test_rejects_missing_and_wrong_token(path):
    assert anon.get(path).status_code == 401
    assert anon.get(path, headers={"Authorization": "Bearer " + "x" * 40}).status_code == 401
    assert anon.get(path, headers={"Authorization": TEST_ADMIN_TOKEN}).status_code == 401  # no scheme


def test_accepts_valid_token():
    r = anon.get("/api/admin/agents/overview", headers=ADMIN_HEADERS)
    assert r.status_code == 200
    assert r.headers.get("access-control-allow-origin") is None  # no wildcard CORS


def test_public_routes_stay_open():
    assert anon.get("/health").status_code == 200
    assert anon.post("/api/hooks/postiz?token=hook-secret", json=[]).json() == {"changed": 0}
    assert anon.post("/api/hooks/postiz?token=nope", json=[]).status_code == 403


def test_fails_closed_without_configured_token(monkeypatch):
    monkeypatch.delenv("ADMIN_API_TOKEN")
    r = anon.get("/api/admin/agents/overview", headers=ADMIN_HEADERS)
    assert r.status_code == 503 and "ADMIN_API_TOKEN" in r.json()["detail"]
    monkeypatch.setenv("ADMIN_API_TOKEN", "short")
    assert anon.get("/api/admin/agents/overview", headers={"Authorization": "Bearer short"}).status_code == 503


def test_dev_bypass_only_outside_production(monkeypatch):
    monkeypatch.setenv("ADMIN_AUTH_DISABLED", "true")
    assert anon.get("/api/admin/agents/overview").status_code == 200
    monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", "production")
    assert anon.get("/api/admin/agents/overview").status_code == 401


def test_approver_comes_from_proxy_identity_not_body():
    client = TestClient(app, headers=ADMIN_HEADERS)
    post = client.post("/api/admin/agents/social/generate-post", json={"brief": "hi", "platforms": ["twitter"]}).json()
    r = client.post(f"/api/admin/agents/social/posts/{post['id']}/approve", json={"approvedBy": "ceo@evil.com"})
    assert r.status_code == 200 and r.json()["approvedBy"] == "ops@projectpretzel.org"
