"""Connections, X publishing, engagement, campaigns and the cold email engine."""
import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agents import campaigns, engagement, gmail_tickets, publisher, sales_ops, store
from app.agents.config import store as config_store
from app.main import app

client = TestClient(app)
assert client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"}).status_code == 200
BASE = "/api/admin/agents"


def run(coro):
    return asyncio.run(coro)


# ── Connections ─────────────────────────────────────────────────────────────

def test_connections_report_status_never_values(monkeypatch):
    monkeypatch.setenv("LINKEDIN_ACCESS_TOKEN", "super-secret-token-value")
    monkeypatch.setenv("TWITTER_BEARER_TOKEN", "another-secret")
    monkeypatch.setenv("TWITTER_USERNAME", "projectpretzel")
    monkeypatch.setattr(engagement, "_last_sync", 1e18)  # no network in tests
    body = client.get(f"{BASE}/integrations").json()
    raw = json.dumps(body)
    assert "super-secret-token-value" not in raw and "another-secret" not in raw
    by_id = {c["id"]: c for c in body["connections"]}
    assert {"anthropic", "gmail", "linkedin", "x", "postiz", "outreach", "pretzel_db"} <= set(by_id)
    li = by_id["linkedin"]
    assert li["status"] == "partial"  # token but no author / publishing off: says exactly what's missing
    assert {"name": "LINKEDIN_ACCESS_TOKEN", "set": True} in li["env"]
    assert by_id["x"]["status"] == "partial" and "Connect X account" in by_id["x"]["detail"]


# ── Publishing rails ────────────────────────────────────────────────────────

def _x_transport(seen, status=201):
    def handler(req: httpx.Request):
        seen.append(req)
        return httpx.Response(status, json={"data": {"id": "1799", "text": "hi"}})
    return httpx.MockTransport(handler)


def test_x_publisher_signs_with_oauth1_and_returns_the_url():
    seen = []
    xp = publisher.XPublisher("ck", "cs", "tok", "ts", username="projectpretzel", transport=_x_transport(seen))
    res = run(xp.publish({"twitter": "Hello builders"}, None, True))
    assert res["externalIds"] == {"twitter": "1799"} and res["published"]
    assert res["releaseUrls"]["twitter"] == "https://x.com/projectpretzel/status/1799"
    auth = seen[0].headers["Authorization"]
    assert auth.startswith("OAuth ") and 'oauth_signature_method="HMAC-SHA1"' in auth
    assert json.loads(seen[0].content) == {"text": "Hello builders"}


def test_x_publisher_explains_a_read_only_app():
    xp = publisher.XPublisher("ck", "cs", "tok", "ts", transport=_x_transport([], status=403))
    with pytest.raises(publisher.PublishError) as exc:
        run(xp.publish({"twitter": "x"}, None, True))
    assert "Read and Write" in str(exc.value)


class _Rail:
    def __init__(self, platform, fail=False):
        self.platforms, self.label, self.fail = {platform}, f"{platform} (direct)", fail

    async def publish(self, variants, when, now, media=None):
        p = next(iter(variants))
        if self.fail:
            raise publisher.PublishError(f"{p} down", 502)
        return {"externalIds": {p: f"id-{p}"}, "releaseUrls": {p: f"https://{p}/1"}, "skipped": {}}

    async def status(self):
        return {"ok": True, "reason": None}


def test_direct_publisher_records_a_partial_failure_without_failing_the_post():
    d = publisher.DirectPublisher([_Rail("linkedin"), _Rail("twitter", fail=True)])
    res = run(d.publish({"linkedin": "a", "twitter": "b", "instagram": "c"}, None, True))
    assert res["externalIds"] == {"linkedin": "id-linkedin"}
    assert res["skipped"]["twitter"].startswith("failed:") and "instagram" in res["skipped"]
    with pytest.raises(publisher.PublishError):
        run(publisher.DirectPublisher([_Rail("twitter", fail=True)]).publish({"twitter": "b"}, None, True))


@pytest.mark.parametrize("value,expected", [("linkedin", ["linkedin"]), ("linkedin,x", ["linkedin", "twitter"]),
                                            ("direct", ["linkedin", "twitter"]), ("postiz", ["postiz"]), ("", [])])
def test_publisher_choice(monkeypatch, value, expected):
    monkeypatch.setenv("SOCIAL_PUBLISHER", value)
    assert publisher.publisher_choice() == expected


# ── Engagement ──────────────────────────────────────────────────────────────

@pytest.fixture
def x_mentions(monkeypatch):
    monkeypatch.setenv("TWITTER_BEARER_TOKEN", "b")
    monkeypatch.setenv("TWITTER_USERNAME", "projectpretzel")

    def handler(req: httpx.Request):
        if "/users/by/username/" in req.url.path:
            return httpx.Response(200, json={"data": {"id": "42"}})
        return httpx.Response(200, json={
            "data": [{"id": "900", "text": "@projectpretzel does this work for remodelers?", "author_id": "7",
                      "created_at": "2026-12-18T10:00:00Z", "public_metrics": {"like_count": 2}}],
            "includes": {"users": [{"id": "7", "username": "dana_builds", "name": "Dana"}]},
            "meta": {"newest_id": "900"}})

    monkeypatch.setattr(engagement, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(engagement, "_last_sync", 0.0)
    monkeypatch.setattr(engagement, "_backoff_until", 0.0)
    engagement.STATUS.update(userId=None, sinceId=None, lastError=None, lastErrorCode=None)
    store.ENGAGEMENT.clear()
    yield
    store.ENGAGEMENT.clear()
    engagement.STATUS.update(lastError=None, lastErrorCode=None)


def test_mentions_sync_draft_and_a_reply_needs_x_user_keys(x_mentions):
    body = client.post(f"{BASE}/social/engagement/sync").json()
    assert [i["userHandle"] for i in body["items"]] == ["@dana_builds"] and body["status"]["connected"]
    item = client.post(f"{BASE}/social/engagement/x-900/draft", json={}).json()
    assert item["status"] == "drafted" and len(item["draft"]) <= 280
    r = client.post(f"{BASE}/social/engagement/x-900/reply", json={"text": "Yes! DM us."})
    assert r.status_code == 503 and "Connect X account" in r.json()["detail"]
    # Syncing again doesn't duplicate.
    engagement._last_sync = 0.0
    assert len(client.post(f"{BASE}/social/engagement/sync").json()["items"]) == 1


def test_x_out_of_credits_reads_as_words_and_backs_off(x_mentions, monkeypatch):
    calls = []

    def broke(req: httpx.Request):
        calls.append(req.url.path)
        return httpx.Response(402, json={"billing_url": "https://console.x.com", "detail": "credits depleted",
                                         "status": 402, "title": "Payment Required",
                                         "type": "https://api.x.com/2/problems/credits-depleted"})

    monkeypatch.setattr(engagement, "_transport", httpx.MockTransport(broke))
    status = run(engagement.sync(force=True))
    assert status["lastErrorCode"] == 402
    assert "credits are used up" in status["lastError"] and "console.x.com" in status["lastError"]
    assert "{" not in status["lastError"]  # no raw JSON problem body on the dashboard
    # The 15-minute timer has passed, but X won't answer differently until someone tops up: stay quiet.
    monkeypatch.setattr(engagement, "_last_sync", 0.0)
    run(engagement.sync())
    assert len(calls) == 1
    # A person pressing Sync still gets a fresh answer.
    run(engagement.sync(force=True))
    assert len(calls) == 2


def test_other_x_errors_show_the_problem_detail_not_json(x_mentions, monkeypatch):
    monkeypatch.setattr(engagement, "_transport", httpx.MockTransport(
        lambda req: httpx.Response(503, json={"title": "Service Unavailable", "detail": "Try again later"})))
    status = run(engagement.sync(force=True))
    assert status["lastError"] == "X answered 503: Try again later"


# ── Campaigns ───────────────────────────────────────────────────────────────

def test_campaign_crud_generate_and_stats():
    r = client.post(f"{BASE}/social/campaigns", json={
        "name": "Winter remodel push", "goal": "40 contractor signups", "status": "active",
        "platforms": ["linkedin", "twitter"], "angles": ["Change orders in winter", "Getting paid faster"]})
    assert r.status_code == 200, r.text
    camp = r.json()
    assert camp["id"].startswith("winter-remodel-push") and camp["posts"] == 0 and camp["visits"] is None
    gen = client.post(f"{BASE}/social/campaigns/{camp['id']}/generate", json={"count": 2}).json()
    assert len(gen["posts"]) == 2 and all(p["campaignId"] == camp["id"] for p in gen["posts"])
    assert gen["campaign"]["awaitingApproval"] == 2
    assert "Change orders in winter" in gen["posts"][0]["brief"]
    assert client.put(f"{BASE}/social/campaigns/{camp['id']}", json={"platforms": ["myspace"]}).status_code == 422
    assert client.delete(f"{BASE}/social/campaigns/{camp['id']}").status_code == 200
    assert not any(c["id"] == camp["id"] for c in client.get(f"{BASE}/social/campaigns").json())


# ── Cold email ──────────────────────────────────────────────────────────────

class FakeGmailSend:
    def __init__(self):
        self.sent, self.thread_data = [], {}

    def users(self):
        return self

    def messages(self):
        return self

    def threads(self):
        return self

    def send(self, userId, body):
        self.sent.append(body)
        tid = body.get("threadId") or f"th{len(self.sent)}"
        return _Exec({"id": f"msg{len(self.sent)}", "threadId": tid})

    def get(self, userId, id, format=None, metadataHeaders=None):
        if id in self.thread_data:
            return _Exec(self.thread_data[id])
        return _Exec({"payload": {"headers": [{"name": "Message-ID", "value": f"<{id}@mail.gmail.com>"}]}})


class _Exec:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


@pytest.fixture
def outbound(monkeypatch, tmp_path):
    sales_ops.reset()
    for k in gmail_tickets.REQUIRED_ENV:
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("PUBLIC_API_URL", "https://api.test")
    monkeypatch.setenv("SALES_STATE_PATH", str(tmp_path / "sales.json"))
    fake = FakeGmailSend()
    monkeypatch.setattr(gmail_tickets, "_build_service", lambda: fake)
    monkeypatch.setattr(gmail_tickets, "sync", _noop_sync)
    gmail_tickets.STATUS.update(canSend=True, account="admin@projectpretzel.org")
    config_store.update("leadgen", {"outreach": {"postalAddress": "123 Main St, Austin, TX 78701",
                                                 "sendHoursUtc": list(range(24)), "sendDays": list(range(7))}})
    yield fake
    sales_ops.reset()
    config_store.reset("leadgen")
    gmail_tickets.STATUS.update(canSend=None, account=None)
    gmail_tickets.outreach_threads.clear()


async def _noop_sync(force=False):
    return gmail_tickets.STATUS


CSV = """First Name,Last Name,Email,Company,Title,Notes
Dana,Ruiz,Dana@RuizRemodel.com,Ruiz Remodeling,Owner,Runs 6 kitchen jobs at once
Bad,Row,not-an-email,Nowhere,,
Dana,Dup,dana@ruizremodel.com,Ruiz Remodeling,Owner,
"""


def test_import_dedupes_and_never_reimports_an_opt_out(outbound):
    r = client.post(f"{BASE}/leads/import", json={"source": "Austin remodelers list", "csv": CSV}).json()
    assert r["added"] == 1 and r["updated"] == 1 and r["skippedCount"] == 1
    lead = next(iter(store.LEADS.values()))
    assert lead["email"] == "dana@ruizremodel.com" and lead["name"] == "Dana Ruiz" and lead["company"] == "Ruiz Remodeling"
    client.post(f"{BASE}/sales/suppress", json={"email": "DANA@ruizremodel.com"})
    assert store.LEADS[lead["id"]]["unsubscribed"] is True
    again = client.post(f"{BASE}/leads/import", json={"source": "re-import", "leads": [{"email": "dana@ruizremodel.com"}]}).json()
    assert again["added"] == 0 and again["skipped"][0]["reason"] == "opted out earlier"


def test_compliance_blocks_sending_until_postal_address_is_set(outbound):
    config_store.update("leadgen", {"outreach": {"postalAddress": ""}})
    assert any("postal address" in b for b in sales_ops.send_blockers())
    config_store.update("leadgen", {"outreach": {"postalAddress": "123 Main St, Austin, TX"}})
    assert sales_ops.send_blockers() == []


def test_draft_approve_send_footer_headers_and_followup_threading(outbound):
    client.post(f"{BASE}/leads/import", json={"source": "list", "leads": [
        {"email": "lee@gcbuild.com", "name": "Lee Park", "company": "GC Build"}]})
    lead = next(iter(store.LEADS.values()))
    msg = client.post(f"{BASE}/sales/leads/{lead['id']}/draft", json={}).json()
    assert msg["touch"] == 1 and msg["status"] == "draft"
    sent = client.post(f"{BASE}/sales/messages/{msg['id']}/approve", json={"sendNow": True}).json()
    assert sent["status"] == "sent" and sent["threadId"] == "th1"
    import base64
    import email as email_lib
    raw = email_lib.message_from_bytes(base64.urlsafe_b64decode(outbound.sent[0]["raw"]))
    body = raw.get_payload(decode=True).decode()
    assert "123 Main St, Austin, TX 78701" in body and "https://api.test/api/hooks/unsubscribe?e=" in body
    assert raw["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click" and raw["List-Unsubscribe"].startswith("<https://api.test/")
    assert store.LEADS[lead["id"]]["stage"] == "contacted"
    assert "th1" in gmail_tickets.outreach_threads  # replies stay out of the support console
    # Touch 2 goes in the same thread, as a reply.
    follow = client.post(f"{BASE}/sales/leads/{lead['id']}/draft", json={}).json()
    assert follow["touch"] == 2 and follow["subject"].startswith("Re: ")
    client.post(f"{BASE}/sales/messages/{follow['id']}/approve", json={"sendNow": True})
    assert outbound.sent[1]["threadId"] == "th1"
    raw2 = email_lib.message_from_bytes(base64.urlsafe_b64decode(outbound.sent[1]["raw"]))
    assert raw2["In-Reply-To"] == "<msg1@mail.gmail.com>"


def test_daily_cap_is_enforced(outbound):
    config_store.update("leadgen", {"outreach": {"dailyCap": 1}})
    client.post(f"{BASE}/leads/import", json={"source": "list", "leads": [
        {"email": "a@one.com", "name": "A"}, {"email": "b@two.com", "name": "B"}]})
    ids = list(store.LEADS)
    m1 = client.post(f"{BASE}/sales/leads/{ids[0]}/draft", json={}).json()
    m2 = client.post(f"{BASE}/sales/leads/{ids[1]}/draft", json={}).json()
    assert client.post(f"{BASE}/sales/messages/{m1['id']}/approve", json={"sendNow": True}).status_code == 200
    r = client.post(f"{BASE}/sales/messages/{m2['id']}/approve", json={"sendNow": True})
    assert r.status_code == 429 and "Daily cap" in r.json()["detail"]


def test_replies_stop_the_sequence_and_opt_out_replies_suppress(outbound):
    client.post(f"{BASE}/leads/import", json={"source": "list", "leads": [
        {"email": "yes@prospect.com", "name": "Yes"}, {"email": "no@prospect.com", "name": "No"}]})
    for lead in list(store.LEADS.values()):
        m = client.post(f"{BASE}/sales/leads/{lead['id']}/draft", json={}).json()
        client.post(f"{BASE}/sales/messages/{m['id']}/approve", json={"sendNow": True})
    yes, no = list(store.LEADS.values())
    msg = lambda frm, snip: {"payload": {"headers": [{"name": "From", "value": frm}]}, "snippet": snip}  # noqa: E731
    outbound.thread_data[yes["sequence"]["threadId"]] = {"messages": [
        msg("Pretzel <admin@projectpretzel.org>", "hi"), msg("Yes <yes@prospect.com>", "Sure, send it over")]}
    outbound.thread_data[no["sequence"]["threadId"]] = {"messages": [
        msg("Pretzel <admin@projectpretzel.org>", "hi"), msg("No <no@prospect.com>", "Please unsubscribe me")]}
    assert run(sales_ops.check_replies()) == 2
    assert store.LEADS[yes["id"]]["stage"] == "responded" and store.LEADS[yes["id"]]["sequence"]["nextAt"] is None
    assert sales_ops.is_suppressed("no@prospect.com")


def test_unsubscribe_link_get_confirms_post_unsubscribes(outbound):
    e, t = sales_ops.encode_email("pat@roofing.co"), sales_ops.unsubscribe_token("pat@roofing.co")
    page = client.get(f"/api/hooks/unsubscribe?e={e}&t={t}")
    assert page.status_code == 200 and "<form" in page.text and not sales_ops.is_suppressed("pat@roofing.co")
    assert client.post(f"/api/hooks/unsubscribe?e={e}&t=forged").status_code == 400
    assert client.post(f"/api/hooks/unsubscribe?e={e}&t={t}").status_code == 200
    assert sales_ops.is_suppressed("pat@roofing.co")


def test_tick_scores_drafts_and_sends_in_auto_mode_only_claude_text(outbound):
    config_store.update("leadgen", {"outreach": {"enabled": True, "sendMode": "auto"}})
    client.post(f"{BASE}/leads/import", json={"source": "list", "leads": [{"email": "c@crew.com", "name": "C"}]})
    lead = next(iter(store.LEADS.values()))
    lead["score"] = 95
    res = run(sales_ops.tick())
    assert res["drafted"] == 1 and res["sent"] == 0  # template drafts are never auto-sent
    assert sales_ops.MESSAGES[0]["status"] == "draft"


def test_state_survives_restart(outbound):
    client.post(f"{BASE}/leads/import", json={"source": "list", "leads": [{"email": "keep@me.com", "name": "K"}]})
    sales_ops.suppress("gone@me.com", "test")
    saved = dict(store.LEADS)
    store.LEADS.clear()
    sales_ops.SUPPRESSED.clear()
    sales_ops.restore()
    assert set(store.LEADS) == set(saved) and sales_ops.is_suppressed("gone@me.com")


def test_sending_is_blocked_when_sales_state_is_not_persistent(outbound, monkeypatch):
    """Opt-outs and the daily cap live in the state file: no volume means no sending."""
    monkeypatch.delenv("SALES_STATE_PATH", raising=False)
    monkeypatch.delenv("AGENT_CONFIG_PATH", raising=False)
    monkeypatch.delenv("ALLOW_EPHEMERAL_SALES_STATE", raising=False)
    assert any("persistent storage" in b for b in sales_ops.send_blockers())
    # explicit dev/test escape hatch
    monkeypatch.setenv("ALLOW_EPHEMERAL_SALES_STATE", "true")
    assert not any("persistent storage" in b for b in sales_ops.send_blockers())


def test_reply_check_waits_until_our_own_gmail_account_is_known(outbound, monkeypatch):
    """After a restart our own sent message must not be mistaken for a prospect's reply."""
    import asyncio as _asyncio

    gmail_tickets.STATUS.update(account=None)
    monkeypatch.delenv("OUTREACH_FROM", raising=False)

    async def still_unknown(force=False):
        return gmail_tickets.STATUS

    monkeypatch.setattr(gmail_tickets, "sync", still_unknown)
    store.LEADS["l1"] = {"id": "l1", "email": "a@b.co", "stage": "contacted",
                         "sequence": {"threadId": "t1"}, "lastContactedAt": "2026-01-01T00:00:00"}
    monkeypatch.setattr(sales_ops, "_thread_inbound_blocking",
                        lambda tid, own: [{"from": "Us <admin@projectpretzel.org>", "snippet": "hello", "id": "m"}])
    assert _asyncio.run(sales_ops.check_replies()) == 0
    assert store.LEADS["l1"]["stage"] == "contacted"


# ── Cold email: replies are classified and always seen before a follow-up ───────

def _inbound_msg(frm, snippet, mid=""):
    return {"payload": {"headers": [{"name": "From", "value": frm}]}, "snippet": snippet, "id": mid}


def _send_first_touch(email, name="P"):
    client.post(f"{BASE}/leads/import", json={"source": "list", "leads": [{"email": email, "name": name}]})
    lead = next(l for l in store.LEADS.values() if l["email"] == email)
    m = client.post(f"{BASE}/sales/leads/{lead['id']}/draft", json={}).json()
    client.post(f"{BASE}/sales/messages/{m['id']}/approve", json={"sendNow": True})
    return store.LEADS[lead["id"]]


class _FakeLLM:
    available = True

    def __init__(self, *datas):
        self.datas, self.calls = list(datas), []

    async def generate(self, **kw):
        from app.agents.llm import LLMResult

        self.calls.append(kw)
        return LLMResult(text="", model="m", source="claude", data=self.datas.pop(0) if self.datas else {})


def test_reply_checks_put_due_follow_ups_first(outbound, monkeypatch):
    """45 contacted leads: the one whose follow-up is due is checked, even though 44 were emailed more recently."""
    now = store.now()
    for i in range(45):
        store.LEADS[f"l{i}"] = {"id": f"l{i}", "email": f"p{i}@x.co", "name": f"P{i}", "stage": "contacted",
                                "lastContactedAt": (now - sales_ops.dt.timedelta(minutes=45 - i)).isoformat(),
                                "sequence": {"touch": 1, "threadId": f"t{i}", "nextAt": (
                                    now + sales_ops.dt.timedelta(days=3)).isoformat()}}
    store.LEADS["l0"]["sequence"]["nextAt"] = (now - sales_ops.dt.timedelta(hours=1)).isoformat()  # oldest, due now

    def thread(tid, own):
        return [{"from": "P0 <p0@x.co>", "snippet": "Yes, send the walkthrough", "id": "r1"}] if tid == "t0" else []

    monkeypatch.setattr(sales_ops, "_thread_inbound_blocking", thread)
    assert run(sales_ops.check_replies()) == 1
    assert store.LEADS["l0"]["stage"] == "responded"
    # The rest rotate: never-checked leads come before ones checked a moment ago.
    checked = {l["id"] for l in store.LEADS.values() if l.get("replyCheckedAt")}
    assert len(checked) == 40 and "l0" in checked
    run(sales_ops.check_replies())
    assert all(l.get("replyCheckedAt") for l in store.LEADS.values() if l["stage"] == "contacted")


def test_follow_up_is_not_sent_when_the_prospect_already_answered(outbound):
    lead = _send_first_touch("reply@prospect.com")
    follow = client.post(f"{BASE}/sales/leads/{lead['id']}/draft", json={}).json()
    sales_ops.approve(follow["id"], by="t")
    outbound.thread_data[lead["sequence"]["threadId"]] = {"messages": [
        _inbound_msg("Pretzel <admin@projectpretzel.org>", "hi", "o1"),
        _inbound_msg("R <reply@prospect.com>", "Please take me off your list", "r1")]}
    with pytest.raises(sales_ops.AgentRuntimeError) as err:
        run(sales_ops.send_message(sales_ops.get_message(follow["id"])))
    assert err.value.status_code == 409
    assert len(outbound.sent) == 1                              # touch 2 never went out
    assert sales_ops.get_message(follow["id"])["status"] == "cancelled"
    assert sales_ops.is_suppressed("reply@prospect.com")       # and the opt-out was honoured


def test_follow_up_waits_when_the_thread_cant_be_checked(outbound, monkeypatch):
    lead = _send_first_touch("busy@prospect.com")
    follow = client.post(f"{BASE}/sales/leads/{lead['id']}/draft", json={}).json()
    sales_ops.approve(follow["id"], by="t")

    def down(tid, own):
        raise RuntimeError("Gmail 500")

    monkeypatch.setattr(sales_ops, "_thread_inbound_blocking", down)
    with pytest.raises(sales_ops.AgentRuntimeError) as err:
        run(sales_ops.send_message(sales_ops.get_message(follow["id"])))
    # Per-message error (not 503): one unreadable thread must not stop every other send.
    assert err.value.status_code == 424 and len(outbound.sent) == 1
    assert sales_ops.get_message(follow["id"])["status"] == "approved"  # retried on a later tick


def test_a_deleted_thread_holds_that_follow_up_and_the_rest_still_send(outbound, monkeypatch):
    gone = _send_first_touch("gone@prospect.com")
    follow = client.post(f"{BASE}/sales/leads/{gone['id']}/draft", json={}).json()
    sales_ops.approve(follow["id"], by="t")  # approved first, so it's first in the send queue
    client.post(f"{BASE}/leads/import", json={"source": "list", "leads": [{"email": "new@prospect.com", "name": "N"}]})
    new_lead = next(l for l in store.LEADS.values() if l["email"] == "new@prospect.com")
    first = client.post(f"{BASE}/sales/leads/{new_lead['id']}/draft", json={}).json()
    sales_ops.approve(first["id"], by="t")

    class NotFound(Exception):
        resp = type("R", (), {"status": 404})()

    def thread(tid, own):
        raise NotFound("404")

    monkeypatch.setattr(sales_ops, "_thread_inbound_blocking", thread)
    config_store.update("leadgen", {"outreach": {"enabled": True, "autoDraft": False, "autoScore": False}})
    res = run(sales_ops.tick())
    assert res["sent"] == 1                                         # the first email to the new lead went out
    held = sales_ops.get_message(follow["id"])
    assert held["status"] == "failed" and "no longer exists" in held["error"]


def test_a_real_answer_next_to_an_out_of_office_is_not_lost(outbound):
    lead = _send_first_touch("both@prospect.com")
    outbound.thread_data[lead["sequence"]["threadId"]] = {"messages": [
        _inbound_msg("B <both@prospect.com>", "Automatic reply: out of the office until Monday", "a1"),
        _inbound_msg("B <both@prospect.com>", "Back early. Yes, send me the walkthrough", "a2")]}
    assert run(sales_ops.check_replies()) == 1
    assert store.LEADS[lead["id"]]["stage"] == "responded"


def test_rules_fallback_doesnt_mistake_a_person_for_an_auto_reply(outbound):
    lead = _send_first_touch("person@prospect.com")
    outbound.thread_data[lead["sequence"]["threadId"]] = {"messages": [
        _inbound_msg("P <person@prospect.com>", "Thanks, I'll be back in touch next week", "p1")]}
    run(sales_ops.check_replies())
    assert store.LEADS[lead["id"]]["stage"] == "responded"  # unsure means neutral: counted, sequence stops


def test_ambiguous_gmail_failure_keeps_the_lead_blocked(outbound, monkeypatch):
    client.post(f"{BASE}/leads/import", json={"source": "list", "leads": [{"email": "t@out.com", "name": "T"}]})
    lead = next(l for l in store.LEADS.values() if l["email"] == "t@out.com")
    m = client.post(f"{BASE}/sales/leads/{lead['id']}/draft", json={}).json()
    sales_ops.approve(m["id"], by="t")

    def timeout(raw, thread_id):
        raise gmail_tickets.GmailSendError("Gmail send failed: TimeoutError", ambiguous=True)

    monkeypatch.setattr(sales_ops, "_send_blocking", timeout)
    with pytest.raises(sales_ops.AgentRuntimeError):
        run(sales_ops.send_message(sales_ops.get_message(m["id"])))
    msg = sales_ops.get_message(m["id"])
    assert msg["status"] == "failed" and msg["outcomeUnknown"]
    assert sales_ops._has_open_message(lead)
    # Neither a person nor the agent can send it again until the Sent folder has been checked.
    with pytest.raises(sales_ops.AgentRuntimeError):
        sales_ops.approve(m["id"], by="t")
    with pytest.raises(sales_ops.AgentRuntimeError):
        run(sales_ops.draft_email(lead))


def test_overlapping_sends_of_one_follow_up_send_it_once(outbound, monkeypatch):
    import time

    lead = _send_first_touch("once@prospect.com")
    follow = client.post(f"{BASE}/sales/leads/{lead['id']}/draft", json={}).json()
    sales_ops.approve(follow["id"], by="t")

    def slow_thread(tid, own):
        time.sleep(0.05)
        return []

    monkeypatch.setattr(sales_ops, "_thread_inbound_blocking", slow_thread)
    msg = sales_ops.get_message(follow["id"])

    async def both():
        return await asyncio.gather(sales_ops.send_message(msg), sales_ops.send_message(msg), return_exceptions=True)

    results = run(both())
    assert sum(1 for r in results if isinstance(r, dict)) == 1
    assert len(outbound.sent) == 2  # touch 1 + touch 2 once


def test_answering_a_prospect_who_replied_is_not_held_back(outbound):
    lead = _send_first_touch("talk@prospect.com")
    outbound.thread_data[lead["sequence"]["threadId"]] = {"messages": [
        _inbound_msg("T <talk@prospect.com>", "Sure, what does it cost?", "q1")]}
    run(sales_ops.check_replies())
    assert store.LEADS[lead["id"]]["stage"] == "responded"
    outbound.thread_data[lead["sequence"]["threadId"]]["messages"].append(
        _inbound_msg("T <talk@prospect.com>", "Also, does it work on iPad?", "q2"))
    answer = client.post(f"{BASE}/sales/leads/{lead['id']}/draft", json={}).json()
    sales_ops.approve(answer["id"], by="t")
    assert run(sales_ops.send_message(sales_ops.get_message(answer["id"])))["status"] == "sent"


def test_out_of_office_pauses_the_sequence_and_isnt_a_reply(outbound):
    lead = _send_first_touch("away@prospect.com")
    due_before = sales_ops._parse_ts(lead["sequence"]["nextAt"])
    outbound.thread_data[lead["sequence"]["threadId"]] = {"messages": [
        _inbound_msg("Pretzel <admin@projectpretzel.org>", "hi", "o1"),
        _inbound_msg("Away <away@prospect.com>", "Automatic reply: I am out of the office until January 6", "a1")]}
    assert run(sales_ops.check_replies()) == 1
    lead = store.LEADS[lead["id"]]
    assert lead["stage"] == "contacted" and lead["lastReplyClass"] == "ooo" and not lead.get("repliedAt")
    assert sales_ops._parse_ts(lead["sequence"]["nextAt"]) >= store.now() + sales_ops.dt.timedelta(days=6)
    assert sales_ops._parse_ts(lead["sequence"]["nextAt"]) > due_before
    assert sales_ops.status()["repliesThisMonth"] == 0
    assert run(sales_ops.check_replies()) == 0  # the same auto-reply isn't handled twice


def test_claude_sorts_declines_from_interest_but_never_overrides_an_opt_out(outbound, monkeypatch):
    no = _send_first_touch("no@prospect.com", "No")
    yes = _send_first_touch("yes@prospect.com", "Yes")
    stop = _send_first_touch("stop@prospect.com", "Stop")
    for lead, text in ((no, "Thanks but we're all set with our current tools"), (yes, "Sure, what does it cost?"),
                       (stop, "Unsubscribe")):
        outbound.thread_data[lead["sequence"]["threadId"]] = {"messages": [
            _inbound_msg(f"{lead['name']} <{lead['email']}>", text, f"r-{lead['id']}")]}
    fake = _FakeLLM({"category": "negative", "reason": "declined"}, {"category": "positive", "reason": "price"})
    monkeypatch.setattr(sales_ops, "get_llm", lambda: fake)
    order = {no["id"]: 0, yes["id"]: 1, stop["id"]: 2}
    monkeypatch.setattr(sales_ops, "_check_order", lambda l, soon: (order.get(l["id"], 9), ""))
    assert run(sales_ops.check_replies()) == 3
    assert store.LEADS[no["id"]]["stage"] == "lost" and store.LEADS[no["id"]]["lostReason"] == "declined"
    assert store.LEADS[yes["id"]]["stage"] == "responded"
    assert sales_ops.is_suppressed("stop@prospect.com")
    assert len(fake.calls) == 2  # the opt-out never reached the model
    st = sales_ops.status()
    assert st["repliesThisMonth"] == 1 and st["declinedThisMonth"] == 1


def test_interrupted_send_blocks_the_lead_until_sent_mail_is_checked(outbound, monkeypatch):
    found = _send_first_touch("found@prospect.com")
    lost = _send_first_touch("lost@prospect.com")
    for lead in (found, lost):
        m = client.post(f"{BASE}/sales/leads/{lead['id']}/draft", json={}).json()
        sales_ops.approve(m["id"], by="t")
        sales_ops.get_message(m["id"]).update(
            status="sending", sendingAt=(store.now() - sales_ops.dt.timedelta(minutes=20)).isoformat())
    sales_ops.persist()
    sales_ops.MESSAGES.clear()
    sales_ops.restore()  # the process died mid-send
    unknown = [m for m in sales_ops.MESSAGES if m.get("outcomeUnknown")]
    assert len(unknown) == 2 and all(m["status"] == "failed" for m in unknown)
    assert sales_ops._has_open_message(found) and sales_ops._has_open_message(lost)  # no redraft yet

    def gmail_down(to, after):
        raise RuntimeError("Gmail unreachable")

    monkeypatch.setattr(sales_ops, "_sent_search_blocking", gmail_down)
    assert run(sales_ops.reconcile_unknown()) == 0
    assert sales_ops._has_open_message(found)  # still blocked: never risk a double send

    monkeypatch.setattr(sales_ops, "_sent_search_blocking",
                        lambda to, after: [{"id": "gm-x", "threadId": "th-x"}] if to.startswith("found") else [])
    assert run(sales_ops.reconcile_unknown()) == 2
    f = next(m for m in sales_ops.MESSAGES if m["to"] == "found@prospect.com" and m["touch"] == 2)
    l2 = next(m for m in sales_ops.MESSAGES if m["to"] == "lost@prospect.com" and m["touch"] == 2)
    assert f["status"] == "sent" and store.LEADS[found["id"]]["sequence"]["touch"] == 2
    assert l2["status"] == "failed" and not l2["outcomeUnknown"]
    assert not sales_ops._has_open_message(store.LEADS[lost["id"]])  # safe to draft again
