"""
Social publishing + autopilot tests. Postiz is faked with an httpx MockTransport,
so these check the exact request shape we send, with no network.

    cd backend && pytest -q tests/test_social_publishing.py
"""
import asyncio
import json
import os

os.environ["SOCIAL_AUTOPILOT_LOOP"] = "false"
os.environ["POSTIZ_WEBHOOK_SECRET"] = "hook-secret"

import httpx  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.agents import runtime, social_ops, store  # noqa: E402
from app.agents.config import store as config_store  # noqa: E402
from app.agents.publisher import DryRunPublisher, PostizPublisher, set_publisher, text_to_html  # noqa: E402
from app.main import app  # noqa: E402

client = TestClient(app)
assert client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"}).status_code == 200
BASE = "/api/admin/agents"

INTEGRATIONS = [
    {"id": "ch-x", "name": "Pretzel X", "identifier": "x", "picture": "", "disabled": False},
    {"id": "ch-li-me", "name": "Founder", "identifier": "linkedin", "picture": "", "disabled": False},
    {"id": "ch-li-page", "name": "Project Pretzel", "identifier": "linkedin-page", "picture": "", "disabled": False},
    {"id": "ch-ig", "name": "pretzel.ig", "identifier": "instagram", "picture": "", "disabled": False},
]


class FakePostiz:
    def __init__(self):
        self.calls = []
        self.fail_create = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, request.url.path, body, request.headers.get("authorization")))
        if request.url.path.endswith("/integrations"):
            return httpx.Response(200, json=INTEGRATIONS)
        if request.method == "POST" and request.url.path.endswith("/posts"):
            if self.fail_create:
                return httpx.Response(400, json={"msg": self.fail_create})
            return httpx.Response(200, json=[{"postId": f"pz-{p['integration']['id']}", "integration": p["integration"]["id"]}
                                             for p in body["posts"]])
        if request.method == "DELETE":
            return httpx.Response(200, json={"error": False})
        if request.method == "GET" and request.url.path.endswith("/posts"):
            return httpx.Response(200, json={"posts": [
                {"id": "pz-ch-x", "state": "PUBLISHED", "releaseURL": "https://x.com/projectpretzel/status/1"},
                {"id": "pz-ch-li-page", "state": "PUBLISHED", "releaseURL": "https://linkedin.com/feed/update/1"},
            ]})
        return httpx.Response(404)


@pytest.fixture
def postiz():
    fake = FakePostiz()
    set_publisher(PostizPublisher("key-123", "https://postiz.test/public/v1", {}, False,
                                  transport=httpx.MockTransport(fake)))
    yield fake
    set_publisher(DryRunPublisher())


@pytest.fixture(autouse=True)
def clean_state():
    store.POSTS.clear()
    config_store.reset("social")
    social_ops.AUTOPILOT_STATE.update({"topicIndex": 0, "topicPosts": {}, "lastRunAt": None, "lastResult": None})
    yield
    config_store.reset("social")


def _draft(text_by_platform, **extra):
    r = client.post(f"{BASE}/social/generate-post",
                    json={"brief": next(iter(text_by_platform.values())), "platforms": list(text_by_platform)})
    assert r.status_code == 200, r.text
    post = r.json()
    post.update(extra)
    return post


# ── Link tracking ───────────────────────────────────────────

def test_utm_tags_only_our_domains_and_is_idempotent():
    text = "Read https://projectpretzel.org/blog/x. Also https://example.com/a and https://app.pretzelknot.com/?ref=1"
    once = social_ops.tag_links(text, platform="twitter", post_id="post-9", campaign="launch",
                                domains=["projectpretzel.org", "pretzelknot.com"])
    assert "https://projectpretzel.org/blog/x?utm_source=twitter&utm_medium=social&utm_campaign=launch&utm_content=post-9." in once
    assert "https://example.com/a " in once  # third-party link untouched
    assert "ref=1&utm_source=twitter" in once  # subdomain + existing query kept
    assert social_ops.tag_links(once, platform="twitter", post_id="post-9", campaign="launch",
                                domains=["projectpretzel.org"]) == once


def test_generated_posts_carry_tracked_links_and_metadata():
    post = _draft({"linkedin": "New guide: https://projectpretzel.org/guide"})
    assert "utm_content=" + post["id"] in post["variants"]["linkedin"]
    assert post["origin"] == "operator" and post["createdAt"] and post["trackedLinks"]


def test_x_length_counts_links_as_23():
    long_url = "https://projectpretzel.org/" + "a" * 300
    assert social_ops.counted_length("twitter", "hi " + long_url) == 3 + 23
    assert social_ops.counted_length("linkedin", "hi " + long_url) > 300


def test_text_to_html_escapes_and_keeps_lines():
    assert text_to_html("a < b\n\nnext") == "<p>a &lt; b</p><p></p><p>next</p>"


# ── Dry run (no POSTIZ_API_KEY) ─────────────────────────────

def test_dry_run_approve_is_explicit_about_not_sending():
    assert client.get(f"{BASE}/social/publisher").json()["live"] is False
    post = _draft({"twitter": "Hello builders"})
    r = client.post(f"{BASE}/social/posts/{post['id']}/approve", json={})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "scheduled" and body["dryRun"] is True and body["scheduledFor"]


# ── Postiz rail ─────────────────────────────────────────────

def test_approve_sends_postiz_shape_and_prefers_company_page(postiz):
    post = _draft({"twitter": "Tip for supers", "linkedin": "Longer tip for supers\nsecond line"})
    r = client.post(f"{BASE}/social/posts/{post['id']}/approve",
                    json={"scheduledFor": "2030-01-02T15:00:00Z",
                          "variants": {"twitter": "Tip for supers", "linkedin": "Longer tip for supers\nsecond line"}})
    assert r.status_code == 200, r.text
    approved = r.json()
    assert approved["externalIds"] == {"twitter": "pz-ch-x", "linkedin": "pz-ch-li-page"}
    assert approved["dryRun"] is False

    method, path, body, auth = next(c for c in postiz.calls if c[0] == "POST")
    assert path == "/public/v1/posts" and auth == "key-123"
    assert body["type"] == "schedule" and body["date"] == "2030-01-02T15:00:00Z"
    assert body["shortLink"] is False and body["tags"] == []
    by_id = {p["integration"]["id"]: p for p in body["posts"]}
    assert by_id["ch-x"]["settings"] == {"__type": "x", "who_can_reply_post": "everyone"}
    assert by_id["ch-li-page"]["settings"] == {"__type": "linkedin-page"}
    assert by_id["ch-li-page"]["value"][0]["content"] == "<p>Longer tip for supers</p><p>second line</p>"


def test_publish_now_and_instagram_without_media_is_skipped(postiz):
    post = _draft({"twitter": "Now!", "instagram": "pic post"})
    r = client.post(f"{BASE}/social/posts/{post['id']}/approve", json={"publishNow": True})
    assert r.status_code == 200
    assert r.json()["skippedPlatforms"] == {"instagram": "instagram needs an image or video"}
    body = next(c[2] for c in postiz.calls if c[0] == "POST")
    assert body["type"] == "now" and len(body["posts"]) == 1


def test_postiz_validation_error_marks_post_failed(postiz):
    postiz.fail_create = "post is too long, please fix it"
    post = _draft({"twitter": "x"})
    r = client.post(f"{BASE}/social/posts/{post['id']}/approve", json={})
    assert r.status_code == 502 and "too long" in r.json()["detail"]
    assert client.get(f"{BASE}/social/posts?status=failed").json()[0]["id"] == post["id"]
    postiz.fail_create = None  # failed posts can be retried
    assert client.post(f"{BASE}/social/posts/{post['id']}/approve", json={}).status_code == 200


def test_edits_are_rescreened_and_double_approve_rejected(postiz):
    post = _draft({"twitter": "clean"})
    r = client.post(f"{BASE}/social/posts/{post['id']}/approve",
                    json={"variants": {"twitter": "We guarantee results"}})
    assert r.json()["flaggedWords"] == ["guarantee"]
    assert client.post(f"{BASE}/social/posts/{post['id']}/approve", json={}).status_code == 409


def test_webhook_and_sync_mark_published(postiz):
    post = _draft({"twitter": "a", "linkedin": "b"})
    client.post(f"{BASE}/social/posts/{post['id']}/approve", json={})

    hook = "/api/hooks/postiz"
    assert client.post(hook, json=[]).status_code == 403
    assert client.post(hook + "?token=wrong", json=[]).status_code == 403
    r = client.post(hook + "?token=hook-secret", json=[
        {"id": "pz-ch-x", "state": "PUBLISHED", "releaseURL": "https://x.com/projectpretzel/status/1",
         "integration": {"id": "ch-x", "providerIdentifier": "x"}}])
    assert r.json() == {"changed": 1}
    mid = client.get(f"{BASE}/social/posts").json()[0]
    assert mid["status"] == "scheduled"  # LinkedIn not out yet
    assert mid["releaseUrls"]["twitter"].startswith("https://x.com/")

    assert client.post(f"{BASE}/social/sync").json()["changed"] >= 1
    done = client.get(f"{BASE}/social/posts").json()[0]
    assert done["status"] == "published" and done["publishedAt"]
    acts = client.get(f"{BASE}/activity?agent_type=social").json()
    assert any(a["action"] == "Published post" for a in acts)


def test_cancel_deletes_group_in_postiz(postiz):
    post = _draft({"twitter": "a"})
    client.post(f"{BASE}/social/posts/{post['id']}/approve", json={})
    r = client.post(f"{BASE}/social/posts/{post['id']}/cancel")
    assert r.json()["status"] == "cancelled"
    assert ("DELETE", "/public/v1/posts/pz-ch-x") in [(c[0], c[1]) for c in postiz.calls]


def test_channels_endpoint_maps_platforms(postiz):
    chans = client.get(f"{BASE}/social/channels").json()
    assert {c["platform"] for c in chans} == {"twitter", "linkedin", "instagram"}
    status = client.get(f"{BASE}/social/publisher").json()
    assert status["ok"] and status["connectedPlatforms"] == ["instagram", "linkedin", "twitter"]


# ── Autopilot ───────────────────────────────────────────────

def test_autopilot_off_by_default_and_force_queues_for_approval():
    assert client.post(f"{BASE}/social/autopilot/run?force=false").json()["reason"] == "autopilot is off"
    r = client.post(f"{BASE}/social/autopilot/run").json()
    assert r["action"] == "queued"
    post = client.get(f"{BASE}/social/posts").json()[0]
    assert post["origin"] == "autopilot" and post["status"] == "draft"


def test_autopilot_respects_quota_and_spacing():
    client.put(f"{BASE}/settings/social", json={"autopilot": {"enabled": True, "postsPerWeek": 2}})
    assert client.post(f"{BASE}/social/autopilot/run?force=false").json()["action"] == "queued"
    assert "too soon" in client.post(f"{BASE}/social/autopilot/run?force=false").json()["reason"]
    # partial nested patch kept the other autopilot fields
    cfg = client.get(f"{BASE}/settings/social").json()["autopilot"]
    assert cfg["postsPerWeek"] == 2 and cfg["platforms"] == ["twitter", "linkedin"]


def test_autopilot_never_auto_publishes_template_output(postiz):
    client.put(f"{BASE}/settings/social", json={"publishMode": "auto", "autopilot": {"enabled": True}})
    r = client.post(f"{BASE}/social/autopilot/run").json()
    assert r["action"] == "queued" and "template" in r["reason"]
    assert not any(c[0] == "POST" for c in postiz.calls)


def test_autopilot_auto_mode_schedules_clean_model_posts(postiz, monkeypatch):
    client.put(f"{BASE}/settings/social", json={"publishMode": "auto", "autopilot": {"enabled": True}})
    from app.agents import review

    async def passing_critic(kind, draft, **kw):
        return {"passed": True, "score": 92, "unsupportedClaims": [], "issues": [], "model": "m"}

    monkeypatch.setattr(review, "critic", passing_critic)

    async def fake_generate(brief, platforms, post_type, campaign_id, **kw):
        post = {"id": store.new_id("post"), "platforms": platforms, "type": post_type,
                "variants": {p: f"{brief} https://projectpretzel.org" for p in platforms}, "hashtags": [],
                "flaggedWords": [], "status": "draft", "campaignId": None, "origin": "autopilot",
                "createdAt": store.now().isoformat(), "source": "claude", "model": "m"}
        store.POSTS.insert(0, post)
        return post

    monkeypatch.setattr(runtime, "generate_post", fake_generate)
    r = client.post(f"{BASE}/social/autopilot/run").json()
    assert r["action"] == "scheduled", r
    sent = next(c[2] for c in postiz.calls if c[0] == "POST")
    assert sent["type"] == "schedule"
    assert "utm_source=linkedin" in json.dumps(sent)
    x_posts = [p for p in sent["posts"] if p["settings"]["__type"] == "x"]
    assert x_posts and "projectpretzel.org" not in json.dumps(x_posts)  # No links on X


def test_next_slot_skips_taken_hours():
    cfg = config_store.get("social")
    first = social_ops.next_slot(cfg)
    store.POSTS.insert(0, {"id": "p-taken", "status": "scheduled", "scheduledFor": first.isoformat()})
    second = social_ops.next_slot(cfg)
    assert second > first and second.hour in cfg.autopilot.postingHoursUtc


def test_attribution_degrades_without_db():
    r = client.get(f"{BASE}/social/attribution").json()
    assert r["connected"] is False and r["rows"] == []


def test_settings_validation_for_new_fields():
    assert client.put(f"{BASE}/settings/social", json={"publishMode": "yolo"}).status_code == 422
    assert client.put(f"{BASE}/settings/social", json={"autopilot": {"platforms": ["myspace"]}}).status_code == 422
    assert client.put(f"{BASE}/settings/social", json={"utmCampaign": "bad value!"}).status_code == 422


# ── Auth boundary for the publishing surface ───────────────

def test_publishing_routes_need_a_session_but_webhook_does_not():
    anon = TestClient(app)
    for path in ("/api/admin/agents/social/posts", "/api/admin/agents/social/publisher", "/api/admin/agents/social/autopilot"):
        assert anon.get(path).status_code == 401, path
    assert anon.post("/api/admin/agents/social/autopilot/run").status_code == 401
    assert anon.post("/api/hooks/postiz?token=hook-secret", json=[]).json() == {"changed": 0}
    assert anon.post("/api/hooks/postiz?token=nope", json=[]).status_code == 403


def test_approver_comes_from_session_not_body():
    post = _draft({"twitter": "hi"})
    r = client.post(f"{BASE}/social/posts/{post['id']}/approve", json={"approvedBy": "ceo@evil.com"})
    assert r.status_code == 200 and r.json()["approvedBy"] == "admin@example.com"


# ── Persistence across restarts (Railway volume) ───────────

def test_queue_and_autopilot_state_survive_a_restart(tmp_path, monkeypatch):
    from app.agents import social_state

    state_file = tmp_path / "social-state.json"
    monkeypatch.setenv("SOCIAL_STATE_PATH", str(state_file))

    draft = _draft({"twitter": "keep me", "linkedin": "keep me"})
    scheduled = _draft({"twitter": "ship me"})
    client.post(f"{BASE}/social/posts/{scheduled['id']}/approve", json={})
    social_ops.AUTOPILOT_STATE["topicIndex"] = 3
    social_ops.persist()
    assert state_file.exists()

    # Simulate a redeploy: wipe memory and the id counter, then restore.
    store.POSTS.clear()
    social_ops.AUTOPILOT_STATE.update({"topicIndex": 0, "topicPosts": {}, "lastRunAt": None, "lastResult": None})
    import itertools
    store._ids = itertools.count(1)
    assert social_ops.restore() == 2

    by_id = {p["id"]: p for p in store.POSTS}
    assert by_id[draft["id"]]["status"] == "draft"
    assert by_id[scheduled["id"]]["status"] == "scheduled"
    assert social_ops.AUTOPILOT_STATE["topicIndex"] == 3
    # New ids never collide with restored ones (UTM links carry the post id).
    fresh = _draft({"twitter": "new one"})
    assert fresh["id"] not in (draft["id"], scheduled["id"])
    assert social_ops.autopilot_status()["persistent"] is True


def test_state_is_memory_only_without_a_volume(monkeypatch):
    from app.agents import social_state

    monkeypatch.delenv("SOCIAL_STATE_PATH", raising=False)
    monkeypatch.delenv("AGENT_CONFIG_PATH", raising=False)
    assert social_state.persistent() is False
    social_ops.persist()  # no-op, no error
    assert social_ops.restore() == 0


def test_state_file_defaults_next_to_agent_config(tmp_path, monkeypatch):
    from app.agents import social_state

    monkeypatch.delenv("SOCIAL_STATE_PATH", raising=False)
    monkeypatch.setenv("AGENT_CONFIG_PATH", str(tmp_path / "agent-config.json"))
    assert social_state._path() == tmp_path / "social-state.json"


# ── Over-long posts are rewritten, never cut off ────────────

class _FakeLLM:
    available = True

    def __init__(self, *datas):
        self.datas, self.calls = list(datas), []

    async def generate(self, **kw):
        from app.agents.llm import LLMResult

        self.calls.append(kw)
        return LLMResult(text="", model="m", source="claude", data=self.datas.pop(0))


LONG = "Change orders get lost between email, text and paper. " * 8  # ~440 chars


def test_over_long_variant_is_rewritten_shorter_not_sliced(monkeypatch):
    short = "Change orders get lost between email, text and paper. Keep one record per job."
    fake = _FakeLLM({"variants": {"twitter": LONG, "linkedin": LONG}, "hashtags": []},
                    {"variants": {"twitter": short}})
    monkeypatch.setattr(runtime, "get_llm", lambda: fake)
    post = asyncio.run(runtime.generate_post("change orders", ["twitter", "linkedin"], "educational", None))
    assert post["variants"]["twitter"] == short and post["shortened"] == ["twitter"]
    assert post["status"] == "draft" and post["overLimit"] == []
    assert post["variants"]["linkedin"].startswith(LONG.strip())  # within its limit: untouched
    assert "252 characters" in fake.calls[1]["prompt"] or 'limit="252"' in fake.calls[1]["prompt"]


def test_still_too_long_after_the_rewrite_waits_for_a_human(monkeypatch):
    fake = _FakeLLM({"variants": {"twitter": LONG}, "hashtags": []}, {"variants": {"twitter": LONG}})
    monkeypatch.setattr(runtime, "get_llm", lambda: fake)
    post = asyncio.run(runtime.generate_post("change orders", ["twitter"], "educational", None))
    assert post["variants"]["twitter"] == LONG.strip() or post["variants"]["twitter"] == LONG
    assert post["status"] == "needs_review" and post["overLimit"] == ["twitter"]
    with pytest.raises(runtime.AgentRuntimeError):  # and it can't be approved as is
        asyncio.run(social_ops.approve_post(post["id"]))


def test_each_autopilot_topic_rotates_through_post_types():
    client.put(f"{BASE}/settings/social", json={"autopilot": {"topics": [f"topic {i}" for i in range(4)]}})
    store.CAMPAIGNS[:] = [c for c in store.CAMPAIGNS if c.get("status") != "active"]
    for _ in range(16):
        asyncio.run(social_ops.autopilot_tick(force=True))
    types = {}
    for p in store.POSTS:
        types.setdefault(p["brief"], set()).add(p["type"])
    # 4 topics x 4 rounds: every topic gets every type (before, topic i was always type i).
    assert all(t == set(social_ops._POST_TYPES) for t in types.values()), types
