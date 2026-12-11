"""
Direct LinkedIn publishing: request shape, local scheduling, failure handling, and
the no-double-post guarantees. LinkedIn is faked with httpx.MockTransport.

    cd backend && pytest -q tests/test_linkedin_publisher.py
"""
import asyncio
import datetime as dt
import json
import os

os.environ.setdefault("SOCIAL_AUTOPILOT_LOOP", "false")

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.agents import publisher as publisher_mod  # noqa: E402
from app.agents import social_ops, store  # noqa: E402
from app.agents.config import store as config_store  # noqa: E402
from app.agents.publisher import (  # noqa: E402
    DryRunPublisher, LinkedInPublisher, PostizPublisher, escape_little_text, set_publisher,
)
from app.main import app  # noqa: E402

client = TestClient(app)
client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"})
BASE = "/api/admin/agents"
AUTHOR = "urn:li:person:abc123"


class FakeLinkedIn:
    def __init__(self):
        self.requests = []
        self.next_status = 201
        self.raise_exc = None
        self.counter = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.raise_exc:
            raise self.raise_exc
        if self.next_status != 201:
            return httpx.Response(self.next_status, text='{"message":"nope"}')
        self.counter += 1
        return httpx.Response(201, headers={"x-restli-id": f"urn:li:share:{7000 + self.counter}"})


@pytest.fixture
def linkedin():
    fake = FakeLinkedIn()
    set_publisher(LinkedInPublisher("li-token", AUTHOR, transport=httpx.MockTransport(fake)))
    yield fake
    set_publisher(DryRunPublisher())


@pytest.fixture(autouse=True)
def clean_state():
    store.POSTS.clear()
    config_store.reset("social")
    yield
    config_store.reset("social")


def _draft(variants):
    r = client.post(f"{BASE}/social/generate-post",
                    json={"brief": next(iter(variants.values())), "platforms": list(variants)})
    assert r.status_code == 200, r.text
    return r.json()


def _approve(post_id, **body):
    return client.post(f"{BASE}/social/posts/{post_id}/approve", json=body)


# ── Request shape ───────────────────────────────────────────

def test_escape_little_text_reserved_characters():
    assert escape_little_text("a#b_c (x) @y [z] {w} *v* ~u| <t> \\") == \
        "a\\#b\\_c \\(x\\) \\@y \\[z\\] \\{w\\} \\*v\\* \\~u\\| \\<t\\> \\\\"
    assert escape_little_text("plain text, no markup.") == "plain text, no markup."


def test_publish_now_posts_to_linkedin_rest_api(linkedin):
    post = _draft({"linkedin": "Ship it #builders https://projectpretzel.org/x"})
    r = _approve(post["id"], publishNow=True, variants={"linkedin": "Ship it #builders https://projectpretzel.org/x"})
    assert r.status_code == 200, r.text
    out = r.json()

    req = linkedin.requests[-1]
    assert req.method == "POST" and str(req.url) == "https://api.linkedin.com/rest/posts"
    assert req.headers["authorization"] == "Bearer li-token"
    assert req.headers["linkedin-version"] == "202611"
    assert req.headers["x-restli-protocol-version"] == "2.0.0"
    body = json.loads(req.content)
    assert body["author"] == AUTHOR
    assert body["visibility"] == "PUBLIC" and body["lifecycleState"] == "PUBLISHED"
    assert body["distribution"]["feedDistribution"] == "MAIN_FEED"
    # UTM-tagged link and hashtag survive, escaped for little text.
    assert "\\#builders" in body["commentary"]
    assert "utm\\_source=linkedin" in body["commentary"]

    assert out["status"] == "published"
    assert out["externalIds"] == {"linkedin": "urn:li:share:7001"}
    assert out["releaseUrls"]["linkedin"] == "https://www.linkedin.com/feed/update/urn:li:share:7001"
    assert out["publisher"] == "linkedin" and out["dryRun"] is False


def test_other_platforms_are_skipped_not_sent(linkedin):
    post = _draft({"twitter": "short one", "linkedin": "longer one"})
    out = _approve(post["id"], publishNow=True).json()
    assert out["status"] == "published"
    assert out["skippedPlatforms"]["twitter"].startswith("the direct publisher only posts to LinkedIn")
    assert len(linkedin.requests) == 1


def test_twitter_only_post_is_refused(linkedin):
    post = _draft({"twitter": "x only"})
    r = _approve(post["id"])
    assert r.status_code == 422 and "Nothing to publish" in r.json()["detail"]
    assert linkedin.requests == []


# ── Local scheduling (LinkedIn has no scheduling API) ───────

def test_scheduled_post_waits_then_publish_due_sends_it(linkedin):
    post = _draft({"linkedin": "later please"})
    when = (store.now() + dt.timedelta(hours=2)).replace(microsecond=0)
    out = _approve(post["id"], scheduledFor=when.isoformat()).json()
    assert out["status"] == "scheduled" and out["localSchedule"] is True
    assert linkedin.requests == []  # nothing sent at approval time
    assert social_ops.next_local_due() == when

    assert asyncio.run(social_ops.publish_due()) == 0  # not due yet
    social_ops.get_post(post["id"])["scheduledFor"] = (store.now() - dt.timedelta(minutes=1)).isoformat()
    assert asyncio.run(social_ops.publish_due()) == 1
    sent = social_ops.get_post(post["id"])
    assert sent["status"] == "published" and sent["externalIds"]["linkedin"].startswith("urn:li:share:")
    assert asyncio.run(social_ops.publish_due()) == 0  # never sent twice
    assert len(linkedin.requests) == 1


def test_default_approve_uses_next_slot_locally(linkedin):
    post = _draft({"linkedin": "slot me"})
    out = _approve(post["id"]).json()
    assert out["status"] == "scheduled" and out["localSchedule"] is True
    assert dt.datetime.fromisoformat(out["scheduledFor"]) > store.now()


def test_cancel_a_locally_scheduled_post(linkedin):
    post = _draft({"linkedin": "never mind"})
    _approve(post["id"])
    r = client.post(f"{BASE}/social/posts/{post['id']}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    social_ops.get_post(post["id"])["scheduledFor"] = store.now().isoformat()
    assert asyncio.run(social_ops.publish_due()) == 0
    assert linkedin.requests == []


def test_publish_due_is_a_noop_for_remote_schedulers():
    set_publisher(PostizPublisher("k", "https://postiz.test/public/v1", {}, False,
                                  transport=httpx.MockTransport(lambda r: httpx.Response(500))))
    try:
        store.POSTS.insert(0, {"id": "post-x", "status": "scheduled", "localSchedule": True,
                               "scheduledFor": store.now().isoformat(), "variants": {"linkedin": "x"}})
        assert asyncio.run(social_ops.publish_due()) == 0
    finally:
        set_publisher(DryRunPublisher())


# ── Failures ────────────────────────────────────────────────

@pytest.mark.parametrize("status,needle", [
    (401, "expired or revoked"),
    (403, "w_member_social"),
    (426, "LINKEDIN_API_VERSION"),
    (429, "rate limit"),
    (422, "LinkedIn 422"),
])
def test_api_errors_fail_the_post_with_a_useful_message(linkedin, status, needle):
    linkedin.next_status = status
    post = _draft({"linkedin": "will fail"})
    r = _approve(post["id"], publishNow=True)
    assert r.status_code in (429, 502, 504)
    stored = social_ops.get_post(post["id"])
    assert stored["status"] == "failed" and needle in stored["error"]
    assert not stored.get("outcomeUnknown")
    # Failed posts can be retried once fixed.
    linkedin.next_status = 201
    assert _approve(post["id"], publishNow=True).json()["status"] == "published"


def test_timeout_after_send_is_marked_unknown_and_not_retried(linkedin):
    linkedin.raise_exc = httpx.ReadTimeout("slow")
    post = _draft({"linkedin": "did it go?"})
    _approve(post["id"])
    social_ops.get_post(post["id"])["scheduledFor"] = store.now().isoformat()
    assert asyncio.run(social_ops.publish_due()) == 0
    stored = social_ops.get_post(post["id"])
    assert stored["status"] == "failed" and stored["outcomeUnknown"] is True
    assert "check the page before retrying" in stored["error"]
    linkedin.raise_exc = None
    assert asyncio.run(social_ops.publish_due()) == 0  # the loop never re-sends it
    assert len(linkedin.requests) == 1


def test_connect_error_is_safe_to_retry(linkedin):
    linkedin.raise_exc = httpx.ConnectError("dns")
    post = _draft({"linkedin": "offline"})
    _approve(post["id"], publishNow=True)
    stored = social_ops.get_post(post["id"])
    assert stored["status"] == "failed" and not stored.get("outcomeUnknown")


def test_crash_mid_publish_restores_as_failed_not_resent(linkedin, tmp_path, monkeypatch):
    monkeypatch.setenv("SOCIAL_STATE_PATH", str(tmp_path / "state.json"))
    store.POSTS.insert(0, {"id": "post-900", "status": "publishing", "localSchedule": True,
                           "scheduledFor": store.now().isoformat(), "variants": {"linkedin": "x"}})
    social_ops.persist()
    store.POSTS.clear()
    social_ops.restore()
    stored = social_ops.get_post("post-900")
    assert stored["status"] == "failed" and stored["outcomeUnknown"] is True
    assert asyncio.run(social_ops.publish_due()) == 0
    assert linkedin.requests == []


def test_cannot_cancel_while_publishing(linkedin):
    store.POSTS.insert(0, {"id": "post-901", "status": "publishing", "variants": {"linkedin": "x"}})
    r = client.post(f"{BASE}/social/posts/post-901/cancel")
    assert r.status_code == 409


# ── Status + selection ──────────────────────────────────────

def test_status_reports_author_and_token_expiry():
    soon = dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=3)
    pub = LinkedInPublisher("t", "abc123", expires_at=soon)
    s = asyncio.run(pub.status())
    assert s["provider"] == "linkedin" and s["author"] == "urn:li:person:abc123"
    assert s["ok"] is True and "expires in" in s["reason"]
    expired = asyncio.run(LinkedInPublisher("t", AUTHOR, expires_at=soon - dt.timedelta(days=10)).status())
    assert expired["ok"] is False and "expired" in expired["reason"]
    org = LinkedInPublisher("t", "urn:li:organization:42")
    assert asyncio.run(org.channels())[0]["provider"] == "linkedin-organization"


def test_linkedin_is_opt_in(monkeypatch):
    monkeypatch.setattr(publisher_mod, "_publisher", None)
    monkeypatch.delenv("SOCIAL_PUBLISHER", raising=False)
    monkeypatch.delenv("POSTIZ_API_KEY", raising=False)
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "already-here-for-the-feed")
    monkeypatch.setenv("LINKEDIN_PERSON_URN", AUTHOR)
    assert publisher_mod.get_publisher().name == "dry-run"

    monkeypatch.setattr(publisher_mod, "_publisher", None)
    monkeypatch.setenv("SOCIAL_PUBLISHER", "linkedin")
    monkeypatch.setenv("LINKEDIN_API_VERSION", "202612")
    pub = publisher_mod.get_publisher()
    assert pub.name == "linkedin" and pub.author == AUTHOR and pub._version == "202612"

    monkeypatch.setattr(publisher_mod, "_publisher", None)
    monkeypatch.setenv("LINKEDIN_AUTHOR_URN", "urn:li:organization:42")
    assert publisher_mod.get_publisher().author == "urn:li:organization:42"

    monkeypatch.setattr(publisher_mod, "_publisher", None)
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "")
    assert publisher_mod.get_publisher().name == "dry-run"
    monkeypatch.setattr(publisher_mod, "_publisher", None)
