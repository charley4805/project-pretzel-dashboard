"""Phase 2 guardrails: quality review, mailbox health breaker, human-decision capture, alerts, kill switch."""
import asyncio
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app.agents import (autonomy, deliverability, gmail_tickets, notify, orchestrator, review, runtime,
                        sales_ops, social_ops, store)
from app.agents.config import store as config_store
from app.agents.llm import LLMResult
from app.main import app
from test_growth_engines import FakeGmailSend, _noop_sync

client = TestClient(app)
assert client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"}).status_code == 200
BASE = "/api/admin/agents"


def run(coro):
    return asyncio.run(coro)


class FakeLLM:
    available = True

    def __init__(self, *datas):
        self.datas, self.calls = list(datas), []

    def status(self):
        return {"reason": None}

    async def generate(self, **kw):
        self.calls.append(kw)
        return LLMResult(text="", model="m", source="claude", data=self.datas.pop(0) if self.datas else {})


def critic_says(passed=True, score=90, unsupported=(), issues=()):
    async def fake(kind, draft, **kw):
        return {"passed": passed, "score": score, "unsupportedClaims": list(unsupported), "issues": list(issues),
                "model": "m"}
    return fake


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    store.POSTS.clear()
    store.ENGAGEMENT.clear()
    sales_ops.reset()
    notify.reset()
    orchestrator.reset_state()
    for kind in ("social", "leadgen"):
        config_store.reset(kind)
    social_ops.AUTOPILOT_STATE.update({"topicIndex": 0, "topicPosts": {}, "lastRunAt": None, "lastResult": None})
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
    store.POSTS.clear()
    store.ENGAGEMENT.clear()
    sales_ops.reset()
    notify.reset()
    orchestrator.reset_state()
    for kind in ("social", "leadgen"):
        config_store.reset(kind)
    gmail_tickets.STATUS.update(canSend=None, account=None)
    gmail_tickets.outreach_threads.clear()


def _post(text, platforms=("linkedin",), brief="change orders", **extra):
    post = {"id": store.new_id("post"), "platforms": list(platforms), "variants": {p: text for p in platforms},
            "brief": brief, "status": "draft", "createdAt": store.now().isoformat(), **extra}
    store.POSTS.insert(0, post)
    return post


def _lead(**kw):
    lead = {"id": "lead-1", "email": "dana@ruizremodel.com", "name": "Dana Ruiz", "company": "Ruiz Remodeling",
            "industry": "Remodeling", "stage": "qualified", "score": 90, **kw}
    store.LEADS[lead["id"]] = lead
    return lead


GOOD_EMAIL = ("Hi Dana,\n\nRuiz Remodeling runs several kitchen jobs at once, and change orders tend to get lost "
              "between texts, email and paper when that happens. Pretzel keeps every change order, document and "
              "message for a job in one place, so the crew and the homeowner see the same record. Want me to send "
              "the two-minute walkthrough so you can judge whether it fits how you work?")


# ── Quality review: rules ───────────────────────────────────

def test_figures_not_in_the_brief_are_flagged_as_possibly_invented():
    cfg = config_store.get("social")
    bad = _post("Contractors cut admin time by 40% with one shared record per job.")
    assert any("40%" in i for i in review.post_rules(bad, cfg))
    ok = _post("Our survey found 40% of change orders are lost.", brief="Survey: 40% of change orders get lost")
    assert not any("Figures" in i for i in review.post_rules(ok, cfg))


def test_a_post_that_repeats_a_recent_one_is_flagged():
    cfg = config_store.get("social")
    text = "Change orders get lost between email, text and paper. Keep one record per job and stop chasing them."
    _post(text, status="published")
    again = _post(text + " Try it.")
    assert any("repeats post" in i for i in review.post_rules(again, cfg))


def test_email_rules_catch_generic_fake_reply_and_spammy_copy():
    cfg = config_store.get("leadgen")
    lead = _lead()
    generic = {"touch": 1, "subject": "Re: quick question",
               "body": "Hi there, act now: our platform helps teams like yours work better and faster. " * 3}
    issues = review.email_rules(generic, lead, cfg, [])
    assert any("pretends to be a reply" in i for i in issues)
    assert any("Names nothing about the lead" in i for i in issues)
    assert any("act now" in i for i in issues)
    good = {"touch": 1, "subject": "Change orders at Ruiz Remodeling", "body": GOOD_EMAIL}
    assert review.email_rules(good, lead, cfg, []) == []


# ── Quality review: Claude reviewer ─────────────────────────

def test_review_fails_closed_when_claude_is_unavailable():
    post = _post("A short, useful tip about keeping one record per job.")
    result = run(review.review_post(post, config_store.get("social"), critic_on=True))
    assert result["passed"] is False and "held for a person" in result["issues"][-1]


def test_any_unsupported_claim_fails_the_review_even_with_a_pass_verdict(monkeypatch):
    fake = FakeLLM({"score": 95, "verdict": "pass", "unsupportedClaims": ["Used by 500 contractors"], "issues": []})
    monkeypatch.setattr(review, "get_llm", lambda: fake)
    post = _post("A short, useful tip about keeping one record per job.")
    result = run(review.review_post(post, config_store.get("social"), critic_on=True))
    assert result["passed"] is False and "Used by 500 contractors" in result["issues"][0]
    assert fake.calls[0]["model"] == review.REVIEW_MODEL  # a different model judges than writes
    run(review.review_post(post, config_store.get("social"), critic_on=True))
    assert len(fake.calls) == 1  # same text: the verdict is reused, not paid for twice


def test_auto_mode_autopilot_holds_a_post_the_review_fails(monkeypatch):
    config_store.update("social", {"publishMode": "auto", "autopilot": {"enabled": True}})
    monkeypatch.setattr(runtime, "get_llm", lambda: FakeLLM(
        {"variants": {"twitter": "One record per job.", "linkedin": "One record per job."}, "hashtags": []}))
    monkeypatch.setattr(review, "critic", critic_says(passed=False, score=60, issues=["Generic, says nothing new"]))
    res = run(social_ops.autopilot_tick())
    assert res["action"] == "held" and "Generic" in res["reason"]
    post = social_ops.get_post(res["postId"])
    assert post["status"] == "draft" and post["review"]["passed"] is False


def test_auto_mode_cold_email_is_only_approved_when_the_review_passes(monkeypatch):
    config_store.update("leadgen", {"outreach": {"enabled": True, "sendMode": "auto", "autoScore": False}})
    _lead()
    monkeypatch.setattr(sales_ops, "get_llm", lambda: FakeLLM({"subject": "Change orders at Ruiz Remodeling",
                                                               "body": GOOD_EMAIL}))
    monkeypatch.setattr(review, "critic", critic_says(passed=False, score=50, issues=["Offer is vague"]))
    res = run(sales_ops.tick())
    assert res["drafted"] == 1 and res["sent"] == 0 and res["held"][0]["issues"] == ["Offer is vague"]
    assert sales_ops.MESSAGES[0]["status"] == "draft"

    sales_ops.reset()
    _lead()
    monkeypatch.setattr(sales_ops, "get_llm", lambda: FakeLLM({"subject": "Change orders at Ruiz Remodeling",
                                                               "body": GOOD_EMAIL}))
    monkeypatch.setattr(review, "critic", critic_says(passed=True))
    res = run(sales_ops.tick())
    assert res["sent"] == 1 and sales_ops.MESSAGES[0]["approvedBy"] == "Sales Outreach Agent"


# ── Mailbox health breaker ──────────────────────────────────

def _sends_today(n):
    sales_ops.STATE["sentByDay"][store.now().date().isoformat()] = n


def test_bounces_trip_the_breaker_stop_sending_and_alert(monkeypatch):
    sent_alerts = []

    async def webhook(payload):
        sent_alerts.append(payload)

    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.test/x")
    monkeypatch.setattr(notify, "_post_webhook", webhook)
    config_store.update("leadgen", {"outreach": {"enabled": True}})
    _sends_today(30)
    sales_ops.suppress("a@x.co", "bounced")
    sales_ops.suppress("b@x.co", "bounced")
    run(sales_ops.tick())
    assert sales_ops.STATE["breaker"] and "bounce rate" in sales_ops.STATE["breaker"]["reason"]
    assert any(b.startswith("Sending is paused") for b in sales_ops.send_blockers())
    assert sent_alerts and "paused" in sent_alerts[0]["title"]
    assert deliverability.cap_raise_blocker().startswith("sending is paused")
    r = client.post(f"{BASE}/sales/breaker/reset").json()
    assert r["breaker"] is None and not any(b.startswith("Sending is paused") for b in sales_ops.send_blockers())


def test_too_few_sends_never_trips_and_never_raises_the_cap():
    _sends_today(5)
    sales_ops.suppress("a@x.co", "bounced")
    assert deliverability.evaluate() is None
    assert "only 5 sends" in deliverability.cap_raise_blocker()


def test_operator_suppressions_dont_count_against_health():
    _sends_today(30)
    for i in range(5):
        sales_ops.suppress(f"p{i}@x.co", "added by operator")
    assert deliverability.health()["status"] == "ok" and deliverability.evaluate() is None


def test_orchestrator_holds_the_cap_while_sending_is_paused():
    config_store.update("leadgen", {"outreach": {"enabled": True, "dailyCap": 20}})
    _sends_today(30)
    deliverability.trip("test", "t")
    goal = {"metric": "signups", "target": 100, "month": orchestrator.current_month(), "minPostsPerWeek": 3,
            "maxPostsPerWeek": 14, "maxDailyEmails": 60}
    pace = {"status": "at_risk", "progress": 1, "expected": 50}
    actions = orchestrator.plan_actions(goal, pace, [])
    assert not any(a["type"] == "set_outreach_cap" for a in actions)
    assert any("Cold email is paused" in a["description"] for a in actions)


# ── Human decisions and readiness ───────────────────────────

def test_approvals_record_whether_the_person_edited_the_draft():
    p = client.post(f"{BASE}/social/generate-post", json={"brief": "One record per job", "platforms": ["linkedin"]}).json()
    client.post(f"{BASE}/social/posts/{p['id']}/approve", json={})
    assert social_ops.get_post(p["id"])["humanDecision"]["outcome"] == "approved_unchanged"
    q = client.post(f"{BASE}/social/generate-post", json={"brief": "Keep one record", "platforms": ["linkedin"]}).json()
    client.post(f"{BASE}/social/posts/{q['id']}/approve", json={"variants": {"linkedin": "Keep ONE record per job."}})
    d = social_ops.get_post(q["id"])["humanDecision"]
    assert d["outcome"] == "approved_edited" and d["editRatio"] > 0
    r = client.post(f"{BASE}/social/generate-post", json={"brief": "Meh", "platforms": ["linkedin"]}).json()
    client.post(f"{BASE}/social/posts/{r['id']}/reject")
    assert social_ops.get_post(r["id"])["humanDecision"]["outcome"] == "rejected"


def test_email_edits_and_rejects_are_recorded_but_agent_approvals_are_not():
    lead = _lead()
    m = run(sales_ops.draft_email(lead))
    sales_ops.approve(m["id"], body=m["body"] + " Thanks!", by="founder@x.co")
    assert m["humanDecision"]["outcome"] == "approved_edited"
    m2 = run(sales_ops.draft_email(lead))
    with pytest.raises(sales_ops.AgentRuntimeError):  # the agent may only approve while auto send is on
        sales_ops.approve(m2["id"], by="Sales Outreach Agent")
    config_store.update("leadgen", {"outreach": {"sendMode": "auto"}})
    sales_ops.approve(m2["id"], by="Sales Outreach Agent")
    assert "humanDecision" not in m2
    m3 = run(sales_ops.draft_email(lead))
    sales_ops.reject(m3["id"], by="founder@x.co")
    assert m3["humanDecision"]["outcome"] == "rejected"


def _decided_posts(n, outcome="approved_unchanged"):
    for _ in range(n):
        _post("x", humanDecision={"outcome": outcome, "at": store.now().isoformat(), "by": "f", "editRatio": 0})


def test_readiness_needs_enough_unedited_approvals():
    _decided_posts(48)
    social = autonomy.readiness()["channels"]["social"]
    assert social["ready"] is False and "2 more approvals" in social["recommendation"]
    _decided_posts(2)
    assert autonomy.readiness()["channels"]["social"]["ready"] is True
    _decided_posts(10, "approved_edited")
    social = autonomy.readiness()["channels"]["social"]
    assert social["ready"] is False and "unedited rate" in social["recommendation"]
    assert autonomy.readiness()["channels"]["engagement"]["ready"] is False  # X replies stay manual


def test_orchestrator_suggests_auto_mode_once_a_channel_has_earned_it():
    _decided_posts(50)
    goal = {"metric": "social_visits", "target": 100, "month": orchestrator.current_month(),
            "minPostsPerWeek": 3, "maxPostsPerWeek": 14}
    actions = orchestrator.plan_actions(goal, {"status": "on_track"}, [])
    task = next(a for a in actions if a["type"] == "operator_task" and a["description"].startswith("Social: Ready"))
    assert "Publish mode" in task["description"] and config_store.get("social").publishMode == "approval"


def test_shadow_mode_agreement_between_reviewer_and_person(monkeypatch):
    _post("a", review={"passed": True, "critic": {"passed": True}},
          humanDecision={"outcome": "approved_unchanged", "at": store.now().isoformat(), "by": "f"})
    _post("b", review={"passed": True, "critic": {"passed": True}},
          humanDecision={"outcome": "approved_edited", "at": store.now().isoformat(), "by": "f", "editRatio": 0.3})
    assert autonomy.readiness()["channels"]["social"]["gateAgreement"] == {"judged": 2, "rate": 0.5}


# ── Kill switch ─────────────────────────────────────────────

def test_kill_switch_puts_a_person_back_in_front_of_everything():
    config_store.update("social", {"publishMode": "auto"})
    config_store.update("leadgen", {"outreach": {"enabled": True, "sendMode": "auto"}})
    run(orchestrator.set_goal(orchestrator.GoalIn(metric="signups", target=100, autoApply=True)))
    lead = _lead()
    m = run(sales_ops.draft_email(lead))
    sales_ops.approve(m["id"], by="Sales Outreach Agent")
    scheduled = _post("x", status="scheduled", approvedBy="Autopilot")
    mine = _post("y", status="scheduled", approvedBy="founder@x.co")
    r = client.post(f"{BASE}/autonomy/kill-switch").json()
    assert config_store.get("social").publishMode == "approval"
    assert config_store.get("leadgen").outreach.sendMode == "approval"
    assert orchestrator.STATE["goal"]["autoApply"] is False
    assert m["status"] == "draft" and r["emailsReturnedToDraft"] == 1
    assert sales_ops.STATE["breaker"]["by"] == "admin@example.com"
    assert scheduled["status"] == "draft" and mine["status"] == "scheduled"  # a person's own approval stands
    assert notify.STATE["recent"][0]["key"] == "kill-switch"


# ── Alerts ──────────────────────────────────────────────────

def test_alerts_are_deduplicated_and_a_failing_channel_never_raises(monkeypatch):
    calls = []

    async def flaky(payload):
        calls.append(payload)
        raise RuntimeError("webhook down")

    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.test/x")
    monkeypatch.setattr(notify, "_post_webhook", flaky)
    first = run(notify.alert("k", "Title", "Detail"))
    assert first and first["errors"] and not first["delivered"]
    # Nobody heard it, so it retries soon (not after the 12-hour cooldown)...
    assert run(notify.alert("k", "Title", "Detail")) is None
    later = store.now() + notify.RETRY_AFTER + dt.timedelta(minutes=1)
    monkeypatch.setattr(notify.store, "now", lambda: later)
    assert run(notify.alert("k", "Title", "Detail")) is not None and len(calls) == 2

    async def ok(payload):
        calls.append(payload)

    monkeypatch.setattr(notify, "_post_webhook", ok)
    assert run(notify.alert("k2", "Title", "Detail"))["delivered"] == ["webhook"]
    soon = later + notify.RETRY_AFTER + dt.timedelta(minutes=1)
    monkeypatch.setattr(notify.store, "now", lambda: soon)
    assert run(notify.alert("k2", "Title", "Detail")) is None  # delivered: the full cooldown applies


def test_watchdog_reports_stalled_queues_and_failed_publishes():
    old = (store.now() - dt.timedelta(hours=30)).isoformat()
    _post("waiting", createdAt=old)
    _post("broken", status="failed", failedAt=store.now().isoformat(), error="Postiz 500")
    sent = run(notify.watch())
    keys = {a["key"].split(":")[0] for a in sent}
    assert {"social-queue-stalled", "publish-failed"} <= keys
    assert run(notify.watch()) == []  # nothing new: no repeat within the cooldown
    assert client.get(f"{BASE}/alerts").json()["recent"]


def test_end_of_day_check_in_is_sent_as_a_digest(monkeypatch):
    sent = []

    async def webhook(payload):
        sent.append(payload)

    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.test/x")
    monkeypatch.setattr(notify, "_post_webhook", webhook)
    from app.agents import checkin

    run(checkin.maybe_auto(at=store.now().replace(hour=23)))
    assert sent and sent[0]["title"].startswith("Daily check-in")


def _capture_channels(monkeypatch):
    from app.agents import gmail_tickets

    hooks, mails = [], []

    async def webhook(payload):
        hooks.append(payload)

    async def mail(subject, body, to=None):
        mails.append({"subject": subject, "to": to or "ALERT_EMAIL"})

    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.test/x")
    monkeypatch.delenv("ALERT_EMAIL", raising=False)
    monkeypatch.setattr(notify, "_post_webhook", webhook)
    monkeypatch.setattr(notify, "_send_email", mail)
    monkeypatch.setattr(gmail_tickets, "configured", lambda: True)
    return hooks, mails


def test_daily_summary_goes_by_email_alone_and_alerts_stay_on_the_webhook(monkeypatch):
    hooks, mails = _capture_channels(monkeypatch)
    monkeypatch.setenv("DIGEST_EMAIL", "boss@example.test")
    entry = run(notify.digest({"date": "2026-12-23", "summary": {"headline": "Quiet day"}}))
    assert entry["delivered"] == ["email"] and not hooks
    assert mails == [{"subject": "[Pretzel agents] Daily check-in 2026-12-23", "to": "boss@example.test"}]
    alert = run(notify.alert("breaker", "Sending paused", "Bounce rate"))
    assert alert["delivered"] == ["webhook"] and len(hooks) == 1 and len(mails) == 1


def test_daily_summary_falls_back_to_the_alert_channels_when_gmail_is_down(monkeypatch):
    from app.agents import gmail_tickets

    hooks, mails = _capture_channels(monkeypatch)
    monkeypatch.setattr(gmail_tickets, "configured", lambda: False)
    monkeypatch.setenv("DIGEST_EMAIL", "boss@example.test")
    entry = run(notify.digest({"date": "2026-12-24", "summary": {"headline": "Quiet day"}}))
    assert entry["delivered"] == ["webhook"] and hooks and not mails


def test_without_a_digest_address_the_summary_goes_wherever_alerts_go(monkeypatch):
    hooks, mails = _capture_channels(monkeypatch)
    monkeypatch.delenv("DIGEST_EMAIL", raising=False)
    entry = run(notify.digest({"date": "2026-12-25", "summary": {"headline": "Quiet day"}}))
    assert entry["delivered"] == ["webhook"] and hooks and not mails


# ── Review findings (Phase 2 guest review) ──────────────────

def test_kill_switch_pressed_mid_generation_wins_over_the_running_autopilot_tick(monkeypatch):
    config_store.update("social", {"publishMode": "auto", "autopilot": {"enabled": True}})
    real = runtime.generate_post

    async def slow_generate(*a, **kw):
        post = await real(*a, **kw)
        config_store.update("social", {"publishMode": "approval"})  # the kill switch lands while Claude writes
        return post

    monkeypatch.setattr(runtime, "get_llm", lambda: FakeLLM(
        {"variants": {"twitter": "One record per job.", "linkedin": "One record per job."}, "hashtags": []}))
    monkeypatch.setattr(runtime, "generate_post", slow_generate)
    monkeypatch.setattr(review, "critic", critic_says(passed=True))
    res = run(social_ops.autopilot_tick())
    assert res["action"] == "failed" and "Auto publishing is off" in res["reason"]
    assert social_ops.get_post(res["postId"])["status"] == "draft"


def test_agent_cannot_approve_email_while_sending_is_paused():
    config_store.update("leadgen", {"outreach": {"enabled": True, "sendMode": "auto"}})
    m = run(sales_ops.draft_email(_lead()))
    deliverability.trip("test", "t")
    with pytest.raises(sales_ops.AgentRuntimeError):
        sales_ops.approve(m["id"], by="Sales Outreach Agent")
    sales_ops.approve(m["id"], by="founder@x.co")  # a person still can; sending stays paused
    assert m["status"] == "approved"


def test_send_rechecks_the_breaker_after_the_thread_check():
    config_store.update("leadgen", {"outreach": {"enabled": True}})
    m = run(sales_ops.draft_email(_lead()))
    sales_ops.approve(m["id"], by="founder@x.co")
    sales_ops._send_checks(m, sales_ops.cfg())  # healthy: passes
    deliverability.trip("Kill switch pressed by f", "f")
    with pytest.raises(sales_ops.AgentRuntimeError) as exc:
        sales_ops._send_checks(m, sales_ops.cfg())
    assert exc.value.status_code == 503


def test_a_post_the_network_rejects_raises_the_failed_publish_alert():
    post = _post("x", status="scheduled", externalIds={"linkedin": "pz-1"})
    social_ops.apply_external_states([{"id": "pz-1", "state": "ERROR", "error": "token expired"}])
    assert post["status"] == "failed" and post["failedAt"]
    assert any(c["key"].startswith("publish-failed") for c in notify.conditions())


def test_redrafting_counts_the_final_approval_against_the_first_draft(monkeypatch):
    lead = _lead()
    drafts = iter([{"subject": "First", "body": GOOD_EMAIL}, {"subject": "Second", "body": GOOD_EMAIL + " P.S."}])
    monkeypatch.setattr(sales_ops, "get_llm", lambda: FakeLLM(next(drafts)))
    run(sales_ops.draft_email(lead))
    monkeypatch.setattr(sales_ops, "get_llm", lambda: FakeLLM(next(drafts)))
    m2 = run(sales_ops.draft_email(lead, instructions="add a P.S."))
    assert m2["originalSubject"] == "First" and m2["redrafts"] == 1
    sales_ops.approve(m2["id"], by="founder@x.co")  # sent as the agent rewrote it...
    assert m2["humanDecision"]["outcome"] == "approved_edited"  # ...but it took a person's redirection


def test_retrying_or_clearing_a_failed_send_is_not_a_verdict_on_the_draft():
    config_store.update("leadgen", {"outreach": {"sendMode": "auto"}})
    m = run(sales_ops.draft_email(_lead()))
    sales_ops.approve(m["id"], by="Sales Outreach Agent")
    m.update(status="failed", error="Gmail 500")
    sales_ops.approve(m["id"], by="founder@x.co")
    assert "humanDecision" not in m
    m.update(status="failed")
    sales_ops.reject(m["id"], by="founder@x.co")
    assert "humanDecision" not in m

    p = _post("x", status="failed", approvedBy="Autopilot")
    social_ops.reject_post(p["id"], by="founder@x.co")
    assert "humanDecision" not in p


def test_rejecting_an_approved_email_overrides_the_approval():
    m = run(sales_ops.draft_email(_lead()))
    sales_ops.approve(m["id"], by="founder@x.co")
    sales_ops.reject(m["id"], by="founder@x.co")
    assert m["humanDecision"]["outcome"] == "rejected"


def test_a_handful_of_bounces_trips_even_below_the_minimum_sample():
    _sends_today(15)
    for i in range(3):
        sales_ops.suppress(f"b{i}@x.co", "bounced")
    breaker = deliverability.evaluate()
    assert breaker and "3 bounces from 15 sends" in breaker["reason"]


def test_sends_and_bounces_use_the_same_window(monkeypatch):
    now = store.now()
    sales_ops.STATE["sentByDay"][(now.date() - dt.timedelta(days=7)).isoformat()] = 100  # outside the window
    sales_ops.STATE["sentByDay"][now.date().isoformat()] = 40
    sales_ops.SUPPRESSED["old@x.co"] = {"reason": "bounced", "at": (now - dt.timedelta(days=7, hours=1)).isoformat()}
    sales_ops.SUPPRESSED["new@x.co"] = {"reason": "bounced", "at": now.isoformat()}
    h = deliverability.health()
    assert h["sent"] == 40 and h["bounces"] == 1


def test_kill_switch_keeps_the_mailbox_reason_and_does_not_double_alert(monkeypatch):
    config_store.update("leadgen", {"outreach": {"enabled": True}})
    _sends_today(30)
    for i in range(3):
        sales_ops.suppress(f"b{i}@x.co", "bounced")
    tripped = deliverability.evaluate()
    deliverability.trip("Kill switch pressed by f", "f")
    breaker = sales_ops.STATE["breaker"]
    assert breaker["trippedAt"] == tripped["trippedAt"] and "bounce rate" in breaker["reason"]
    assert "Kill switch" in breaker["reason"]

    sales_ops.STATE["breaker"] = None
    deliverability.trip("Kill switch pressed by f", "f")  # a person's trip was announced by the kill switch
    assert not any(c["key"].startswith("breaker:") for c in notify.conditions())


def test_an_unexpected_reviewer_error_holds_the_item_instead_of_crashing(monkeypatch):
    async def broken(*a, **kw):
        raise ValueError("bad score")

    monkeypatch.setattr(review, "critic", broken)
    post = _post("A short, useful tip about keeping one record per job.")
    result = run(review.review_post(post, config_store.get("social"), critic_on=True))
    assert result["passed"] is False and "bad score" in result["criticError"]
