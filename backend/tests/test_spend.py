"""The monthly AI budget and the run log."""
import asyncio
import datetime as dt
import json
from types import SimpleNamespace as NS

import httpx
import pytest

from app.agents import autonomy, notify, spend
from app.agents.llm import AgentLLM, AgentRuntimeError


@pytest.fixture(autouse=True)
def ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("SPEND_STATE_PATH", str(tmp_path / "spend.json"))
    monkeypatch.setenv("AGENT_RUNS_PATH", str(tmp_path / "runs.jsonl"))
    monkeypatch.setenv("AGENT_DAILY_BUDGET_USD", "off")  # tests that need the daily cap set it
    spend.reset()
    yield tmp_path
    spend.reset()


def runs(tmp_path):
    return [json.loads(x) for x in (tmp_path / "runs.jsonl").read_text().splitlines()]


def usage(i=1000, o=500, **extra):
    return NS(input_tokens=i, output_tokens=o, cache_read_input_tokens=0, cache_creation_input_tokens=0, **extra)


def llm_with(create):
    llm = AgentLLM()
    llm._client = NS(beta=NS(messages=NS(create=create)))
    return llm


def reply(text="ok", stop="end_turn", u=None):
    async def create(**kw):
        return NS(stop_reason=stop, content=[NS(type="text", text=text)], model=kw["model"], usage=u or usage())
    return create


def call(llm, **kw):
    kw.setdefault("purpose", "social.post")
    return asyncio.run(llm.generate(system="s", prompt="p", model="claude-opus-5-5", max_tokens=1000, **kw))


def test_a_call_is_priced_logged_and_totalled(ledger):
    result = call(llm_with(reply()))
    cost = (1000 * 4 + 500 * 20) / 1_000_000
    assert spend.spent_today() == pytest.approx(cost)
    line = runs(ledger)[0]
    assert (line["runId"], line["purpose"], line["status"]) == (result.run_id, "social.post", "ok")
    assert line["costUsd"] == pytest.approx(cost) and line["output_tokens"] == 500
    assert spend.report()["days"][0]["byPurpose"]["social.post"]["calls"] == 1


def test_totals_survive_a_restart():
    call(llm_with(reply()))
    spent = spend.spent_today()
    spend.reset()
    assert spend.spent_today() == pytest.approx(spent) and spent > 0


def test_over_the_cap_nothing_is_sent_to_claude(monkeypatch, ledger):
    monkeypatch.setenv("AGENT_MONTHLY_BUDGET_USD", "0")

    async def create(**kw):
        raise AssertionError("must not be called")

    with pytest.raises(AgentRuntimeError) as err:
        call(llm_with(create), essential=True)
    assert err.value.status_code == 429
    assert runs(ledger)[0]["status"] == "blocked" and spend.report()["blockedToday"] == 1


def test_soft_limit_keeps_the_rest_for_essential_work(monkeypatch):
    monkeypatch.setenv("AGENT_MONTHLY_BUDGET_USD", "1")
    spend.settle(spend.reserve("x", 0.0, True), "x", "claude-opus-5-5", "ok", cost=0.85)
    with pytest.raises(AgentRuntimeError):
        call(llm_with(reply()))
    call(llm_with(reply()), essential=True, purpose="support.reply")
    assert spend.report()["state"] == "essential_only"
    assert any(c["key"].startswith("budget:") for c in notify.conditions())


def test_the_cap_covers_the_calendar_month_not_the_day(monkeypatch):
    at = dt.datetime(2027, 1, 5, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(spend, "_now", lambda: at)
    spend.settle(spend.reserve("x", 0.0, True), "x", "claude-opus-5-5", "ok", cost=29.99)
    at = dt.datetime(2027, 1, 31, 23, 0, tzinfo=dt.timezone.utc)
    assert spend.spent_today() == 0 and spend.reserve("x", 0.05, True) is None
    assert spend.report()["state"] == "essential_only"
    at = dt.datetime(2027, 2, 1, tzinfo=dt.timezone.utc)
    assert spend.spent_this_month() == 0 and spend.reserve("x", 0.05, True)


def test_a_call_must_fit_under_the_daily_cap_too(monkeypatch, ledger):
    monkeypatch.delenv("AGENT_DAILY_BUDGET_USD")
    at = dt.datetime(2027, 1, 5, tzinfo=dt.timezone.utc)
    monkeypatch.setattr(spend, "_now", lambda: at)
    assert spend.daily_budget() == 1.0
    spend.settle(spend.reserve("x", 0.0, True), "x", "claude-opus-5-5", "ok", cost=0.79)
    assert spend.reserve("social.post", 0.05, False) is None
    assert runs(ledger)[-1]["limit"] == "day"
    run_id = spend.reserve("support.reply", 0.05, True)
    spend.settle(run_id, "support.reply", "claude-opus-5-5", "ok", cost=0.05)
    report = spend.report()
    assert (report["dayState"], report["monthState"], report["state"]) == ("essential_only", "ok", "essential_only")
    assert any(c["title"].endswith("today's AI budget") for c in notify.conditions())
    at = dt.datetime(2027, 1, 6, tzinfo=dt.timezone.utc)
    assert spend.reserve("social.post", 0.05, False)


def test_calls_in_flight_count_against_the_cap(monkeypatch):
    monkeypatch.setenv("AGENT_MONTHLY_BUDGET_USD", "1")
    assert spend.reserve("a", 0.6, True)
    assert spend.reserve("b", 0.6, True) is None


def test_budget_setting(monkeypatch):
    assert spend.budget() == 30.0
    for raw, want in (("off", None), ("2.5", 2.5), ("-1", 0.0), ("lots", 30.0), ("nan", 30.0)):
        monkeypatch.setenv("AGENT_MONTHLY_BUDGET_USD", raw)
        assert spend.budget() == want


@pytest.mark.parametrize("kw,status", [({"stop": "refusal"}, "refusal"), ({"text": "nope"}, "invalid_json")])
def test_a_bad_answer_is_still_paid_for(kw, status, ledger):
    with pytest.raises(AgentRuntimeError):
        call(llm_with(reply(**kw)), json_schema={"type": "object"})
    assert runs(ledger)[0]["status"] == status and spend.spent_today() > 0


def test_an_api_error_costs_nothing_but_a_lost_connection_might(ledger):
    import anthropic

    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")

    async def rejected(**kw):
        raise anthropic.RateLimitError("slow down", response=httpx.Response(429, request=request), body=None)

    async def dropped(**kw):
        raise anthropic.APIConnectionError(request=request)

    with pytest.raises(AgentRuntimeError):
        call(llm_with(rejected))
    assert spend.spent_today() == 0
    with pytest.raises(AgentRuntimeError):
        call(llm_with(dropped))
    assert spend.spent_today() > 0 and runs(ledger)[-1]["status"] == "unknown"
    assert not spend._reserved


def test_every_fallback_attempt_is_billed():
    attempts = [NS(model="claude-opus-5-5", **vars(usage())), NS(model="claude-sonnet-5-5", **vars(usage()))]
    u = usage(iterations=attempts)
    assert spend.cost_of(u, "claude-sonnet-5-5") == pytest.approx(0.014 + 0.007)


def test_long_haiku_prompts_cost_five_times_more():
    assert spend.price("claude-haiku-5-5", input_tokens=200_000) == pytest.approx(0.1)
    assert spend.price("claude-haiku-5-5", input_tokens=50_000) == pytest.approx(0.005)


def test_a_decision_is_logged_against_its_run(ledger):
    item = {"id": "post-1", "runId": "run-abc"}
    autonomy.record(item, "hello", "hello there", outcome="approved", by="Chris")
    line = runs(ledger)[0]
    assert (line["kind"], line["runId"], line["outcome"]) == ("decision", "run-abc", "approved_edited")


def test_spend_endpoint_needs_a_login():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    assert client.get("/api/admin/agents/spend").status_code == 401
    assert client.post("/api/auth/login", json={"email": "admin@example.com", "password": "correct horse"}).status_code == 200
    body = client.get("/api/admin/agents/spend").json()
    assert body["budgetUsd"] == 30.0 and body["state"] == "ok"
