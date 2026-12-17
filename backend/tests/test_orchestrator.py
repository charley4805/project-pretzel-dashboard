"""Growth orchestrator: pacing maths, planning rules, approval gate, month rollover, persistence."""
import asyncio
import datetime as dt

import pytest
from fastapi.testclient import TestClient

from app.agents import orchestrator as orc
from app.agents import social_ops, store
from app.agents.config import store as config_store
from app.main import app

client = TestClient(app)
client.post("/api/auth/login", json={"email": "Admin@Example.com", "password": "correct horse"})

MID_DEC = dt.datetime(2026, 12, 16, 15, 0, tzinfo=dt.timezone.utc)  # ~50% through December
API = "/api/admin/agents/orchestrator"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    orc.reset_state()
    config_store.reset("social")
    store.POSTS[:] = [p for p in store.POSTS if p.get("origin") != "autopilot"]
    social_ops.AUTOPILOT_STATE["topicIndex"] = 0
    readings = {"value": 10.0, "reason": ""}

    async def fake(start, end):
        return (readings["value"], readings["reason"])

    for key in orc.COLLECTORS:
        monkeypatch.setitem(orc.COLLECTORS, key, fake)

    async def no_topics(days=30):
        return [], ""

    monkeypatch.setattr(orc, "topic_performance", no_topics)
    yield readings
    orc.reset_state()
    config_store.reset("social")


def goal(**kw):
    base = {"metric": "signups", "target": 100, "month": "2026-12", "minPostsPerWeek": 3, "maxPostsPerWeek": 14,
            "autoApply": False, "repeat": True, "runHourUtc": 13}
    base.update(kw)
    return base


# ── Pace ────────────────────────────────────────────────────

@pytest.mark.parametrize("value,status", [(10, "at_risk"), (35, "behind"), (45, "on_track"), (60, "ahead"), (100, "achieved")])
def test_pace_status_bands(value, status):
    pace = orc.compute_pace(goal(), value, at=MID_DEC)
    assert pace["status"] == status
    assert 0.5 < pace["elapsedFraction"] < 0.51


def test_pace_numbers():
    pace = orc.compute_pace(goal(), 40, at=MID_DEC)
    assert pace["percentComplete"] == 40.0
    assert pace["projected"] == pytest.approx(40 / pace["elapsedFraction"], rel=1e-3)
    assert pace["neededPerDay"] == pytest.approx(60 / pace["daysLeft"], rel=1e-2)


def test_too_early_to_judge_and_unmeasurable():
    assert orc.compute_pace(goal(), 0, at=dt.datetime(2026, 12, 2, tzinfo=dt.timezone.utc))["status"] == "early"
    assert orc.compute_pace(goal(), None, at=MID_DEC)["status"] == "unknown"


def test_level_metric_measures_growth_from_baseline():
    g = goal(metric="knot_contractors", target=600, baseline=500)
    pace = orc.compute_pace(g, 520, at=MID_DEC)
    assert (pace["progress"], pace["goalAmount"]) == (20, 100)
    assert pace["status"] == "at_risk"
    assert orc.compute_pace(goal(metric="knot_contractors", target=600), 520, at=MID_DEC)["status"] == "unknown"


@pytest.mark.parametrize("status,current,expected", [
    ("at_risk", 5, 8), ("behind", 5, 7), ("on_track", 5, 5), ("ahead", 5, 5),
    ("at_risk", 12, 14),  # capped by max
    ("behind", 1, 3),     # lifted to min
])
def test_cadence_moves_one_notch(status, current, expected):
    assert orc.cadence_target(status, current, 3, 14) == expected


# ── API: goal ───────────────────────────────────────────────

def test_set_goal_and_read_live_pace(clean):
    clean["value"] = 42
    body = client.put(f"{API}/goal", json=goal(month=None)).json()
    assert body["goal"]["metric"] == "signups"
    assert body["goal"]["month"] == orc.current_month()
    assert body["pace"]["value"] == 42
    assert {m["key"] for m in body["metrics"]} >= {"signups", "mrr", "knot_contractors"}
    assert next(a for a in store.AGENTS if a["id"] == "or-1")["status"] == "online"


@pytest.mark.parametrize("bad", [
    {"metric": "signups", "target": 0},
    {"metric": "pageviews", "target": 10},
    {"metric": "signups", "target": 10, "month": "2026-13"},
    {"metric": "signups", "target": 10, "minPostsPerWeek": 9, "maxPostsPerWeek": 4},
    {"metric": "signups", "target": 10, "surprise": True},
])
def test_goal_validation(bad):
    assert client.put(f"{API}/goal", json=bad).status_code == 422


def test_level_goal_captures_baseline_and_keeps_it_on_edit(clean):
    clean["value"] = 500
    client.put(f"{API}/goal", json=goal(metric="knot_contractors", target=600, month=None))
    clean["value"] = 530
    body = client.put(f"{API}/goal", json=goal(metric="knot_contractors", target=650, month=None)).json()
    assert body["goal"]["baseline"] == 500       # editing the target doesn't reset progress
    assert body["pace"]["progress"] == 30


def test_clear_goal():
    client.put(f"{API}/goal", json=goal(month=None))
    body = client.delete(f"{API}/goal").json()
    assert body["goal"] is None and body["pace"] is None


# ── Planning ────────────────────────────────────────────────

def _set(**kw):
    run(orc.set_goal(orc.GoalIn(**goal(**kw))))


def test_behind_proposes_cadence_but_waits_for_a_human(clean):
    config_store.update("social", {"autopilot": {"enabled": True, "postsPerWeek": 5}})
    _set()
    clean["value"] = 10  # at risk
    res = run(orc.tick(at=MID_DEC))
    assert res["action"] == "planned" and res["status"] == "at_risk"
    plan = orc.STATE["plans"][0]
    cadence = next(a for a in plan["actions"] if a["type"] == "set_cadence")
    assert cadence["status"] == "proposed"
    assert cadence["change"]["autopilot.postsPerWeek"] == {"from": 5, "to": 8}
    assert config_store.get("social").autopilot.postsPerWeek == 5     # untouched until approved
    assert plan["source"] == "template" and "Status: at risk" in plan["brief"]["summary"]

    r = client.post(f"{API}/plans/{plan['id']}/actions/{cadence['id']}/apply")
    assert r.status_code == 200 and r.json()["status"] == "applied"
    assert config_store.get("social").autopilot.postsPerWeek == 8


def test_cadence_cooldown_stops_daily_ratcheting(clean):
    config_store.update("social", {"autopilot": {"enabled": True, "postsPerWeek": 5}})
    _set(autoApply=True)
    clean["value"] = 10
    run(orc.tick(at=MID_DEC))
    assert config_store.get("social").autopilot.postsPerWeek == 8
    run(orc.tick(at=MID_DEC + dt.timedelta(days=1)))
    assert not any(a["type"] == "set_cadence" for a in orc.STATE["plans"][0]["actions"])
    assert config_store.get("social").autopilot.postsPerWeek == 8
    orc.STATE["lastCadenceChangeAt"] = (MID_DEC - dt.timedelta(days=8)).isoformat()
    run(orc.tick(at=MID_DEC + dt.timedelta(days=2)))
    assert config_store.get("social").autopilot.postsPerWeek == 12


def test_on_track_changes_nothing(clean):
    config_store.update("social", {"autopilot": {"enabled": True, "postsPerWeek": 5}})
    _set(autoApply=True)
    clean["value"] = 50
    run(orc.tick(at=MID_DEC))
    assert orc.STATE["plans"][0]["actions"] == []
    assert config_store.get("social").autopilot.postsPerWeek == 5


def test_autopilot_off_is_a_proposal_never_auto_applied(clean):
    _set(autoApply=True)
    clean["value"] = 10
    run(orc.tick(at=MID_DEC))
    actions = {a["type"]: a for a in orc.STATE["plans"][0]["actions"]}
    assert actions["enable_autopilot"]["status"] == "proposed"
    assert config_store.get("social").autopilot.enabled is False


def test_unmeasurable_metric_never_steers(clean):
    config_store.update("social", {"autopilot": {"enabled": True, "postsPerWeek": 5}})
    _set(autoApply=True)
    clean.update(value=None, reason="Pretzel.io database unavailable (OperationalError)")
    run(orc.tick(at=MID_DEC))
    plan = orc.STATE["plans"][0]
    assert plan["actions"] == []
    assert plan["pace"]["status"] == "unknown"
    assert "database unavailable" in plan["brief"]["summary"]
    assert config_store.get("social").autopilot.postsPerWeek == 5


def test_reorders_topics_by_what_converted(clean, monkeypatch):
    topics = ["A topic", "B topic", "C topic"]
    config_store.update("social", {"autopilot": {"enabled": True, "topics": topics}})
    store.POSTS.extend([
        {"id": "post-c1", "origin": "autopilot", "brief": "C topic", "variants": {}},
        {"id": "post-b1", "origin": "autopilot", "brief": "B topic", "variants": {}},
    ])

    async def perf(days=30):
        return orc.aggregate_topics([{"postId": "post-c1", "visits": 40, "signups": 3},
                                     {"postId": "post-b1", "visits": 90, "signups": 0}]), ""

    monkeypatch.setattr(orc, "topic_performance", perf)
    social_ops.AUTOPILOT_STATE["topicIndex"] = 2
    _set(autoApply=True)
    clean["value"] = 50  # on track: no cadence change, but topic order still improves
    run(orc.tick(at=MID_DEC))
    assert config_store.get("social").autopilot.topics == ["C topic", "B topic", "A topic"]
    assert social_ops.AUTOPILOT_STATE["topicIndex"] == 0


def test_operator_tasks_are_checklist_items(clean):
    _set(metric="paid_subscriptions", target=20)
    clean["value"] = 1
    run(orc.tick(at=MID_DEC))
    plan = orc.STATE["plans"][0]
    task = next(a for a in plan["actions"] if a["type"] == "operator_task")
    assert task["status"] == "todo"
    assert client.post(f"{API}/plans/{plan['id']}/actions/{task['id']}/apply").status_code == 409
    assert client.post(f"{API}/plans/{plan['id']}/actions/{task['id']}/dismiss").json()["status"] == "done"
    assert client.post(f"{API}/plans/{plan['id']}/actions/nope/apply").status_code == 404


# ── Schedule + month rollover ───────────────────────────────

def test_runs_once_a_day_after_run_hour(clean):
    _set(runHourUtc=13)
    early = MID_DEC.replace(hour=9)
    assert run(orc.tick(at=early))["action"] == "skipped"
    assert run(orc.tick(at=MID_DEC))["action"] == "planned"
    assert run(orc.tick(at=MID_DEC + dt.timedelta(hours=2)))["reason"] == "already planned today"
    assert run(orc.tick(force=True, at=MID_DEC + dt.timedelta(hours=2)))["action"] == "planned"


def test_month_rollover_files_history_and_repeats(clean):
    _set(month="2026-11", target=100)
    clean["value"] = 120
    run(orc.tick(at=dt.datetime(2026, 12, 1, 14, tzinfo=dt.timezone.utc)))
    assert orc.STATE["history"][0]["month"] == "2026-11"
    assert orc.STATE["history"][0]["status"] == "achieved"
    assert orc.STATE["goal"]["month"] == "2026-12"
    assert orc.STATE["goal"]["target"] == 100


def test_rollover_without_repeat_clears_goal(clean):
    _set(month="2026-11", repeat=False)
    clean["value"] = 20
    res = run(orc.tick(at=dt.datetime(2026, 12, 1, 14, tzinfo=dt.timezone.utc)))
    assert orc.STATE["history"][0]["status"] == "missed"
    assert orc.STATE["goal"] is None and res["reason"] == "no monthly goal set"


# ── Persistence ─────────────────────────────────────────────

def test_state_survives_restart(clean, monkeypatch, tmp_path):
    monkeypatch.setenv("ORCHESTRATOR_STATE_PATH", str(tmp_path / "orc.json"))
    _set()
    clean["value"] = 10
    run(orc.tick(at=MID_DEC))
    plan_id = orc.STATE["plans"][0]["id"]
    orc.reset_state()
    orc.restore()
    assert orc.STATE["goal"]["metric"] == "signups"
    assert orc.STATE["plans"][0]["id"] == plan_id


def test_run_endpoint_without_goal():
    assert client.post(f"{API}/run").json() == {"action": "skipped", "reason": "no monthly goal set"}


# ── Claude brief ────────────────────────────────────────────

class _FakeLLM:
    available = True

    def __init__(self, data=None, error=None):
        self.data, self.error, self.prompts = data, error, []

    def status(self):
        return {"mode": "live", "reason": None}

    async def generate(self, **kw):
        from app.agents.llm import AgentRuntimeError, LLMResult
        self.prompts.append(kw["prompt"])
        if self.error:
            raise AgentRuntimeError(self.error, 429)
        return LLMResult(text="", model="m", source="claude", data=self.data)


def test_claude_topic_ideas_always_need_a_human(clean, monkeypatch):
    fake = _FakeLLM({"summary": "Behind on signups; lean on proven topics.", "risks": ["Holiday slowdown"],
                     "topicIdeas": ["Winter site prep checklist", "How GCs chase late invoices"],
                     "operatorActions": ["Call the 3 qualified leads"]})
    monkeypatch.setattr(orc, "get_llm", lambda: fake)
    config_store.update("social", {"autopilot": {"enabled": True}})
    _set(autoApply=True)
    clean["value"] = 10
    run(orc.tick(at=MID_DEC))
    plan = orc.STATE["plans"][0]
    assert plan["source"] == "claude" and plan["brief"]["risks"] == ["Holiday slowdown"]
    assert '"target": 100' in fake.prompts[0]  # Claude sees the real numbers
    add = next(a for a in plan["actions"] if a["type"] == "add_topics")
    assert add["status"] == "proposed"                          # not auto-applied
    assert "Winter site prep checklist" not in config_store.get("social").autopilot.topics
    client.post(f"{API}/plans/{plan['id']}/actions/{add['id']}/apply")
    assert "Winter site prep checklist" in config_store.get("social").autopilot.topics
    assert any(a["type"] == "operator_task" and "qualified leads" in a["description"] for a in plan["actions"])


def test_claude_failure_falls_back_to_template(clean, monkeypatch):
    monkeypatch.setattr(orc, "get_llm", lambda: _FakeLLM(error="Anthropic rate limit hit"))
    _set()
    clean["value"] = 10
    run(orc.tick(at=MID_DEC))
    plan = orc.STATE["plans"][0]
    assert plan["source"] == "template" and "rate limit" in plan["llmError"]
    assert plan["brief"]["summary"].startswith("Pretzel.io signups: 10 of 100")
