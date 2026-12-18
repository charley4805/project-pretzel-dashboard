"""X OAuth 2.0 (PKCE): connect, rotate refresh tokens, post with the user token."""
import asyncio
import base64
import hashlib
import json
import time
import urllib.parse

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents import publisher, x_oauth
from app.agents.llm import AgentRuntimeError
from app.main import app

client = TestClient(app)
assert client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"}).status_code == 200
BASE = "/api/admin/agents"


def run(coro):
    return asyncio.run(coro)


class FakeX:
    """Token endpoint that rotates refresh tokens, plus /2/users/me and /2/tweets."""

    def __init__(self):
        self.requests = []
        self.n = 0
        self.valid_refresh = None
        self.reject_refresh = False

    def handler(self, req: httpx.Request):
        self.requests.append(req)
        if req.url.path == "/2/oauth2/token":
            form = dict(urllib.parse.parse_qsl(req.content.decode()))
            if form["grant_type"] == "refresh_token":
                if self.reject_refresh or form["refresh_token"] != self.valid_refresh:
                    return httpx.Response(400, json={"error": "invalid_request"})
            self.n += 1
            self.valid_refresh = f"refresh-{self.n}"
            return httpx.Response(200, json={"token_type": "bearer", "access_token": f"access-{self.n}",
                                             "refresh_token": self.valid_refresh, "expires_in": 7200,
                                             "scope": x_oauth.SCOPES})
        if req.url.path == "/2/users/me":
            return httpx.Response(200, json={"data": {"id": "42", "username": "projectpretzel"}})
        if req.url.path == "/2/tweets":
            return httpx.Response(201, json={"data": {"id": "1800", "text": "hi"}})
        return httpx.Response(404)


@pytest.fixture
def fake(monkeypatch, tmp_path):
    monkeypatch.setenv("X_CLIENT_ID", "client-abc")
    monkeypatch.setenv("X_CLIENT_SECRET", "secret-xyz")
    monkeypatch.setenv("PUBLIC_API_URL", "https://api.example.com")
    monkeypatch.setenv("X_OAUTH_STATE_PATH", str(tmp_path / "x.json"))
    fx = FakeX()
    monkeypatch.setattr(x_oauth, "_transport", httpx.MockTransport(fx.handler))
    x_oauth.TOKENS.clear()
    x_oauth._PENDING.clear()
    x_oauth.LAST_ERROR["error"] = None
    yield fx
    x_oauth.TOKENS.clear()
    publisher.reset_publisher()


def _connect(fake):
    url = client.post(f"{BASE}/x/oauth/start").json()["url"]
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
    page = client.get("/api/hooks/x/oauth/callback", params={"code": "the-code", "state": q["state"]})
    return q, page


def test_start_needs_the_client_id():
    r = client.post(f"{BASE}/x/oauth/start")
    assert r.status_code == 503 and "X_CLIENT_ID" in r.json()["detail"]


def test_connect_flow_pkce_and_persisted_tokens(fake, tmp_path):
    q, page = _connect(fake)
    assert q["redirect_uri"] == "https://api.example.com/api/hooks/x/oauth/callback"
    assert q["code_challenge_method"] == "S256" and "tweet.write" in q["scope"] and "offline.access" in q["scope"]
    assert page.status_code == 200 and "@projectpretzel" in page.text

    token_req = fake.requests[0]
    form = dict(urllib.parse.parse_qsl(token_req.content.decode()))
    # The verifier X receives must hash to the challenge sent in the authorize URL.
    challenge = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
    assert challenge == q["code_challenge"] and form["code"] == "the-code"
    assert token_req.headers["Authorization"] == "Basic " + base64.b64encode(b"client-abc:secret-xyz").decode()

    st = client.get(f"{BASE}/x/oauth/status").json()
    assert st["connected"] and st["username"] == "projectpretzel"
    assert "access-1" not in json.dumps(st)  # tokens never leave the server
    saved = json.loads((tmp_path / "x.json").read_text())
    assert saved["refreshToken"] == "refresh-1"

    # A restart restores the connection from the volume.
    x_oauth.TOKENS.clear()
    x_oauth.restore()
    assert x_oauth.connected()


def test_state_is_single_use(fake):
    q, _ = _connect(fake)
    again = client.get("/api/hooks/x/oauth/callback", params={"code": "c", "state": q["state"]})
    assert again.status_code == 400 and "expired or was already used" in again.text
    forged = client.get("/api/hooks/x/oauth/callback", params={"code": "c", "state": "made-up"})
    assert forged.status_code == 400


def test_denied_on_x_shows_the_reason(fake):
    r = client.get("/api/hooks/x/oauth/callback", params={"error": "access_denied"})
    assert r.status_code == 400 and "access_denied" in r.text


def test_refresh_rotates_and_saves_the_new_refresh_token(fake, tmp_path):
    _connect(fake)
    x_oauth.TOKENS["expiresAt"] = time.time() + 10  # about to expire
    assert run(x_oauth.access_token()) == "access-2"
    assert x_oauth.TOKENS["refreshToken"] == "refresh-2"
    assert json.loads((tmp_path / "x.json").read_text())["refreshToken"] == "refresh-2"
    assert run(x_oauth.access_token()) == "access-2"  # fresh: no second refresh
    assert fake.n == 2


def test_rejected_refresh_asks_to_reconnect(fake):
    _connect(fake)
    x_oauth.TOKENS["expiresAt"] = 0
    fake.reject_refresh = True
    with pytest.raises(AgentRuntimeError) as exc:
        run(x_oauth.access_token())
    assert "Reconnect" in str(exc.value) and not x_oauth.connected()
    assert "Reconnect" in client.get(f"{BASE}/x/oauth/status").json()["lastError"]


def test_publisher_posts_with_the_user_bearer_token(fake):
    _connect(fake)
    assert publisher.x_configured()
    xp = publisher.build_x_publisher()
    xp._transport = x_oauth._transport
    res = run(xp.publish({"twitter": "Hello from OAuth 2"}, None, True))
    assert res["releaseUrls"]["twitter"] == "https://x.com/projectpretzel/status/1800"
    tweet = [r for r in fake.requests if r.url.path == "/2/tweets"][0]
    assert tweet.headers["Authorization"] == "Bearer access-1"


def test_disconnect(fake):
    _connect(fake)
    assert client.post(f"{BASE}/x/oauth/disconnect").json()["connected"] is False
    assert publisher.build_x_publisher() is None


def test_connections_entry_shows_the_callback(fake):
    body = client.get(f"{BASE}/integrations").json()
    x = {c["id"]: c for c in body["connections"]}["x"]
    assert x["oauth"]["callbackUrl"] == "https://api.example.com/api/hooks/x/oauth/callback"
    assert any("api.example.com/api/hooks/x/oauth/callback" in s for s in x["setup"])
    assert "secret-xyz" not in json.dumps(body)
