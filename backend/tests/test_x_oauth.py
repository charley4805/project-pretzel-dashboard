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


# ── Publishing channels switched from Settings ─────────────────────────────

@pytest.fixture
def channels_file(monkeypatch, tmp_path):
    monkeypatch.setenv("SOCIAL_CHANNELS_STATE_PATH", str(tmp_path / "channels.json"))
    monkeypatch.delenv("SOCIAL_PUBLISHER", raising=False)
    yield tmp_path / "channels.json"
    publisher.set_channels(None)
    publisher._CHANNELS.update(enabled=None)
    publisher.reset_publisher()


def test_channels_list_every_network_with_what_is_missing(channels_file):
    body = client.get(f"{BASE}/social/publishing-channels").json()
    by = {c["id"]: c for c in body["channels"]}
    assert set(by) == {"twitter", "linkedin", "instagram", "facebook"}
    assert by["twitter"]["ready"] is False and "X_CLIENT_ID" in by["twitter"]["reason"]
    assert by["instagram"]["managedBy"] == "postiz" and not by["instagram"]["enabled"]
    assert body["source"] == "env" and body["provider"] == "dry-run"


def test_cannot_turn_on_a_channel_without_credentials(channels_file):
    r = client.put(f"{BASE}/social/publishing-channels", json={"enabled": ["twitter"]})
    assert r.status_code == 409 and "X (Twitter)" in r.json()["detail"]
    assert client.put(f"{BASE}/social/publishing-channels", json={"enabled": ["instagram"]}).status_code == 422


def test_turning_x_on_from_settings_overrides_env_and_survives_restart(fake, channels_file, monkeypatch):
    monkeypatch.setenv("SOCIAL_PUBLISHER", "linkedin")
    _connect(fake)
    body = client.put(f"{BASE}/social/publishing-channels", json={"enabled": ["twitter"]}).json()
    x = {c["id"]: c for c in body["channels"]}["twitter"]
    assert x["enabled"] and x["live"] and x["account"] == "@projectpretzel" and body["source"] == "dashboard"
    assert isinstance(publisher.get_publisher(), publisher.XPublisher)
    assert json.loads(channels_file.read_text())["enabled"] == ["twitter"]

    publisher._CHANNELS.update(enabled=None)
    publisher.restore_channels()
    assert publisher.publisher_choice() == ["twitter"]

    # Everything off = dry run; null = back to SOCIAL_PUBLISHER.
    client.put(f"{BASE}/social/publishing-channels", json={"enabled": []})
    assert publisher.publisher_choice() == ["dryrun"]
    assert client.put(f"{BASE}/social/publishing-channels", json={"enabled": None}).json()["source"] == "env"
    assert publisher.publisher_choice() == ["linkedin"]


# ── No links on X ──────────────────────────────────────────────────────────

def test_strip_links_removes_urls_domains_and_lead_ins():
    from app.agents.social_ops import strip_links

    assert strip_links("Try it free at https://projectpretzel.org/?a=1.") == ("Try it free.", ["https://projectpretzel.org/?a=1"])
    assert strip_links("Built for GCs 👉 projectpretzel.org") == ("Built for GCs", ["projectpretzel.org"])
    assert strip_links("Runs on Node.js; mail hi@projectpretzel.org")[1] == []  # not links X would bill


def test_x_variant_loses_links_but_linkedin_keeps_them(monkeypatch):
    from app.agents import social_ops
    from app.agents.config import store as cfg_store

    cfg = cfg_store.get("social")
    assert cfg.xNoLinks is True  # on by default
    post = {"id": "p1", "variants": {"twitter": "New: change orders. See https://projectpretzel.org",
                                      "linkedin": "New: change orders. See https://projectpretzel.org"}}
    social_ops.track_post(post, cfg)
    assert "http" not in post["variants"]["twitter"] and post["xLinksRemoved"] == ["https://projectpretzel.org"]
    assert "utm_source=linkedin" in post["variants"]["linkedin"]

    off = cfg.model_copy(update={"xNoLinks": False})
    post2 = {"id": "p2", "variants": {"twitter": "See https://projectpretzel.org"}}
    social_ops.track_post(post2, off)
    assert "utm_source=twitter" in post2["variants"]["twitter"]


def test_x_links_toggle_endpoint(channels_file):
    from app.agents.config import store as cfg_store

    try:
        body = client.put(f"{BASE}/social/publishing-channels/x-links", json={"noLinks": False}).json()
        assert body["xNoLinks"] is False and cfg_store.get("social").xNoLinks is False
        assert client.put(f"{BASE}/social/publishing-channels/x-links", json={"noLinks": True}).json()["xNoLinks"] is True
    finally:
        cfg_store.update("social", {"xNoLinks": True})


def test_reply_with_a_link_is_refused_when_no_links_is_on(fake):
    from app.agents import engagement, store

    _connect(fake)
    item = {"id": "m-link", "externalId": "55", "status": "new", "userHandle": "@a"}
    store.ENGAGEMENT.append(item)
    try:
        with pytest.raises(AgentRuntimeError) as exc:
            run(engagement.send_reply("m-link", "Here you go: projectpretzel.org/pricing", by="t"))
        assert exc.value.status_code == 422 and "No links on X" in str(exc.value)
    finally:
        store.ENGAGEMENT.remove(item)


def test_transient_x_5xx_does_not_drop_the_refresh_token(monkeypatch):
    """A 502 whose body merely contains '400' must not disconnect X."""
    import asyncio
    import time

    import httpx
    from app.agents import x_oauth

    def handler(request):
        return httpx.Response(503, text="upstream timeout 400 401")

    monkeypatch.setattr(x_oauth, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(x_oauth, "_persist", lambda: None)
    x_oauth.TOKENS.clear()
    x_oauth.TOKENS.update(accessToken="old", refreshToken="keep-me", expiresAt=time.time() - 10)
    try:
        asyncio.run(x_oauth.access_token())
    except Exception:
        pass
    assert x_oauth.TOKENS.get("refreshToken") == "keep-me"
    x_oauth.TOKENS.clear()
