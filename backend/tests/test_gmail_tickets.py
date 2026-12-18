"""
Gmail ticket source: threads become conversations, samples go away, replies go
out on the thread, and console statuses survive a restart. No network: the
Gmail client is a fake that records what was sent.
"""
import base64
import copy
import email
import time

import pytest
from fastapi.testclient import TestClient

from app.agents import gmail_tickets, store
from app.main import app

client = TestClient(app)
assert client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"}).status_code == 200
BASE = "/api/admin/agents/support"
ACCOUNT = "admin@projectpretzel.org"


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def gmail_msg(mid, sender, body, *, ms, sent=False, subject="Help: can't upload drawings", html=False, msg_id=None):
    part = {"mimeType": "text/html" if html else "text/plain", "body": {"data": b64(body)}}
    return {
        "id": mid,
        "labelIds": ["SENT"] if sent else ["INBOX", "UNREAD"],
        "internalDate": str(ms),
        "snippet": body[:40],
        "payload": {
            "mimeType": "multipart/alternative",
            "headers": [
                {"name": "From", "value": sender},
                {"name": "To", "value": ACCOUNT},
                {"name": "Subject", "value": subject},
                {"name": "Message-ID", "value": msg_id or f"<{mid}@mail.example>"},
            ],
            "parts": [part, {"mimeType": "application/pdf", "filename": "plan.pdf", "body": {"attachmentId": "x"}}],
        },
    }


class _Call:
    def __init__(self, value):
        self.value = value

    def execute(self):
        if isinstance(self.value, Exception):
            raise self.value
        return copy.deepcopy(self.value)


class FakeGmail:
    """Just enough of googleapiclient's Gmail resource for the ticket source."""

    def __init__(self, threads):
        self.threads_by_id = threads
        self.sent = []
        self.gets = 0
        self.send_error = None

    def users(self):
        return self

    def getProfile(self, userId):
        return _Call({"emailAddress": ACCOUNT})

    def threads(self):
        fake = self

        class Threads:
            def list(self, userId, q, maxResults):
                return _Call({"threads": [{"id": t["id"], "historyId": t["historyId"]} for t in fake.threads_by_id.values()]})

            def get(self, userId, id, format):
                fake.gets += 1
                return _Call(fake.threads_by_id[id])

        return Threads()

    def messages(self):
        fake = self

        class Messages:
            def send(self, userId, body):
                if fake.send_error:
                    return _Call(fake.send_error)
                fake.sent.append(body)
                return _Call({"id": f"sent-{len(fake.sent)}", "threadId": body["threadId"]})

        return Messages()


NOW = int(time.time() * 1000)


@pytest.fixture
def gmail(monkeypatch, tmp_path):
    saved = copy.deepcopy(store.CONVERSATIONS)
    for k in gmail_tickets.REQUIRED_ENV:
        monkeypatch.setenv(k, "x")
    monkeypatch.setenv("SUPPORT_STATE_PATH", str(tmp_path / "support-state.json"))
    fake = FakeGmail({
        "t1": {"id": "t1", "historyId": "1", "messages": [
            gmail_msg("m1", "Dana Ruiz <dana@builder.co>", "Uploads fail on 40MB PDFs.\n\nThanks,\nDana", ms=NOW - 60_000),
        ]},
        "t2": {"id": "t2", "historyId": "5", "messages": [
            gmail_msg("m2", "Lee <lee@gc.com>", "<p>URGENT: we're locked out of the project</p>", ms=NOW - 3_600_000, html=True),
            gmail_msg("m3", f"Pretzel Support <{ACCOUNT}>", "Looking into it now.", ms=NOW - 3_000_000, sent=True),
        ]},
    })
    monkeypatch.setattr(gmail_tickets, "_build_service", lambda: fake)
    monkeypatch.setattr(gmail_tickets, "_granted_scopes", lambda: {"https://www.googleapis.com/auth/gmail.readonly",
                                                                    "https://www.googleapis.com/auth/gmail.send"})
    monkeypatch.setattr(gmail_tickets, "_last_sync", 0.0)
    gmail_tickets._META.clear()
    gmail_tickets._state.clear()
    monkeypatch.setattr(gmail_tickets, "_state_loaded", False)
    yield fake
    store.CONVERSATIONS.clear()
    store.CONVERSATIONS.update(saved)
    gmail_tickets._META.clear()
    gmail_tickets._state.clear()
    gmail_tickets.STATUS.update(configured=False, connected=False, account=None, canSend=None, lastError=None)


def test_without_gmail_the_console_is_empty_not_fake():
    src = client.get(f"{BASE}/source").json()
    assert src["source"] == "none" and src["configured"] is False
    assert not any(c.get("sample") for c in client.get(f"{BASE}/conversations").json())


def test_gmail_threads_become_tickets(gmail):
    convs = [c for c in client.get(f"{BASE}/conversations").json() if c["id"].startswith("gm-")]
    assert [c["id"] for c in convs] == ["gm-t1", "gm-t2"]  # newest activity first
    dana, lee = convs
    assert dana["userName"] == "Dana Ruiz" and dana["email"] == "dana@builder.co"
    assert dana["status"] == "active" and dana["unread"] == 1  # customer spoke last
    assert dana["messages"][0]["type"] == "system" and "can't upload drawings" in dana["messages"][0]["content"]
    assert dana["messages"][1]["content"].startswith("Uploads fail")
    assert lee["status"] == "waiting" and lee["unread"] == 0  # we replied last
    assert lee["priority"] == "high"
    assert lee["messages"][1]["content"] == "URGENT: we're locked out of the project"  # HTML stripped
    assert lee["messages"][2]["type"] == "agent"

    src = client.get(f"{BASE}/source").json()
    assert src["source"] == "gmail" and src["account"] == ACCOUNT and src["canSend"] is True


def test_only_changed_threads_are_refetched(gmail):
    client.post(f"{BASE}/sync")
    first = gmail.gets
    client.post(f"{BASE}/sync")
    assert gmail.gets == first  # historyIds unchanged
    gmail.threads_by_id["t1"]["historyId"] = "2"
    client.post(f"{BASE}/sync")
    assert gmail.gets == first + 1


def test_reply_goes_out_on_the_thread(gmail):
    client.post(f"{BASE}/sync")
    r = client.post(f"{BASE}/conversations/gm-t1/messages", json={"content": "Try the desktop uploader.", "agentName": "Operator"})
    assert r.status_code == 200, r.text
    assert r.json()["type"] == "agent" and r.json()["agentName"] == "Operator"
    body = gmail.sent[0]
    assert body["threadId"] == "t1"
    mime = email.message_from_bytes(base64.urlsafe_b64decode(body["raw"]))
    assert mime["To"] == "dana@builder.co"
    assert mime["Subject"] == "Re: Help: can't upload drawings"
    assert mime["In-Reply-To"] == "<m1@mail.example>"
    assert "desktop uploader" in mime.get_payload()
    conv = client.get(f"{BASE}/conversations/gm-t1").json()
    assert conv["status"] == "waiting" and conv["unread"] == 0


def test_read_only_token_fails_loudly_and_records_nothing(gmail):
    from googleapiclient.errors import HttpError

    class Resp(dict):
        status = 403
        reason = "Forbidden"

    client.post(f"{BASE}/sync")
    gmail.send_error = HttpError(Resp(), b'{"error": {"message": "Insufficient Permission"}}')
    before = len(client.get(f"{BASE}/conversations/gm-t1").json()["messages"])
    r = client.post(f"{BASE}/conversations/gm-t1/messages", json={"content": "hello"})
    assert r.status_code == 403 and "gmail.send" in r.json()["detail"]
    assert len(client.get(f"{BASE}/conversations/gm-t1").json()["messages"]) == before
    assert client.get(f"{BASE}/source").json()["canSend"] is False


def test_agent_cannot_auto_send_email(gmail):
    client.post(f"{BASE}/sync")
    assert client.post(f"{BASE}/conversations/gm-t1/reply", json={"send": True}).status_code == 409
    draft = client.post(f"{BASE}/conversations/gm-t1/reply", json={}).json()
    assert draft["reply"] and not gmail.sent


def test_resolved_survives_restart_and_reopens_on_new_mail(gmail):
    client.post(f"{BASE}/sync")
    assert client.post(f"{BASE}/conversations/gm-t1/status", json={"status": "resolved"}).json()["status"] == "resolved"

    # Simulate a redeploy: memory gone, state file remains.
    gmail_tickets._META.clear()
    gmail_tickets._state.clear()
    gmail_tickets._state_loaded = False
    store.CONVERSATIONS.pop("gm-t1")
    client.post(f"{BASE}/sync")
    assert client.get(f"{BASE}/conversations/gm-t1").json()["status"] == "resolved"

    # The customer writes again: the ticket reopens.
    t1 = gmail.threads_by_id["t1"]
    t1["messages"].append(gmail_msg("m9", "Dana Ruiz <dana@builder.co>", "Still failing.", ms=NOW))
    t1["historyId"] = "9"
    client.post(f"{BASE}/sync")
    conv = client.get(f"{BASE}/conversations/gm-t1").json()
    assert conv["status"] == "active" and conv["unread"] == 2


def test_quoted_history_is_stripped():
    text = "Thanks, that worked!\n\nOn Mon, Dec 14, 2026 at 9:00 AM Pretzel Support <s@p.org>\nwrote:\n> old stuff\n"
    assert gmail_tickets.strip_quoted(text) == "Thanks, that worked!"
    assert gmail_tickets.strip_quoted("New info\n> quoted line\nmore") == "New info\nmore"


def test_sync_errors_are_reported_not_raised(gmail, monkeypatch):
    def boom():
        raise RuntimeError("invalid_grant")

    monkeypatch.setattr(gmail_tickets, "_build_service", boom)
    src = client.post(f"{BASE}/sync").json()
    assert src["source"] == "none" and "invalid_grant" in src["lastError"]
    assert not any(c["id"].startswith("gm-") for c in client.get(f"{BASE}/conversations").json())


def test_quote_marker_does_not_swallow_a_line_that_starts_with_on():
    text = "On Tuesday the upload failed.\nIt says 413.\n\nOn Mon, Dec 14, 2026 at 9:00 AM Support <s@p.org> wrote:\n> hi"
    assert gmail_tickets.strip_quoted(text) == "On Tuesday the upload failed.\nIt says 413."


def test_console_notes_survive_a_resync(gmail):
    client.post(f"{BASE}/sync")
    client.post("/api/admin/agents/support/escalate", json={"conversation_id": "gm-t1", "reason": "Needs engineering"})
    t1 = gmail.threads_by_id["t1"]
    t1["messages"].append(gmail_msg("m9", "Dana Ruiz <dana@builder.co>", "Any update?", ms=NOW))
    t1["historyId"] = "9"
    client.post(f"{BASE}/sync")
    conv = client.get(f"{BASE}/conversations/gm-t1").json()
    kinds = [(m["type"], m["content"][:20]) for m in conv["messages"]]
    assert kinds[-2][0] == "system" and "Needs engineering" in conv["messages"][-2]["content"]
    assert kinds[-1] == ("customer", "Any update?")
    assert conv["status"] == "escalated"  # a new customer email doesn't un-escalate
