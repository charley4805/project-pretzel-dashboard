"""Less noise, honest buttons: repeat alerts, a dead LinkedIn token, and the short check-in."""
import asyncio
import datetime as dt
import json

import httpx
import pytest

from app.agents import notify, slack_approvals as slack, store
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
