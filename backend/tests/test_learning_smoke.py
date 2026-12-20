"""The staging smoke test for learning (scripts/learning_smoke.py), run here against fakes so it can't rot.

The real thing needs a database and X; it was run by hand against Postgres 16 (see the PR)."""
import asyncio
import datetime as dt
import os

import pytest

from app.agents import learning, orchestrator as orc, sales_ops, store
from app.agents.social_ops import tag_links
from scripts import learning_smoke as smoke

NOW = store.now()


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    monkeypatch.setenv("AGENT_LEARNING", "true")
    monkeypatch.setenv("DATABASE_URL", "postgresql://smoke@localhost/smoke")
    learning.reset()
    store.POSTS.clear()
    sales_ops.reset()
    store.LEADS.clear()
    yield
    learning.reset()
    store.POSTS.clear()
    sales_ops.reset()
    store.LEADS.clear()


def _post(pid, days_ago, link_for=None):
    pub = NOW - dt.timedelta(days=days_ago)
    text = tag_links("See https://projectpretzel.org/pricing", platform="linkedin", post_id=link_for or pid,
                     campaign="always-on", domains=["projectpretzel.org"])
    store.POSTS.append({"id": pid, "status": "published", "origin": "autopilot", "hook": "question",
                        "publishedAt": pub.isoformat(), "createdAt": pub.isoformat(), "variants": {"linkedin": text},
                        "trackedLinks": [text.split()[-1]]})
    return pub


def _load(*posts):
    def load():
        for p in posts:
            _post(*p)
        return len(store.POSTS), 0
    return load


def _query(columns=None, fail=False):
    columns = columns or {"metadata": "jsonb", "created_at": "timestamp with time zone", "session_id": "character varying",
                          "event_name": "character varying"}

    async def query(sql, params):
        if fail:
            raise OSError("connection refused")
        if "information_schema" in sql:
            return list(columns.items())
        if "DISTINCT metadata" in sql:
            return [("post-1",)]
        if "COUNT(*) AS total" in sql:
            return [(40, 30, 12, 12, NOW)]
        return [(1,)]
    return query


@pytest.fixture
def feeds(monkeypatch):
    async def visits(since):
        start = learning._as_utc(NOW - dt.timedelta(days=10))
        return [{"postId": "post-1", "hour": (start + dt.timedelta(hours=2)).replace(tzinfo=None, minute=0, second=0,
                                                                                    microsecond=0),
                 "visits": 4, "signups": 1},
                {"postId": "post-1", "hour": (NOW - dt.timedelta(hours=3)).replace(tzinfo=None, minute=0, second=0,
                                                                                    microsecond=0),
                 "visits": 1, "signups": 0}], ""

    async def no_gap(at, signups):
        return None

    monkeypatch.setattr(learning, "fetch_post_visits", visits)
    monkeypatch.setattr(orc, "_social_tracking_gap", no_gap)


def _status(rep, name):
    return next(c["status"] for c in rep.checks if c["check"] == name)


def test_a_healthy_deployment_passes_and_nothing_is_written(feeds, monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNING_STATE_PATH", str(tmp_path / "learning.json"))
    rep = asyncio.run(smoke.run(use_x=False, query=_query(), load=_load(("post-1", 10))))
    assert not rep.failed
    for name in ("links: UTM format", "db: schema", "db: UTM coverage", "query: visits", "tracking gap",
                 "dry run: collect outcomes", "read-only"):
        assert _status(rep, name) == "PASS", name
    dry = next(c for c in rep.checks if c["check"] == "dry run: collect outcomes")
    assert dry["data"]["changes"][0] == {"post": "post-1", "visits": 4, "final": True, "waiting": False,
                                         "x": None, "xLate": None}
    assert "outcome" not in store.POSTS[0]            # the dry run worked on a copy
    assert not (tmp_path / "learning.json").exists()


def test_writes_are_blocked_and_reported(feeds, monkeypatch, tmp_path):
    monkeypatch.setenv("LEARNING_STATE_PATH", str(tmp_path / "learning.json"))

    def load():
        _post("post-1", 10)
        learning.persist()                            # e.g. a restore that repairs state
        return 1, 0

    rep = asyncio.run(smoke.run(use_x=False, query=_query(), load=load))
    assert _status(rep, "read-only") == "WARN"
    assert not (tmp_path / "learning.json").exists()
    learning.persist()                                # the guard is lifted afterwards
    assert (tmp_path / "learning.json").exists()


def test_a_link_without_the_post_id_fails(feeds):
    rep = asyncio.run(smoke.run(use_x=False, query=_query(), load=_load(("post-1", 10, "post-other"))))
    assert _status(rep, "links: UTM format") == "FAIL" and rep.failed


def test_a_naive_timestamp_column_fails_with_a_reason(feeds):
    cols = {"metadata": "json", "created_at": "timestamp without time zone", "session_id": "text", "event_name": "text"}
    rep = asyncio.run(smoke.run(use_x=False, query=_query(cols), load=_load(("post-1", 10))))
    assert _status(rep, "db: schema") == "FAIL" and _status(rep, "query: visits") == "SKIP"


def test_an_unreachable_database_fails(feeds):
    rep = asyncio.run(smoke.run(use_x=False, query=_query(fail=True), load=_load(("post-1", 10))))
    assert _status(rep, "db: connect") == "FAIL"


def test_x_is_checked_when_a_token_is_set(feeds, monkeypatch):
    monkeypatch.setenv("TWITTER_BEARER_TOKEN", "test")
    seen = []

    async def metrics(ids):
        seen.append(ids)
        return {"111": {"like_count": 3, "reply_count": 1, "retweet_count": 0, "quote_count": 0}}, ""

    monkeypatch.setattr(learning, "fetch_x_metrics", metrics)

    def load():
        _post("post-1", 10)
        store.POSTS[0]["externalIds"] = {"twitter": "111"}
        return 1, 0

    rep = asyncio.run(smoke.run(query=_query(), load=load))
    assert _status(rep, "x: metrics") == "PASS" and seen[0] == ["111"]
    dry = next(c for c in rep.checks if c["check"] == "dry run: collect outcomes")
    assert dry["data"]["changes"][0]["x"] == 4
    assert "x" not in (store.POSTS[0].get("outcome") or {})
