"""LinkedIn comments from notification emails, drafted replies, and the Slack cards that ask for a decision."""
import asyncio
import base64
import json
import time
from types import SimpleNamespace

import pytest

from app.agents import engagement, linkedin_comments as li, slack_approvals as slack, slack_engagement as cards, store
from app.agents.llm import AgentRuntimeError
from tests.test_slack_approvals import client, fake_slack, run, send  # noqa: F401 - fixture

COMMENT = "Christopher, how do you get subs to actually answer waiver requests that early?"
POST = "Closeout starts on day one. Ask for the waiver with the payment, not in January."
COMMENT_URN = "urn:li:comment:(activity:7001,7002)"


class FakeLLM:
    available = True

    def __init__(self, read=None, reply="Tie it to the payment: no waiver, no check.", error=None):
        self.read = read or {"comment": COMMENT, "post": POST}
        self.reply, self.error, self.calls = reply, error, []

    async def generate(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        data = self.read if kw["purpose"] == "engagement.read" else {"reply": self.reply, "intent": "question",
                                                                     "worthReplying": True}
        return SimpleNamespace(data=data, source="claude", model="m", run_id="r")


@pytest.fixture(autouse=True)
def clean(monkeypatch, fake_slack):  # noqa: F811
    for name in ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN"):
        monkeypatch.setenv(name, "x")
    store.ENGAGEMENT.clear()
    li._seen.clear()
    monkeypatch.setattr(li, "_lock", None)
    monkeypatch.setattr(li, "_last_sync", 0.0)

    async def no_expert(*a, **k):
        return None

    from app.agents import review
    monkeypatch.setattr(review, "expert_verdict", no_expert)
    yield
    store.ENGAGEMENT.clear()


def use_llm(monkeypatch, llm):
    monkeypatch.setattr(li, "get_llm", lambda: llm)
    monkeypatch.setattr(engagement, "get_llm", lambda: llm)
    return llm


def email(subject="Cindy Dodd commented on your post", sender="LinkedIn <notifications-noreply@linkedin.com>",
          mid="m1", body=None):
    link = (f"https://www.linkedin.com/comm/feed/update/urn%3Ali%3Aactivity%3A7001/?midToken=SECRET&otpToken=SECRET"
            f"&commentUrn=urn%3Ali%3Acomment%3A%28activity%3A7001%2C7002%29")
    text = body if body is not None else f"{POST}\n\nCindy Dodd\n{COMMENT}\n\nView comment: {link}"
    return {"id": mid, "internalDate": str(int(time.time() * 1000)), "payload": {
        "mimeType": "text/plain", "headers": [{"name": "From", "value": sender}, {"name": "Subject", "value": subject}],
        "body": {"data": base64.urlsafe_b64encode(text.encode()).decode()}}}


def deliver(monkeypatch, *mails):
    monkeypatch.setattr(li, "fetch", lambda known: [m for m in mails if m["id"] not in known])
    run(li.sync(force=True))


def mention(**extra):
    item = {"id": "x-1", "externalId": "1", "platform": "twitter", "actionType": "mention", "userName": "Bob",
            "userHandle": "@bob", "content": "does it do lien waivers?", "createdAt": store.now().isoformat(),
            "url": "https://x.com/bob/status/1", "status": "drafted", "draft": "It does.", "originalDraft": "It does.",
            "reply": None, **extra}
    store.ENGAGEMENT.insert(0, item)
    return item


def click(action, item, value=None, user="U_OK"):
    return send({"type": "block_actions", "user": {"id": user, "username": "charley"}, "trigger_id": "t",
                 "response_url": "https://hooks.slack.com/actions/x",
                 "actions": [{"action_id": action, "value": value or f"{item['id']}|{cards.fingerprint(item)}"}]})


def submit(action, item, text):
    return send({"type": "view_submission", "user": {"id": "U_OK", "username": "charley"}, "view": {
        "callback_id": action, "private_metadata": f"{item['id']}|{cards.fingerprint(item)}",
        "state": {"values": {"reply": {"text": {"value": text}}}}}})


def buttons(message):
    return [e["action_id"] for b in message["blocks"] if b["type"] == "actions" for e in b["elements"]]


# ── Reading the emails ───────────────────────────────────────

def test_comment_email_becomes_a_drafted_card(monkeypatch, fake_slack):  # noqa: F811
    llm = use_llm(monkeypatch, FakeLLM())
    deliver(monkeypatch, email())
    item, = store.ENGAGEMENT
    assert (item["userName"], item["content"], item["postText"]) == ("Cindy Dodd", COMMENT, POST)
    assert run(engagement.auto_draft()) == 1
    assert POST in llm.calls[-1]["prompt"] and COMMENT in llm.calls[-1]["prompt"]
    assert run(cards.sync()) == 1 and run(cards.sync()) == 0
    (method, message), = fake_slack.calls
    text = json.dumps(message)
    assert method == "chat.postMessage" and message["channel"] == "C123"
    assert COMMENT in text and "no waiver, no check" in text
    assert buttons(message) == ["eng_open", "eng_done", "eng_edit", "eng_dismiss"]
    deliver(monkeypatch, email())
    assert len(store.ENGAGEMENT) == 1


def test_link_keeps_the_comment_and_drops_sign_in_tokens(monkeypatch):
    use_llm(monkeypatch, FakeLLM())
    deliver(monkeypatch, email())
    assert store.ENGAGEMENT[0]["url"] == ("https://www.linkedin.com/feed/update/urn:li:activity:7001/?commentUrn="
                                          "urn%3Ali%3Acomment%3A%28activity%3A7001%2C7002%29")
    assert "SECRET" not in json.dumps(store.ENGAGEMENT)
    assert li.post_url("https://evil.example/feed/update/urn:li:activity:1") == li.FALLBACK_URL


@pytest.mark.parametrize("subject, sender, kept", [
    ("Cindy Dodd commented on your post", "LinkedIn <x@linkedin.com>", True),
    ("Cindy Dodd and 2 others commented on your post", "x@e.linkedin.com", True),
    ("Cindy Dodd replied to your comment", "x@linkedin.com", True),
    ("Cindy Dodd mentioned you in a comment", "x@linkedin.com", True),
    ("Cindy Dodd commented: how early?", "x@linkedin.com", True),
    ("Cindy Dodd also commented on Bob Lee's post", "x@linkedin.com", False),
    ("Cindy Dodd commented on Bob Lee's post", "x@linkedin.com", False),
    ("Cindy Dodd likes your post", "x@linkedin.com", False),
    ("Cindy Dodd commented on your post", "x@notlinkedin.com", False),
    ("Cindy Dodd commented on your post", "x@linkedin.com.evil.com", False),
])
def test_only_comments_for_us(subject, sender, kept):
    mail = li.parse(email(subject, sender))
    assert bool(mail) is kept
    assert not kept or mail["who"] == "Cindy Dodd"


def test_words_that_are_not_in_the_email_are_not_kept(monkeypatch):
    use_llm(monkeypatch, FakeLLM(read={"comment": "Great post, can I book a demo?", "post": POST}))
    deliver(monkeypatch, email())
    assert store.ENGAGEMENT[0]["content"] == "" and store.ENGAGEMENT[0]["postText"] == POST


def test_gmail_failure_is_reported_not_raised(monkeypatch):
    def broken(known):
        raise OSError("down")

    monkeypatch.setattr(li, "fetch", broken)
    assert "OSError" in run(li.sync(force=True))["lastError"] and not store.ENGAGEMENT


# ── Drafting ─────────────────────────────────────────────────

def test_a_failed_draft_waits_before_retrying_and_still_gets_a_card(monkeypatch, fake_slack):  # noqa: F811
    item = mention(status="new", draft=None)
    llm = use_llm(monkeypatch, FakeLLM(error=AgentRuntimeError("budget used up", 429)))
    assert run(engagement.auto_draft()) == 0 and run(engagement.auto_draft()) == 0
    assert len(llm.calls) == 1
    run(cards.sync())
    assert buttons(fake_slack.calls[0][1]) == ["eng_edit", "eng_dismiss"]
    item["draftTriedAt"] = 0
    llm.error = None
    assert run(engagement.auto_draft()) == 1


def test_old_items_are_left_alone(monkeypatch, fake_slack):  # noqa: F811
    llm = use_llm(monkeypatch, FakeLLM())
    mention(status="new", draft=None, createdAt="2026-01-01T00:00:00Z")
    assert run(engagement.auto_draft()) == 0 and run(cards.sync()) == 0
    assert not llm.calls and not fake_slack.calls


# ── Deciding in Slack ────────────────────────────────────────

@pytest.fixture
def x_posts(monkeypatch):
    sent = []

    class X:
        async def reply(self, text, to):
            sent.append((text, to))
            return {"id": "9", "url": "https://x.com/us/status/9"}

    monkeypatch.setattr("app.agents.publisher.build_x_publisher", lambda: X())
    return sent


def test_send_posts_to_x_once(fake_slack, x_posts):  # noqa: F811
    item = mention()
    value = f"{item['id']}|{cards.fingerprint(item)}"
    click("eng_send", item, value)
    click("eng_send", item, value)
    fake_slack.drain()
    assert x_posts == [("It does.", "1")] and item["reply"]["by"] == "Slack: charley"
    assert any("already replied" in n for n in fake_slack.notes)


def test_mark_replied_on_linkedin_never_touches_x(monkeypatch, fake_slack, x_posts):  # noqa: F811
    use_llm(monkeypatch, FakeLLM())
    deliver(monkeypatch, email())
    run(engagement.auto_draft())
    item = store.ENGAGEMENT[0]
    click("eng_send", item)
    fake_slack.drain()
    assert item["status"] == "drafted"
    click("eng_done", item)
    fake_slack.drain()
    assert item["status"] == "replied" and not x_posts
    assert item["humanDecision"]["outcome"] == "approved_unchanged"


def test_strangers_and_stale_cards_change_nothing(fake_slack, x_posts):  # noqa: F811
    item = mention()
    stale = f"{item['id']}|{cards.fingerprint(item)}"
    click("eng_send", item, user="U_STRANGER")
    item["draft"] = "Something else"
    click("eng_send", item, stale)
    fake_slack.drain()
    assert not x_posts and item["status"] == "drafted"
    assert "approver list" in fake_slack.notes[0] and "text changed" in fake_slack.notes[1]


def test_edit_saves_and_reports_errors_in_the_editor(fake_slack, x_posts):  # noqa: F811
    item = mention()
    click("eng_edit", item)
    assert fake_slack.calls[-1][0] == "views.open"
    assert "1-280" in submit("eng_edit", item, "x" * 281).json()["errors"]["reply"]
    assert not submit("eng_edit", item, "Yes, per payment.").content
    fake_slack.drain()
    assert item["draft"] == "Yes, per payment." and item["originalDraft"] == "It does." and not x_posts


def test_pasted_comment_gets_a_draft(monkeypatch, fake_slack):  # noqa: F811
    use_llm(monkeypatch, FakeLLM(read={"comment": "", "post": ""}))
    deliver(monkeypatch, email())
    item = store.ENGAGEMENT[0]
    assert run(engagement.auto_draft()) == 0
    run(cards.sync())
    assert "eng_comment" in buttons(fake_slack.calls[-1][1])
    submit("eng_comment", item, COMMENT)
    fake_slack.drain()
    assert item["content"] == COMMENT and item["status"] == "drafted"
    assert "eng_comment" not in buttons(fake_slack.calls[-1][1])


def test_dismiss(fake_slack):  # noqa: F811
    item = mention()
    click("eng_dismiss", item)
    fake_slack.drain()
    assert item["status"] == "dismissed"
