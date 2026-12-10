"""Admin login: the API must fail closed and reject anything but a valid session."""
import time

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth  # noqa: E402
from app.main import app  # noqa: E402

PROTECTED = ["/api/admin/agents/overview", "/api/admin/agents/settings", "/api/admin/inbox/stats",
             "/api/admin/sales/overview", "/api/admin/analytics/overview"]


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ADMIN_EMAIL", "Admin@Example.com")
    monkeypatch.setenv("ADMIN_PASSWORD", "correct horse")
    monkeypatch.setenv("AUTH_SECRET", "s" * 40)
    auth.reset_rate_limits()
    yield
    auth.reset_rate_limits()


def login(c, email="admin@example.com", password="correct horse"):
    return c.post("/api/auth/login", json={"email": email, "password": password})


def test_every_admin_route_requires_a_session():
    c = TestClient(app)
    for path in PROTECTED:
        assert c.get(path).status_code == 401, path
    assert c.get("/health").status_code == 200


def test_login_sets_httponly_cookie_and_unlocks_api():
    c = TestClient(app)
    r = login(c, email="  ADMIN@example.com ")  # email is case/space-insensitive
    assert r.status_code == 200 and r.json()["email"] == "admin@example.com"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert c.get("/api/admin/agents/overview").status_code == 200
    assert c.get("/api/auth/me").json()["email"] == "admin@example.com"
    c.post("/api/auth/logout")
    assert c.get("/api/admin/agents/overview").status_code == 401


def test_wrong_credentials_and_rate_limit():
    c = TestClient(app)
    assert login(c, password="nope").status_code == 401
    assert login(c, email="other@example.com").status_code == 401
    for _ in range(3):
        login(c, password="nope")
    assert login(c).status_code == 429  # locked out even with the right password


def test_bearer_token_works_for_scripts():
    token, _ = auth.issue_token("admin@example.com")
    c = TestClient(app)
    assert c.get("/api/admin/agents/overview", headers={"Authorization": f"Bearer {token}"}).status_code == 200


@pytest.mark.parametrize("mutate", [
    lambda t: t[:-2] + ("AA" if not t.endswith("AA") else "BB"),  # bad signature
    lambda t: "e30." + t.split(".", 1)[1],                          # swapped payload
    lambda t: "garbage",
])
def test_tampered_tokens_rejected(mutate):
    token, _ = auth.issue_token("admin@example.com")
    c = TestClient(app)
    assert c.get("/api/admin/agents/overview", headers={"Authorization": f"Bearer {mutate(token)}"}).status_code == 401


def test_expired_and_rotated_sessions_rejected(monkeypatch):
    old, _ = auth.issue_token("admin@example.com", now=time.time() - 30 * 24 * 3600)
    assert auth.verify_token(old) is None
    token, _ = auth.issue_token("admin@example.com")
    monkeypatch.setenv("AUTH_SECRET", "t" * 40)  # rotating the secret signs everyone out
    assert auth.verify_token(token) is None


def test_fails_closed_when_not_configured(monkeypatch):
    monkeypatch.delenv("ADMIN_PASSWORD")
    c = TestClient(app)
    r = c.get("/api/admin/agents/overview")
    assert r.status_code == 503 and "ADMIN_PASSWORD" in r.json()["detail"]
    assert login(c).status_code == 503
    monkeypatch.setenv("ADMIN_PASSWORD", "x")
    monkeypatch.setenv("AUTH_SECRET", "too-short")
    assert c.get("/api/admin/agents/overview").status_code == 503
