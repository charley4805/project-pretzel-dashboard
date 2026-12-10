"""
Agent API smoke tests (template mode — no network, no DB).

    cd backend && pip install pytest && pytest -q
"""
import os

os.environ["AGENT_ENABLE_LLM"] = "false"
os.environ.pop("DATABASE_URL", None)

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

client = TestClient(app)
BASE = "/api/admin/agents"


def test_static_routes_not_shadowed_by_agent_type():
    # /vault used to be swallowed by /{agent_type} and return 400.
    assert client.get(f"{BASE}/vault").status_code == 200
    assert client.get(f"{BASE}/runtime").json()["mode"] == "template"
    assert client.get(f"{BASE}/support").status_code == 200
    assert client.get(f"{BASE}/not-a-type").status_code == 404


def test_conversations_match_frontend_shape():
    convs = client.get(f"{BASE}/support/conversations").json()
    required = {"id", "userName", "email", "status", "priority", "tags", "ticketNumber", "lastMessage", "messages"}
    assert convs and all(required <= c.keys() for c in convs)


def test_support_reply_draft_and_send():
    r = client.post(f"{BASE}/support/conversations/1/reply", json={})
    assert r.status_code == 200 and r.json()["source"] == "template" and r.json()["reply"]
    before = len(client.get(f"{BASE}/support/conversations/1").json()["messages"])
    client.post(f"{BASE}/support/conversations/1/reply", json={"send": True})
    after = len(client.get(f"{BASE}/support/conversations/1").json()["messages"])
    assert after == before + 1
    assert client.post(f"{BASE}/support/conversations/nope/reply", json={}).status_code == 404


def test_lead_score_upserts_unknown_lead_and_ignores_unknown_fields():
    r = client.post(f"{BASE}/leads/score", json={"lead": {"id": "l99", "name": "Test", "score": 90, "evil": 1}})
    assert r.status_code == 200
    lead = r.json()["lead"]
    assert lead["stage"] == "qualified" and "evil" not in lead


def test_outreach_and_social_generation():
    d = client.post(f"{BASE}/leads/outreach-draft", json={"lead": {"id": "l1"}, "channel": "twitter"}).json()
    assert d["message"] and d["channel"] == "twitter"
    p = client.post(f"{BASE}/social/generate-post", json={"brief": "x" * 500, "platforms": ["twitter", "linkedin"]}).json()
    assert len(p["variants"]["twitter"]) <= 280


def test_activity_feed_records_agent_work():
    feed = client.get(f"{BASE}/overview").json()["recent_activity"]
    assert any("Scored lead" in a["action"] for a in feed)
