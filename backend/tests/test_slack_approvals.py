"""Slack approval cards: who may click, what gets posted, and that nobody approves unseen text."""
import asyncio
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.agents import slack_approvals as slack, social_ops, store
from app.agents.config import store as config_store
from app.agents.publisher import reset_publisher
from app.api.routes import hooks
from app.main import app

SECRET = "signing-secret"
URL = "/api/hooks/slack/interactions"
client = TestClient(app)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def fake_slack(monkeypatch):
    calls, notes, queued = [], [], []
    for name, value in zip(slack.ENV, ("xoxb-test", SECRET, "U_OK")):
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SLACK_APPROVAL_CHANNEL", "C123")
    for name in ("SOCIAL_PUBLISHER", "POSTIZ_API_KEY"):
        monkeypatch.delenv(name, raising=False)

    async def api(method, payload):
        calls.append((method, payload))
        return {"ok": True, "channel": "C123", "ts": f"{len(calls)}.0"}

    async def respond(url, text):
        notes.append(text)

    monkeypatch.setattr(slack, "_api", api)
    monkeypatch.setattr(slack, "_respond", respond)
    monkeypatch.setattr(hooks, "_later", queued.append)  # run by the test, not behind its back
    store.POSTS.clear()
    config_store.reset("social")
    reset_publisher()
    slack.reset()

    class Fake:
        pass

    fake = Fake()
    fake.calls, fake.notes, fake.queued = calls, notes, queued
    fake.drain = lambda: [run(queued.pop(0)) for _ in list(queued)]
    yield fake
    store.POSTS.clear()
    reset_publisher()


def post(text="Change orders, signed on site.", platforms=("linkedin",), **extra):
    item = {"id": store.new_id("post"), "platforms": list(platforms), "variants": {p: text for p in platforms},
            "status": "draft", "createdAt": store.now().isoformat(), **extra}
    store.POSTS.insert(0, item)
    return item


def send(payload, *, secret=SECRET, age=0):
    body = urlencode({"payload": json.dumps(payload)}).encode()
    stamp = str(int(time.time()) - age)
    signature = "v0=" + hmac.new(secret.encode(), b"v0:" + stamp.encode() + b":" + body, hashlib.sha256).hexdigest()
    return client.post(URL, content=body, headers={"x-slack-request-timestamp": stamp, "x-slack-signature": signature,
                                                   "content-type": "application/x-www-form-urlencoded"})


def click(action, item, *, user="U_OK", value=None):
    return {"type": "block_actions", "user": {"id": user, "username": "charley"}, "trigger_id": "t",
            "response_url": "https://hooks.slack.com/actions/x",
            "actions": [{"action_id": action, "value": value or f"{item['id']}|{slack.text_fp(item)}"}]}


def submit(item, texts, *, user="U_OK", fp=None):
    return {"type": "view_submission", "user": {"id": user, "username": "charley"}, "view": {
        "callback_id": "post_edit_submit",
        "private_metadata": json.dumps({"id": item["id"], "fp": fp or slack.text_fp(item)}),
        "state": {"values": {f"v_{p}": {"text": {"value": t}} for p, t in texts.items()}}}}


def actions(message):
    return [e["action_id"] for b in message["blocks"] if b["type"] == "actions" for e in b["elements"]]


def test_a_draft_gets_one_card_that_says_dry_run(fake_slack):
    item = post()
    assert run(slack.sync()) == 1
    assert run(slack.sync()) == 0
    (method, message), = fake_slack.calls
    assert method == "chat.postMessage" and message["channel"] == "C123"
    assert actions(message) == ["post_approve", "post_edit", "post_reject"]
    assert "Dry run" in json.dumps(message)
    assert item["slack"]["ts"] == "1.0"


def test_off_until_every_variable_is_set(fake_slack, monkeypatch):
    post()
    monkeypatch.delenv("SLACK_APPROVER_IDS")
    assert run(slack.sync()) == 0 and not fake_slack.calls
    assert send(click("post_approve", store.POSTS[0])).status_code == 403


def test_bad_or_stale_signatures_are_refused(fake_slack):
    item = post()
    assert send(click("post_reject", item), secret="wrong").status_code == 403
    assert send(click("post_reject", item), age=3600).status_code == 403
    assert item["status"] == "draft"


def test_only_listed_people_can_decide(fake_slack):
    item = post()
    assert send(click("post_approve", item, user="U_STRANGER")).status_code == 200
    fake_slack.drain()
    assert item["status"] == "draft" and "approver list" in fake_slack.notes[0]
    errors = send(submit(item, {"linkedin": "hijacked"}, user="U_STRANGER")).json()["errors"]
    assert "approver list" in errors["v_linkedin"] and item["variants"]["linkedin"] != "hijacked"


def test_approve_schedules_and_redraws_the_card(fake_slack):
    item = post()
    run(slack.sync())
    assert send(click("post_approve", item)).status_code == 200
    fake_slack.drain()
    assert item["status"] == "scheduled" and item["approvedBy"] == "Slack: charley"
    method, message = fake_slack.calls[-1]
    assert method == "chat.update" and actions(message) == ["post_cancel"]
    assert "dry run" in json.dumps(message)


def test_double_click_approves_once(fake_slack):
    item = post()
    payload = click("post_approve", item)
    send(payload)
    send(payload)
    fake_slack.drain()
    assert item["status"] == "scheduled"
    assert any("already scheduled" in n for n in fake_slack.notes)


def test_reject(fake_slack):
    item = post()
    send(click("post_reject", item))
    fake_slack.drain()
    assert item["status"] == "rejected"


def test_cannot_approve_text_that_changed_after_the_card(fake_slack):
    item = post()
    payload = click("post_approve", item)
    item["variants"]["linkedin"] = "Something else entirely"
    send(payload)
    fake_slack.drain()
    assert item["status"] == "draft" and "text changed" in fake_slack.notes[0]


def test_no_approve_button_when_it_may_already_be_live(fake_slack):
    item = post(status="failed", outcomeUnknown=True, error="no answer")
    run(slack.sync())
    assert actions(fake_slack.calls[0][1]) == ["post_edit", "post_reject"]
    send(click("post_approve", item))
    fake_slack.drain()
    assert item["status"] == "failed" and "may already be live" in fake_slack.notes[0]


def test_edit_opens_a_filled_editor_then_saves_without_approving(fake_slack):
    item = post(platforms=("linkedin", "twitter"), originalVariants={"linkedin": "a", "twitter": "a"})
    send(click("post_edit", item))
    method, payload = fake_slack.calls[-1]
    assert method == "views.open"
    assert [b["block_id"] for b in payload["view"]["blocks"]] == ["v_linkedin", "v_twitter"]

    response = send(submit(item, {"linkedin": "New words", "twitter": "Short words"}))
    assert response.status_code == 200 and not response.content
    fake_slack.drain()
    assert item["variants"] == {"linkedin": "New words", "twitter": "Short words"}
    assert item["status"] == "draft" and item["editedBy"] == "Slack: charley"
    assert item["originalVariants"] == {"linkedin": "a", "twitter": "a"}  # learning still sees the human edit


@pytest.mark.parametrize("text, message", [("x" * 281, "the limit is 280"), ("   ", "can't be empty")])
def test_edit_errors_stay_in_the_editor_and_change_nothing(fake_slack, text, message):
    item = post(platforms=("linkedin", "twitter"))
    before = dict(item["variants"])
    errors = send(submit(item, {"linkedin": "fine", "twitter": text})).json()["errors"]
    assert message in errors["v_twitter"] and item["variants"] == before


def test_backlog_is_posted_in_batches_oldest_first(fake_slack):
    items = [post(f"post {n}") for n in range(7)]
    assert run(slack.sync()) == 5
    assert "post 0" in fake_slack.calls[0][1]["text"]
    assert run(slack.sync()) == 2
    assert all(i.get("slack") for i in items)


def test_a_refused_channel_stops_the_batch(fake_slack, monkeypatch):
    post(), post()
    tries = []

    async def refuse(method, payload):
        tries.append(method)
        return {"ok": False, "error": "not_in_channel"}

    monkeypatch.setattr(slack, "_api", refuse)
    assert run(slack.sync()) == 0 and len(tries) == 1
