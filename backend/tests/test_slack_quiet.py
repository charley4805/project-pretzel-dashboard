"""Less noise, honest buttons: repeat alerts, a dead LinkedIn token, and the short check-in."""
import asyncio
import datetime as dt
import json

import httpx
import pytest

from app.agents import notify, slack_approvals as slack, social_ops, store
from app.agents.config import store as config_store
from app.agents.publisher import LinkedInPublisher, reset_publisher, set_publisher


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    sent = []

    async def webhook(payload):
        sent.append(payload)

    for name in slack.ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hooks.test")
    monkeypatch.setattr(notify, "_post_webhook", webhook)
    notify.reset()
    slack.reset()
    store.POSTS.clear()
    config_store.reset("social")
    reset_publisher()
    yield sent
    notify.reset()
    store.POSTS.clear()
    reset_publisher()


def draft(**extra):
    post = {"id": store.new_id("post"), "platforms": ["linkedin"], "variants": {"linkedin": "Hello"},
            "status": "draft", "createdAt": (store.now() - dt.timedelta(hours=30)).isoformat(), **extra}
    store.POSTS.insert(0, post)
    return post


def later(monkeypatch, **delta):
    then = store.now() + dt.timedelta(**delta)
    monkeypatch.setattr(store, "now", lambda: then)


def keys(entries):
    return [e["key"] for e in entries]


def linkedin(status):
    pub = LinkedInPublisher("t", "urn:li:person:1", transport=httpx.MockTransport(lambda r: httpx.Response(status)))
    set_publisher(pub)
    return pub


def test_an_unfixed_problem_is_announced_once_then_weekly(monkeypatch):
    draft()
    assert keys(run(notify.watch())) == ["social-queue-stalled"]
    later(monkeypatch, days=2)
    assert run(notify.watch()) == []
    later(monkeypatch, days=6)  # eight days since it was announced
    assert keys(run(notify.watch())) == ["social-queue-stalled"]


def test_a_problem_that_returns_is_announced_again(monkeypatch):
    post = draft()
    run(notify.watch())
    post["status"] = "rejected"
    run(notify.watch())
    post["status"] = "draft"
    later(monkeypatch, days=1)
    assert keys(run(notify.watch())) == ["social-queue-stalled"]


def test_no_queue_nag_when_every_draft_has_a_card(monkeypatch):
    for name in slack.ENV:
        monkeypatch.setenv(name, "x")
    draft(slack={"channel": "C", "ts": "1"})
    assert run(notify.watch()) == []
    draft()  # one that never made it to Slack
    assert keys(run(notify.watch())) == ["social-queue-stalled"]


@pytest.mark.parametrize("status, dead", [(401, True), (403, False), (200, False), (500, False)])
def test_only_401_means_the_token_is_dead(status, dead):
    pub = linkedin(status)
    run(pub.check_token())
    assert pub.token_rejected is dead


def test_a_dead_token_removes_approve_and_raises_one_alert():
    post = draft(createdAt=store.now().isoformat())
    linkedin(401)
    assert keys(run(notify.watch())) == ["social-linkedin-token"]
    card = slack.card(post)
    buttons = [e["action_id"] for b in card["blocks"] if b["type"] == "actions" for e in b["elements"]]
    assert buttons == ["post_edit", "post_reject"]
    assert "rejected the access token" in json.dumps(card)


def test_a_click_on_an_old_card_cannot_use_a_dead_token(monkeypatch):
    notes = []

    async def respond(url, text):
        notes.append(text)

    monkeypatch.setattr(slack, "_respond", respond)
    post = draft()
    linkedin(401)
    run(slack.decide("post_approve", f"{post['id']}|{slack.text_fp(post)}", "Slack: me", ""))
    assert post["status"] == "draft" and "rejected the access token" in notes[0]


def buttons(post):
    return [e["action_id"] for b in slack.card(post)["blocks"] if b["type"] == "actions" for e in b["elements"]]


def cancel(post):
    run(slack.decide("post_cancel", f"{post['id']}|stale-fingerprint", "Slack: me", ""))


def test_a_scheduled_card_can_be_cancelled():
    post = draft(status="scheduled", localSchedule=True, scheduledFor=store.now().isoformat())
    assert buttons(post) == ["post_cancel"]
    cancel(post)
    assert post["status"] == "cancelled" and buttons(post) == []
    assert "Cancelled by Slack: me" in json.dumps(slack.card(post))


@pytest.mark.parametrize("status", ["published", "publishing", "draft"])
def test_cancel_only_applies_to_a_scheduled_post(monkeypatch, status):
    notes = []

    async def respond(url, text):
        notes.append(text)

    monkeypatch.setattr(slack, "_respond", respond)
    post = draft(status=status)
    cancel(post)
    assert post["status"] == status and status in notes[0]


def test_cancelling_during_a_batch_stops_the_later_post():
    due = (store.now() - dt.timedelta(minutes=5)).isoformat()
    later_due = (store.now() - dt.timedelta(minutes=1)).isoformat()
    second = draft(status="scheduled", localSchedule=True, scheduledFor=later_due)
    draft(status="scheduled", localSchedule=True, scheduledFor=due)
    requests = []

    def linkedin_api(request):
        requests.append(request)
        second["status"] = "cancelled"  # the click lands while the first post is in flight
        return httpx.Response(201, headers={"x-restli-id": "urn:li:share:1"})

    set_publisher(LinkedInPublisher("t", "urn:li:person:1", transport=httpx.MockTransport(linkedin_api)))
    assert run(social_ops.publish_due()) == 1
    assert len(requests) == 1 and second["status"] == "cancelled"


@pytest.mark.parametrize("days, warned", [(30, False), (6, True)])
def test_token_expiry_is_announced_a_week_ahead(days, warned):
    set_publisher(LinkedInPublisher("t", "urn:li:person:1", expires_at=store.now() + dt.timedelta(days=days, hours=1),
                                    transport=httpx.MockTransport(lambda r: httpx.Response(200))))
    found = [e for e in run(notify.watch()) if e["key"].startswith("social-linkedin-expiry")]
    assert bool(found) is warned
    if warned:
        assert "in 6 day(s)" in found[0]["title"] and run(notify.watch()) == []


def test_slack_check_in_leads_with_the_cause(monkeypatch):
    for _ in range(3):
        draft(status="failed", error="LinkedIn rejected the token", failedAt=store.now().isoformat())
    linkedin(401)
    run(notify.watch())
    text = notify.chat_digest({"summary": {"headline": "2 of 50 signups", "wins": ["a win"],
                                           "nextMoves": [{"move": f"move {n}"} for n in range(6)]}})
    assert text.startswith("*Fix first*\n• LinkedIn rejected the access token")
    assert "3 × LinkedIn rejected the token" in text
    assert "3. move 2" in text and "move 3" not in text and "a win" not in text
