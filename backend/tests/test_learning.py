"""Phase 4: learning from outcomes. Outcome collection, Thompson choices with guardrails, the orchestrator's use of them."""
import asyncio
import datetime as dt
import json
import random

import pytest
from fastapi.testclient import TestClient

from app.agents import learning, notify, orchestrator as orc, runtime, sales_ops, social_ops, store
from app.agents.config import store as config_store
from app.agents.llm import LLMResult
from app.main import app

client = TestClient(app)
assert client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"}).status_code == 200
BASE = "/api/admin/agents"
HOOKS = list(runtime.HOOKS)
NOW = store.now()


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
        data = self.datas.pop(0) if self.datas else {}
        return LLMResult(text="", model="m", source="claude", data=data)


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setenv("AGENT_LEARNING", "true")
    monkeypatch.setattr(learning, "SOCIAL_OBJECTIVE", "visits")  # most tests here exercise the visits path
    learning.reset()
    store.POSTS.clear()
    sales_ops.reset()
    store.LEADS.clear()
    notify.reset()
    orc.reset_state()
    for kind in ("social", "leadgen"):
        config_store.reset(kind)
    social_ops.AUTOPILOT_STATE.update({"topicIndex": 0, "topicPosts": {}, "hookIndex": 0})
    yield
    learning.reset()
    store.POSTS.clear()
    sales_ops.reset()
    store.LEADS.clear()
    orc.reset_state()
    for kind in ("social", "leadgen"):
        config_store.reset(kind)


def _post(hook=None, visits=None, *, days_ago=20, topic=None, x=None, status="published", links=True, final=True):
    published = NOW - dt.timedelta(days=days_ago)
    p = {"id": store.new_id("post"), "platforms": ["linkedin"], "variants": {"linkedin": "x"}, "status": status,
         "hook": hook, "createdAt": published.isoformat(), "publishedAt": published.isoformat() if status == "published" else None,
         "trackedLinks": ["https://projectpretzel.org/?utm_source=linkedin"] if links else []}
    if topic:
        p.update(origin="autopilot", brief=topic)
    if visits is not None:
        p["outcome"] = {"visits": visits, "signups": 0, "final": final}
    if x is not None:
        p.setdefault("outcome", {})["x"] = {"engagements": x, "final": True}
    store.POSTS.append(p)
    return p


def _seed_hooks(rates, per_arm=12, seed=1):
    rng = random.Random(seed)
    for hook, rate in rates.items():
        for _ in range(per_arm):
            _post(hook, sum(rng.random() < rate / 10 for _ in range(10)))  # ~rate visits per post


# ── Choosing ────────────────────────────────────────────────

def test_thompson_favours_what_works_but_keeps_exploring():
    _seed_hooks({h: (6.0 if h == "mistake" else 1.0) for h in HOOKS})
    rng = random.Random(7)
    picks = [learning.choose("social_hook", HOOKS, lambda: "unused", rng=rng) for _ in range(400)]
    share = picks.count("mistake") / len(picks)
    assert share > 0.75
    assert all(picks.count(h) >= 3 for h in HOOKS)  # the exploration floor keeps every option alive
    rep = next(e for e in learning.report()["experiments"] if e["name"] == "social_hook")
    assert rep["status"] == "winner" and rep["leader"] == "mistake"


def test_new_options_get_their_warm_up_tries_first():
    rng = random.Random(3)
    for _ in range(len(HOOKS) * learning.WARMUP):
        hook = learning.choose("social_hook", HOOKS, lambda: "unused", rng=rng)
        _post(hook, status="draft")  # a try with no result yet
    counts = [sum(1 for p in store.POSTS if p["hook"] == h) for h in HOOKS]
    assert counts == [learning.WARMUP] * len(HOOKS)
    assert all(d["mode"] == "warmup" for d in learning.STATE["decisions"])


def test_off_paused_and_pinned(monkeypatch):
    _seed_hooks({h: 1.0 for h in HOOKS})
    monkeypatch.setenv("AGENT_LEARNING", "false")
    assert learning.choose("social_hook", HOOKS, lambda: "rotation") == "rotation"
    monkeypatch.setenv("AGENT_LEARNING", "true")
    learning.update("social_hook", paused=True)
    assert learning.choose("social_hook", HOOKS, lambda: "rotation") == "rotation"
    learning.update("social_hook", paused=False, pinned="question")
    assert {learning.choose("social_hook", HOOKS, lambda: "rotation") for _ in range(20)} == {"question"}


def test_a_suspended_option_is_never_chosen():
    _seed_hooks({h: (9.0 if h == "opinion" else 1.0) for h in HOOKS})
    learning.settings("social_hook")["suspended"]["opinion"] = {"reason": "test"}
    rng = random.Random(1)
    assert "opinion" not in {learning.choose("social_hook", HOOKS, lambda: "x", rng=rng) for _ in range(200)}


def test_the_report_is_stable_for_the_same_data():
    _seed_hooks({h: 2.0 for h in HOOKS})
    a = learning.report()["experiments"][0]["arms"]
    b = learning.report()["experiments"][0]["arms"]
    assert a == b


# ── What counts as a result ─────────────────────────────────

def test_what_counts_toward_visits():
    _post("mistake", 5)
    _post("mistake", 9, final=False)          # not final yet: pending
    _post("mistake", 0, links=False)          # no link, week over: a real 0 (dropping it would flatter link-less hooks)
    _post("mistake", None, links=False, days_ago=2)   # no link, still in its week: pending
    _post("mistake", 7, status="failed")      # never went out: a try (warm-up moves on), never a result
    stats = learning.observations("social_hook", HOOKS)["mistake"]
    assert (stats["n"], stats["total"], stats["pending"], stats["tries"]) == (2, 5.0, 2, 5)


def test_a_late_first_x_reading_is_shown_but_not_learned_from():
    p = _post("question", None, x=40, links=False)
    p["externalIds"] = {"twitter": "111"}
    learning.update("social_hook", objective="engagement")
    assert learning.observations("social_hook", HOOKS)["question"]["n"] == 1
    p["outcome"]["x"]["late"] = True          # first read on day 20: a lifetime total
    assert learning.observations("social_hook", HOOKS)["question"]["n"] == 0


def test_posts_are_scored_on_x_engagement_by_default(monkeypatch):
    monkeypatch.setattr(learning, "SOCIAL_OBJECTIVE", "engagement")
    learning.reset()
    on_x = _post("question", None, x=9, links=False)
    on_x["externalIds"] = {"twitter": "111"}
    _post("question", 30)                                 # LinkedIn only, week over: can't have X engagement
    waiting = _post("question", None, days_ago=2)         # still in its week
    waiting["externalIds"] = {"twitter": "222"}
    s = learning.observations("social_hook", HOOKS)["question"]
    assert (s["n"], s["total"], s["pending"], s["tries"]) == (1, 9.0, 1, 3)
    rep = {e["name"]: e for e in learning.report()["experiments"]}
    assert rep["social_hook"]["objective"] == rep["social_topic"]["objective"] == "engagement"
    assert rep["email_angle"]["objective"] == "positive_reply"


def test_engagement_objective_learns_from_x():
    _post("question", None, x=12)
    learning.update("social_hook", objective="engagement")
    p = store.POSTS[-1]
    p["externalIds"] = {"twitter": "111"}
    assert learning.observations("social_hook", HOOKS)["question"]["total"] == 12.0
    with pytest.raises(ValueError):
        learning.update("social_hook", objective="followers")


def _first_email(angle, *, days_ago=20, reply=None, stage="contacted", unsubscribed=False, reply_after=1):
    sent = NOW - dt.timedelta(days=days_ago)
    lead = {"id": store.new_id("lead"), "email": f"{random.random()}@ruiz.example", "stage": stage,
            "lastReplyClass": reply, "unsubscribed": unsubscribed,
            "outreachAngle": angle, "outreachAngleAt": sent.isoformat(),
            "firstEmail": {"angle": angle, "sentAt": sent.isoformat(), "messageId": "om-x"}}
    if reply or stage != "contacted":
        lead["repliedAt"] = (sent + dt.timedelta(days=reply_after)).isoformat()
    store.LEADS[lead["id"]] = lead
    return lead


def test_email_results_wait_out_their_window_and_ignore_bounces():
    _first_email("problem", reply="positive")
    _first_email("problem")                                   # silence after the window: a result
    _first_email("problem", reply="positive", days_ago=3)     # an early yes waits too (no bias toward recent sends)
    _first_email("problem", reply="bounce")                   # says nothing about the opening
    _first_email("problem", reply="opt_out")
    _first_email("problem", stage="meeting_scheduled")
    _first_email("problem", reply="positive", days_ago=40, reply_after=30)   # a yes a month later: not this opening's
    s = learning.observations("email_angle", list(learning.ANGLES))["problem"]
    assert (s["n"], s["total"], s["harms"], s["pending"]) == (5, 2.0, 1, 1)
    assert s["tries"] == 7


def test_an_opening_that_drives_opt_outs_is_suspended_and_alerted():
    for _ in range(40):
        _first_email("question")
        _first_email("problem")
        _first_email("outcome")
    q = [l for l in store.LEADS.values() if l["firstEmail"]["angle"] == "question"]
    for lead in q[:8]:
        lead["lastReplyClass"] = "opt_out"
    p = [l for l in store.LEADS.values() if l["firstEmail"]["angle"] == "problem"]
    p[0]["lastReplyClass"] = "opt_out"
    assert run(learning.check_harm()) == ["question"]
    assert "question" in learning.settings("email_angle")["suspended"]
    assert any(a["key"] == "learning-harm-question" for a in notify.STATE["recent"])
    assert run(learning.check_harm()) == []  # already suspended: no repeat
    r = client.put(f"{BASE}/learning/email_angle", json={"reinstate": "question"})
    assert r.status_code == 200 and "question" not in learning.settings("email_angle")["suspended"]


def test_the_last_live_opening_is_never_suspended():
    learning.settings("email_angle")["suspended"].update({"problem": {}, "outcome": {}})
    for _ in range(40):
        _first_email("question", reply="opt_out")
    for _ in range(40):
        _first_email("problem")
    assert run(learning.check_harm()) == []


# ── Collecting outcomes ─────────────────────────────────────

def _hour(t):
    """An hour bucket as the query returns it: naive UTC."""
    return t.astimezone(dt.timezone.utc).replace(minute=0, second=0, microsecond=0, tzinfo=None)


def test_visits_are_counted_inside_the_window_only(monkeypatch):
    p = _post("mistake", days_ago=10)
    p.pop("outcome", None)
    start = (NOW - dt.timedelta(days=10)).replace(minute=52, second=0, microsecond=0)
    p["publishedAt"] = start.isoformat()
    h = dt.timedelta(hours=1)

    async def rows(since):
        return [{"postId": p["id"], "hour": _hour(start - h), "visits": 40, "signups": 0},     # before it went up
                {"postId": p["id"], "hour": _hour(start), "visits": 7, "signups": 0},          # its first minutes
                {"postId": p["id"], "hour": _hour(start + h), "visits": 3, "signups": 1},
                {"postId": p["id"], "hour": _hour(start + dt.timedelta(days=7) - h), "visits": 2, "signups": 0},
                {"postId": p["id"], "hour": _hour(start + dt.timedelta(days=7, hours=1)), "visits": 50, "signups": 5}], ""

    monkeypatch.setattr(learning, "fetch_post_visits", rows)
    res = run(learning.refresh_post_outcomes())
    assert res["visitsUpdated"] == 1
    assert p["outcome"]["visits"] == 12 and p["outcome"]["signups"] == 1 and p["outcome"]["final"] is True


def test_a_zero_is_final_only_if_tracking_still_worked_after_the_week(monkeypatch):
    early = _post("mistake", days_ago=30)
    early.pop("outcome", None)
    quiet = _post("question", days_ago=10)
    quiet.pop("outcome", None)
    rows = [{"postId": early["id"], "hour": _hour(NOW - dt.timedelta(days=29)), "visits": 6, "signups": 0}]

    async def feed(since):
        return list(rows), ""

    monkeypatch.setattr(learning, "fetch_post_visits", feed)
    run(learning.refresh_post_outcomes())
    assert early["outcome"]["final"] is True
    # Tracking worked a month ago, then nothing: the site may have stopped recording UTM data.
    assert quiet["outcome"]["final"] is False and quiet["outcome"]["visits"] == 0 and quiet["outcome"]["waiting"]
    rows.append({"postId": "some-other-post", "hour": _hour(NOW - dt.timedelta(hours=5)), "visits": 1, "signups": 0})
    run(learning.refresh_post_outcomes())
    assert quiet["outcome"]["final"] is True and "waiting" not in quiet["outcome"]


def test_a_broken_feed_never_writes_zeros(monkeypatch):
    p = _post("mistake", days_ago=10)
    p.pop("outcome", None)

    async def none(since):
        return [], ""

    async def gap(at, signups):
        return "the site doesn't record UTM data"

    monkeypatch.setattr(learning, "fetch_post_visits", none)
    monkeypatch.setattr(orc, "_social_tracking_gap", gap)
    res = run(learning.refresh_post_outcomes())
    assert "outcome" not in p and res["errors"] and learning.STATE["trackingGap"]

    async def down(since):
        return None, "analytics unavailable (OperationalError)"

    monkeypatch.setattr(learning, "fetch_post_visits", down)
    run(learning.refresh_post_outcomes())
    assert "outcome" not in p


def test_x_engagement_is_read_for_direct_and_postiz_posts(monkeypatch):
    direct = _post("question", days_ago=8, links=False)
    direct["externalIds"] = {"twitter": "111"}
    via_postiz = _post("question", days_ago=2, links=False)
    via_postiz.update(externalIds={"twitter": "cl9postiz"}, releaseUrls={"twitter": "https://x.com/pretzel/status/222"})
    gone = _post("question", days_ago=8, links=False)
    gone["externalIds"] = {"twitter": "333"}
    seen = []

    async def metrics(ids):
        seen.extend(ids)
        return {"111": {"like_count": 4, "reply_count": 1, "retweet_count": 2, "quote_count": 0, "impression_count": 900},
                "222": {"like_count": 1}}, ""

    monkeypatch.setattr(learning, "fetch_x_metrics", metrics)
    run(learning.refresh_post_outcomes())
    assert sorted(seen) == ["111", "222", "333"]
    assert direct["outcome"]["x"]["engagements"] == 7 and direct["outcome"]["x"]["final"] is True
    assert via_postiz["outcome"]["x"]["final"] is False   # still inside its window
    assert "outcome" not in gone or "x" not in gone["outcome"]   # unknown, not zero


# ── The agents use it ───────────────────────────────────────

POST = {"variants": {"linkedin": "Keep one record per job."}, "hashtags": []}


def test_autopilot_takes_topic_and_hook_from_the_learner(monkeypatch):
    config_store.update("social", {"autopilot": {"enabled": True, "topics": ["Change orders", "Getting paid"]}})
    learning.update("social_topic", pinned="Getting paid")
    learning.update("social_hook", pinned="how-to")
    monkeypatch.setattr(runtime, "get_llm", lambda: FakeLLM(POST))
    res = run(social_ops.autopilot_tick(force=True))
    post = social_ops.get_post(res["postId"])
    assert post["brief"] == "Getting paid" and post["hook"] == "how-to"
    assert [d["mode"] for d in learning.STATE["decisions"][:2]] == ["pinned", "pinned"]


def test_a_template_post_is_not_credited_to_a_hook(monkeypatch):
    class NoLLM(FakeLLM):
        available = False

    monkeypatch.setattr(runtime, "get_llm", lambda: NoLLM())
    post = run(runtime.generate_post("Change orders", ["linkedin"], "text", None, hook="question"))
    assert post["hook"] is None


def test_first_email_gets_an_opening_and_a_redraft_keeps_it(monkeypatch):
    config_store.update("leadgen", {"enabled": True, "outreach": {"enabled": True}})
    lead = {"id": "lead-1", "email": "dana@ruiz.example", "name": "Dana Ruiz", "company": "Ruiz", "stage": "qualified",
            "score": 90}
    store.LEADS["lead-1"] = lead
    learning.update("email_angle", pinned="outcome")
    fake = FakeLLM({"subject": "s", "body": "Hi Dana " + "word " * 60}, {"subject": "s", "body": "Hi Dana " + "x " * 60})
    monkeypatch.setattr(sales_ops, "get_llm", lambda: fake)
    msg = run(sales_ops.draft_email(lead))
    assert msg["angle"] == "outcome" and lead["outreachAngle"] == "outcome"
    assert "Opening approach: Lead with the result they want" in fake.calls[0]["prompt"]
    learning.update("email_angle", pinned="question")   # a redraft is the same decision
    again = run(sales_ops.draft_email(lead))
    assert again["angle"] == "outcome"
    assert sum(1 for d in learning.STATE["decisions"] if d["experiment"] == "email_angle") == 1
    assert lead["outreachAngleAt"]
    # Sent: the result is read from the lead, so trimming the message log loses nothing.
    sales_ops._record_sent(again, {"id": "g1", "threadId": "t1"}, sales_ops.cfg())
    assert lead["firstEmail"]["angle"] == "outcome" and lead["firstEmail"]["messageId"] == again["id"]
    sales_ops.MESSAGES.clear()
    assert learning.observations("email_angle", list(learning.ANGLES))["outcome"]["pending"] == 1


def test_an_opening_is_chosen_only_when_claude_writes_and_never_a_suspended_one(monkeypatch):
    config_store.update("leadgen", {"enabled": True, "outreach": {"enabled": True}})
    lead = {"id": "lead-2", "email": "sam@ruiz.example", "name": "Sam", "company": "Ruiz", "stage": "qualified"}
    store.LEADS["lead-2"] = lead

    class NoLLM(FakeLLM):
        available = False

    monkeypatch.setattr(sales_ops, "get_llm", lambda: NoLLM())
    msg = run(sales_ops.draft_email(lead))
    assert msg["angle"] is None and "outreachAngle" not in lead and not learning.STATE["decisions"]
    # A lead whose opening was suspended before its first email went out gets a new one.
    lead["outreachAngle"] = "question"
    learning.settings("email_angle")["suspended"]["question"] = {"reason": "opt-outs"}
    assert sales_ops._first_email_angle(lead) in ("problem", "outcome")


def test_rotation_spreads_leads_stably_when_learning_is_paused():
    learning.update("email_angle", paused=True)
    picks = {}
    for i in range(30):
        lead = {"id": f"lead-{i}"}
        picks[i] = sales_ops._first_email_angle(lead)
        lead.pop("outreachAngle")
        assert sales_ops._first_email_angle(lead) == picks[i]   # same lead, same opening
    assert set(picks.values()) == set(learning.ANGLES)          # not one constant opening


# ── The orchestrator ────────────────────────────────────────

MID_DEC = dt.datetime(2026, 12, 16, 15, 0, tzinfo=dt.timezone.utc)


@pytest.fixture
def goal(monkeypatch):
    async def fake(start, end):
        return 10.0, ""

    for key in orc.COLLECTORS:
        monkeypatch.setitem(orc.COLLECTORS, key, fake)

    async def no_topics(days=30):
        return [], ""

    monkeypatch.setattr(orc, "topic_performance", no_topics)

    async def no_rows(since):
        return [], ""

    monkeypatch.setattr(learning, "fetch_post_visits", no_rows)
    run(orc.set_goal(orc.GoalIn(metric="social_visits", target=100, month="2026-12")))


def test_daily_brief_sees_what_works_and_the_tick_refreshes_outcomes(goal, monkeypatch):
    _seed_hooks({h: (6.0 if h == "mistake" else 1.0) for h in HOOKS})
    fake = FakeLLM({"summary": "s", "risks": [], "topicIdeas": [], "operatorActions": []})
    monkeypatch.setattr(orc, "get_llm", lambda: fake)
    run(orc.tick(force=True, at=MID_DEC))
    sent = json.loads(fake.calls[0]["prompt"])
    hooks = next(e for e in sent["whatWorks"] if e["experiment"] == "Post opening style")
    assert hooks["leader"] == "mistake" and hooks["status"] == "winner"
    assert learning.STATE["lastRefreshAt"] == MID_DEC.isoformat()


def test_learning_replaces_topic_reordering_and_flags_a_trailing_topic(goal):
    topics = ["Change orders", "Getting paid", "Daily logs"]
    config_store.update("social", {"enabled": True, "autopilot": {"enabled": True, "topics": topics}})
    for t, visits in zip(topics, (8, 6, 0)):  # a clear leader, a close second, a clear loser
        for _ in range(12):
            _post(None, visits, topic=t)
    pace = orc.compute_pace(orc.STATE["goal"], 10, at=MID_DEC)
    actions = orc.plan_actions(orc.STATE["goal"], pace, [{"topic": "Daily logs", "visits": 9, "signups": 1}], MID_DEC)
    assert not any(a["type"] == "reorder_topics" for a in actions)
    trailing = [a["description"] for a in actions if "trails" in a["description"]]
    assert len(trailing) == 1 and "Daily logs" in trailing[0]   # behind isn't the same as beaten


def test_suggests_switching_objective_when_posts_carry_no_links(goal):
    for h in HOOKS:
        for _ in range(2):
            _post(h, None, links=False, topic="Change orders")
    _post("question", None, x=4, links=False, topic="Change orders")
    pace = orc.compute_pace(orc.STATE["goal"], 10, at=MID_DEC)
    actions = orc.plan_actions(orc.STATE["goal"], pace, None, MID_DEC)
    assert any("switch this experiment's objective to X engagement" in a["description"] for a in actions)


def test_a_tracking_gap_is_raised_only_while_something_learns_from_visits(goal):
    learning.STATE["trackingGap"] = "the site doesn't record UTM data"
    pace = orc.compute_pace(orc.STATE["goal"], 10, at=MID_DEC)
    gap = lambda: [a for a in orc.plan_actions(orc.STATE["goal"], pace, None, MID_DEC) if "can't see visits" in a["description"]]
    assert gap()
    learning.update("social_hook", objective="engagement")
    learning.update("social_topic", objective="engagement")
    assert not gap()


def test_a_learning_failure_never_blocks_the_plan(goal, monkeypatch):
    def boom(at):
        raise RuntimeError("bad data")

    monkeypatch.setattr(learning, "report", boom)
    pace = orc.compute_pace(orc.STATE["goal"], 10, at=MID_DEC)
    assert isinstance(orc.plan_actions(orc.STATE["goal"], pace, None, MID_DEC), list)


def test_outcomes_and_the_guardrail_run_daily_without_a_goal(monkeypatch):
    calls = []

    async def fake_refresh(at=None):
        calls.append(at)
        learning.STATE["lastRefreshAt"] = at.isoformat()
        return {}

    monkeypatch.setattr(learning, "refresh", fake_refresh)
    early = dt.datetime(2026, 12, 16, 1, 0, tzinfo=dt.timezone.utc)
    assert run(orc.tick(at=early))["reason"] == "no monthly goal set"
    run(orc.tick(at=early + dt.timedelta(hours=3)))
    run(orc.tick(at=early + dt.timedelta(days=1)))
    assert calls == [early, early + dt.timedelta(days=1)]   # once a day, goal or not


def test_applied_actions_are_followed_up_a_week_later(goal, monkeypatch):
    config_store.update("social", {"autopilot": {"enabled": True, "postsPerWeek": 5}})
    action = orc._action("set_cadence", "Raise cadence", {"autopilot.postsPerWeek": {"from": 5, "to": 8}})
    orc.STATE["plans"].insert(0, {"id": "plan-1", "createdAt": NOW.isoformat(), "actions": [action],
                                  "pace": {"status": "behind"}, "brief": {"summary": ""}})
    orc.apply_action(action, by="Operator")
    assert action["followUp"]["metric"] == "social_visits"
    assert run(orc.follow_up_actions(NOW)) == []          # not due yet
    applied = orc._parse_ts(action["appliedAt"])

    async def visits(start, end):
        return (12.0 if end <= applied else 18.0), ""

    monkeypatch.setitem(orc.COLLECTORS, "social_visits", visits)
    done = run(orc.follow_up_actions(NOW + dt.timedelta(days=8)))
    assert done and action["followUp"]["before"] == 12.0 and action["followUp"]["after"] == 18.0
    assert action["followUp"]["change"] == 0.5 and "not proof" in action["followUp"]["note"]
    assert orc.recent_follow_ups()[0]["weekAfter"] == 18.0


# ── API and persistence ─────────────────────────────────────

def test_learning_routes():
    body = client.get(f"{BASE}/learning").json()
    assert {e["name"] for e in body["experiments"]} == {"social_hook", "social_topic", "email_angle"}
    assert client.put(f"{BASE}/learning/social_hook", json={"pinned": "mistake"}).json()["experiments"][0]["pinned"] == "mistake"
    assert client.put(f"{BASE}/learning/social_hook", json={"pinned": None}).json()["experiments"][0]["pinned"] is None
    assert client.put(f"{BASE}/learning/social_hook", json={"pinned": "nonsense"}).status_code == 422
    assert client.put(f"{BASE}/learning/email_angle", json={"objective": "visits"}).status_code == 422
    assert client.put(f"{BASE}/learning/nope", json={"paused": True}).status_code == 404
    learning.settings("email_angle")["suspended"]["question"] = {"reason": "opt-outs"}
    assert client.put(f"{BASE}/learning/email_angle", json={"pinned": "question"}).status_code == 422


def test_a_suspension_beats_a_pin_and_the_rotation():
    learning.update("email_angle", pinned="question")
    learning.settings("email_angle")["suspended"]["question"] = {"reason": "opt-outs"}
    angles = list(learning.ANGLES)
    assert {learning.choose("email_angle", angles, lambda: "x", rng=random.Random(i)) for i in range(30)} <= {"problem", "outcome"}
    learning.update("email_angle", paused=True)
    assert learning.choose("email_angle", angles, lambda: "question") == "outcome"   # rotation skips ahead


def test_the_guardrail_removes_a_pin_on_the_opening_it_suspends():
    for _ in range(40):
        _first_email("question")
        _first_email("problem")
    for lead in [l for l in store.LEADS.values() if l["firstEmail"]["angle"] == "question"][:8]:
        lead["lastReplyClass"] = "opt_out"
    learning.update("email_angle", pinned="question")
    assert run(learning.check_harm()) == ["question"]
    assert learning.settings("email_angle")["pinned"] is None


def test_a_pin_on_a_topic_that_no_longer_exists_lets_the_learner_choose():
    config_store.update("social", {"autopilot": {"topics": ["Change orders", "Getting paid"]}})
    learning.update("social_topic", pinned="Getting paid")
    config_store.update("social", {"autopilot": {"topics": ["Change orders", "Daily logs"]}})
    rep = next(e for e in learning.report()["experiments"] if e["name"] == "social_topic")
    assert rep["status"] != "pinned" and rep["pinned"] is None
    pick = learning.choose("social_topic", ["Change orders", "Daily logs"], lambda: "x", rng=random.Random(1))
    assert pick in ("Change orders", "Daily logs") and learning.STATE["decisions"][0]["mode"] != "pinned"


def test_settings_survive_a_restart(monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNING_STATE_PATH", str(tmp_path / "learning.json"))
    learning.update("social_hook", objective="engagement", pinned="opinion")
    learning.settings("email_angle")["suspended"]["question"] = {"reason": "opt-outs"}
    learning.persist()
    learning.reset()
    assert learning.restore()
    assert learning.settings("social_hook")["objective"] == "engagement"
    assert learning.settings("social_hook")["pinned"] == "opinion"
    assert "question" in learning.settings("email_angle")["suspended"]


def test_a_damaged_state_file_is_cleaned_on_restore(monkeypatch, tmp_path):
    path = tmp_path / "learning.json"
    monkeypatch.setenv("LEARNING_STATE_PATH", str(path))
    path.write_text(json.dumps({"version": 1, "experiments": {
        "email_angle": {"paused": "yes", "pinned": ["question"], "suspended": ["question"], "objective": "visits"}}}))
    learning.reset()
    learning.restore()
    s = learning.settings("email_angle")
    assert s["paused"] is True and s["pinned"] is None and s["suspended"] == {} and s["objective"] == "positive_reply"
    assert learning.choose("email_angle", list(learning.ANGLES), lambda: "problem") == "problem"
