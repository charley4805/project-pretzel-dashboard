"""
Agent API smoke tests (template mode — no network, no DB).

    cd backend && pip install pytest && pytest -q
"""

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from tests.conftest import make_conversation  # noqa: E402

client = TestClient(app)
assert client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"}).status_code == 200
BASE = "/api/admin/agents"


def test_static_routes_not_shadowed_by_agent_type():
    # /vault used to be swallowed by /{agent_type} and return 400.
    assert client.get(f"{BASE}/vault").status_code == 200
    assert client.get(f"{BASE}/runtime").json()["mode"] == "template"
    assert client.get(f"{BASE}/support").status_code == 200
    assert client.get(f"{BASE}/not-a-type").status_code == 404


def test_conversations_match_frontend_shape():
    make_conversation("t-shape", "How do I invite my framer to a project?")
    convs = client.get(f"{BASE}/support/conversations").json()
    required = {"id", "userName", "email", "status", "priority", "tags", "ticketNumber", "lastMessage", "messages"}
    assert convs and all(required <= c.keys() for c in convs)


def test_support_reply_draft_and_send():
    make_conversation("2", "Can I get a refund for last month?")
    r = client.post(f"{BASE}/support/conversations/2/reply", json={})
    assert r.status_code == 200 and r.json()["source"] == "template" and r.json()["reply"]
    before = len(client.get(f"{BASE}/support/conversations/2").json()["messages"])
    client.post(f"{BASE}/support/conversations/2/reply", json={"send": True})
    after = len(client.get(f"{BASE}/support/conversations/2").json()["messages"])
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
    # Too long for X: never cut off mid-sentence; it waits for a human with the reason attached.
    assert p["variants"]["twitter"] == "x" * 500
    assert p["overLimit"] == ["twitter"] and p["status"] == "needs_review"


def test_activity_feed_records_agent_work():
    feed = client.get(f"{BASE}/overview").json()["recent_activity"]
    assert any("Scored lead" in a["action"] for a in feed)


# ── Settings ────────────────────────────────────────────────────────────────

def test_critical_ticket_auto_escalates_on_send():
    make_conversation("1", "Urgent: 500 errors are blocking our whole team.", priority="critical")
    r = client.post(f"{BASE}/support/conversations/1/reply", json={"send": True}).json()
    assert r["needsEscalation"] and r["autoEscalated"]
    conv = client.get(f"{BASE}/support/conversations/1").json()
    assert conv["status"] == "escalated" and conv["messages"][-1]["type"] == "system"


def test_settings_bundle_and_validation():
    s = client.get(f"{BASE}/settings").json()
    assert set(s["configs"]) == {"support", "social", "leadgen"}
    assert {m["id"] for m in s["options"]["models"]} >= {"claude-opus-5-5", "claude-haiku-5-5"}
    assert "temperature" not in s["configs"]["support"]
    assert s["configs"]["support"]["effectiveSystemPrompt"]
    assert client.put(f"{BASE}/settings/support", json={"model": "gpt-4"}).status_code == 422
    assert client.put(f"{BASE}/settings/support", json={"temperature": 0.7}).status_code == 422
    assert client.put(f"{BASE}/settings/leadgen", json={"scoringWeights": {
        "problemFit": 0, "intentSignals": 0, "profileFit": 0, "accessibility": 0}}).status_code == 422
    assert client.get(f"{BASE}/settings/nope").status_code == 404


def test_custom_instructions_reach_the_system_prompt():
    r = client.put(f"{BASE}/settings/support", json={"customInstructions": "Always sign off as Pretzel Pete."})
    assert r.status_code == 200 and "Pretzel Pete" in r.json()["effectiveSystemPrompt"]
    client.post(f"{BASE}/settings/support/reset")
    assert "Pretzel Pete" not in client.get(f"{BASE}/settings/support").json()["effectiveSystemPrompt"]


def test_paused_agent_returns_409_and_shows_offline():
    client.put(f"{BASE}/settings/social", json={"enabled": False})
    try:
        r = client.post(f"{BASE}/social/generate-post", json={"brief": "hi", "platforms": ["twitter"]})
        assert r.status_code == 409
        agents = client.get(f"{BASE}/social").json()
        assert all(a["status"] == "offline" for a in agents)
    finally:
        client.put(f"{BASE}/settings/social", json={"enabled": True})
    assert client.post(f"{BASE}/social/generate-post", json={"brief": "hi", "platforms": ["twitter"]}).status_code == 200


def test_scoring_weights_and_threshold_drive_the_score():
    lead = {"lead": {"id": "l98", "name": "Weights"}}
    base = client.post(f"{BASE}/leads/score", json=lead).json()
    client.put(f"{BASE}/settings/leadgen", json={"qualifyThreshold": 100})
    try:
        strict = client.post(f"{BASE}/leads/score", json=lead).json()
        assert strict["score"] == base["score"] and not strict["qualifies"]
        client.put(f"{BASE}/settings/leadgen", json={"scoringWeights": {
            "problemFit": 100, "intentSignals": 0, "profileFit": 0, "accessibility": 0}})
        assert client.post(f"{BASE}/leads/score", json=lead).json()["score"] == base["score"] + 5
    finally:
        client.post(f"{BASE}/settings/leadgen/reset")


def test_prohibited_words_are_flagged_and_hashtags_added():
    client.put(f"{BASE}/settings/social", json={"prohibitedWords": ["leverage"], "brandedHashtags": ["PretzelBuilt"]})
    try:
        p = client.post(f"{BASE}/social/generate-post",
                        json={"brief": "We leverage shared drawings", "platforms": ["linkedin"]}).json()
        assert "leverage" in p["flaggedWords"] and p["status"] == "needs_review"
        assert p["hashtags"][0] == "#PretzelBuilt"
    finally:
        client.post(f"{BASE}/settings/social/reset")


def test_settings_test_run_writes_nothing():
    make_conversation("6", "When does my billing cycle reset?")
    before_conv = client.get(f"{BASE}/support/conversations/6").json()
    before_feed = len(client.get(f"{BASE}/activity").json())
    for kind, body in [("support", {"input": "Can I get a refund?"}),
                       ("leadgen", {"config": {"qualifyThreshold": 10}}),
                       ("social", {"input": "Launch week", "config": {"enabled": False}})]:
        r = client.post(f"{BASE}/settings/{kind}/test", json=body)
        assert r.status_code == 200, r.text
        assert r.json()["output"] and r.json()["systemPrompt"]
    assert client.get(f"{BASE}/support/conversations/6").json() == before_conv
    assert len(client.get(f"{BASE}/activity").json()) == before_feed
    # Unsaved test config must not leak into the saved one.
    assert client.get(f"{BASE}/settings/leadgen").json()["qualifyThreshold"] == 70
    assert "settings-test" not in [c["id"] for c in client.get(f"{BASE}/support/conversations").json()]
