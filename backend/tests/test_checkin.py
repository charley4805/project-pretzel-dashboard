"""Daily check-in: the orchestrator collects what each agent finished today."""
import asyncio
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app.agents import checkin, orchestrator as orc, sales_ops, store
from app.agents.config import store as config_store
from app.main import app
from tests.conftest import make_conversation

client = TestClient(app)
client.post("/api/auth/login", json={"email": "Admin@Example.com", "password": "correct horse"})
API = "/api/admin/agents/orchestrator/checkin"

# 18:30 in New York on 18 Dec = 23:30 UTC; "today" there started at 05:00 UTC.
NOW = dt.datetime(2026, 12, 18, 23, 30, tzinfo=dt.timezone.utc)
TODAY = "2026-12-18T15:00:00+00:00"
YESTERDAY_NY = "2026-12-18T03:00:00+00:00"  # still 17 Dec in New York


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clean():
    orc.reset_state()
    sales_ops.reset()
    store.POSTS.clear(); store.ENGAGEMENT.clear(); store.LEADS.clear(); store.CONVERSATIONS.clear()
    yield
    orc.reset_state()
    sales_ops.reset()
    store.POSTS.clear(); store.ENGAGEMENT.clear(); store.LEADS.clear(); store.CONVERSATIONS.clear()
    config_store.reset("leadgen")


def _seed_day():
    store.POSTS.extend([
        {"id": "p1", "status": "published", "publishedAt": TODAY, "createdAt": TODAY, "approvedAt": TODAY},
        {"id": "p2", "status": "published", "publishedAt": YESTERDAY_NY, "createdAt": YESTERDAY_NY},
        {"id": "p3", "status": "draft", "createdAt": TODAY},
        {"id": "p4", "status": "needs_review", "createdAt": YESTERDAY_NY},
    ])
    store.ENGAGEMENT.extend([
        {"id": "m1", "status": "replied", "createdAt": TODAY, "reply": {"at": TODAY}},
        {"id": "m2", "status": "new", "createdAt": TODAY},
    ])
    store.LEADS.update({
        "l1": {"id": "l1", "createdAt": TODAY, "scoredAt": TODAY, "score": 80, "stage": "qualified", "repliedAt": TODAY},
        "l2": {"id": "l2", "createdAt": TODAY, "score": None, "stage": "discovered"},
    })
    sales_ops.MESSAGES.extend([
        {"id": "e1", "status": "sent", "sentAt": TODAY, "createdAt": TODAY},
        {"id": "e2", "status": "sent", "sentAt": YESTERDAY_NY, "createdAt": YESTERDAY_NY},
        {"id": "e3", "status": "draft", "createdAt": TODAY},
    ])
    sales_ops.SUPPRESSED["x@y.com"] = {"reason": "unsubscribe link", "at": TODAY}
    conv = make_conversation("t1", "Help with my invoice")
    conv["status"] = "active"
    conv["messages"][0]["at"] = TODAY
    conv["messages"].append({"id": "r1", "type": "agent", "content": "On it", "at": TODAY})


def _done(entry, agent_id):
    r = next(a for a in entry["agents"] if a["agentId"] == agent_id)
    return {m["label"]: m["value"] for m in r["done"]}, {m["label"]: m["value"] for m in r["open"]}, r


def test_counts_only_today_in_the_operators_time_zone():
    _seed_day()
    entry = run(checkin.run("America/New_York", at=NOW))
    assert entry["date"] == "2026-12-18" and entry["timezone"] == "America/New_York"

    done, open_, _ = _done(entry, "ma-1")
    assert done == {"Posts published": 1, "Posts drafted": 2, "Posts approved": 1}  # p2 was yesterday in NY
    assert open_["Awaiting approval"] == 2

    done, open_, _ = _done(entry, "lg-3")
    assert done["Emails sent"] == 1 and done["Replies received"] == 1 and done["Opt-outs and bounces"] == 1
    assert open_["Drafts awaiting approval"] == 1

    assert _done(entry, "ma-2")[0] == {"Replies sent": 1, "New mentions": 2}
    assert _done(entry, "lg-2")[0] == {"Leads added": 2, "Leads scored": 1, "Qualified": 1}
    done, open_, _ = _done(entry, "sa-3")
    assert done == {"Replies sent": 1, "Tickets with new customer email": 1} and open_["Waiting on our reply"] == 1


def test_template_standup_without_claude_names_blockers_and_moves():
    _seed_day()
    entry = run(checkin.run("America/New_York", at=NOW))
    s = entry["summary"]
    assert entry["source"] == "template"
    assert s["headline"].startswith("Today: 1 posts published, 1 cold emails sent, 2 replies sent")
    assert any("dry run" in g or "Cold email is off" in g or "Gmail" in g for g in s["gaps"])
    assert {"agentId": "ma-1", "move": "Clear 2 awaiting approval"} in s["nextMoves"]
    _, _, orch = _done(entry, "or-1")
    assert orch["status"] == "blocked" and "No monthly goal" in orch["blockers"][0]


def test_api_runs_saves_and_keeps_one_manual_report_per_day():
    _seed_day()
    first = client.post(API, json={"timezone": "America/New_York"}).json()
    second = client.post(API, json={"timezone": "America/New_York"}).json()
    body = client.get(API).json()
    assert body["latest"]["id"] == second["id"] and body["timezone"] == "America/New_York"
    assert [h["id"] for h in body["history"]] == [second["id"]]  # rerun replaced the day's manual report
    assert client.get(f"{API}/{second['id']}").json()["date"] == second["date"]
    assert client.get(f"{API}/{first['id']}").status_code == 404
    assert any(a["action"] == "Daily check-in" for a in store.ACTIVITIES[:3])


def test_bad_time_zone_falls_back_to_utc():
    entry = run(checkin.run("Not/AZone", at=NOW))
    assert entry["timezone"] == "UTC"


def test_auto_checkin_once_a_day_after_the_hour(monkeypatch):
    monkeypatch.setenv("CHECKIN_HOUR", "18")
    orc.STATE["checkinTimezone"] = "America/New_York"
    early = dt.datetime(2026, 12, 18, 20, 0, tzinfo=dt.timezone.utc)  # 15:00 NY
    assert run(checkin.maybe_auto(early)) is None
    made = run(checkin.maybe_auto(NOW))
    assert made and made["auto"] and made["date"] == "2026-12-18"
    assert run(checkin.maybe_auto(NOW + dt.timedelta(minutes=15))) is None  # already done today
    assert run(checkin.maybe_auto(NOW + dt.timedelta(days=1))) is not None


def test_checkins_survive_a_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("ORCHESTRATOR_STATE_PATH", str(tmp_path / "orc.json"))
    entry = run(checkin.run("UTC", at=NOW))
    orc.reset_state()
    orc.restore()
    assert orc.STATE["checkins"][0]["id"] == entry["id"] and orc.STATE["checkinTimezone"] == "UTC"


def test_blockers_read_cleanly_and_each_comes_with_a_fix(monkeypatch):
    from app.agents import engagement, publisher

    monkeypatch.setenv("TWITTER_BEARER_TOKEN", "b")
    monkeypatch.setenv("TWITTER_USERNAME", "projectpretzel")
    monkeypatch.setattr(publisher, "x_configured", lambda: False)
    monkeypatch.setitem(engagement.STATUS, "lastError",
                        "X API credits are used up, so mentions can't be read or replied to. "
                        "Top up at console.x.com → Billing → Credits")
    monkeypatch.setitem(engagement.STATUS, "lastErrorCode", 402)
    monkeypatch.setitem(engagement.STATUS, "canReply", True)  # stale: the check-in asks live
    start, end = checkin.window(NOW.date(), checkin.zone("UTC"))
    by = {r["agentId"]: r for r in checkin.collect(start, end)}

    eng = by["ma-2"]
    assert eng["blockers"][0].startswith("X API credits are used up")  # not "X: X ..."
    assert any("Connect X account" in b for b in eng["blockers"])
    assert {f["href"] for f in eng["fixes"]} == {"https://console.x.com", "/admin/agents/settings?tab=integrations"}

    assert by["lg-2"]["status"] == "blocked"
    assert by["lg-2"]["fixes"] == [checkin.FIX_IMPORT]

    out = by["lg-3"]
    assert any("postal address" in b for b in out["blockers"])
    assert checkin.FIX_OUTREACH in out["fixes"] and checkin.FIX_IMPORT in out["fixes"]

    assert checkin.FIX_GOAL in by["or-1"]["fixes"]
    assert all(isinstance(r["fixes"], list) for r in by.values())


def test_source_prefix_is_added_only_when_missing():
    assert checkin._source_error("X", "X answered 503: down") == "X answered 503: down"
    assert checkin._source_error("Gmail", "token expired") == "Gmail: token expired"
