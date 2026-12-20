"""
Read-only smoke test for the learning loop against a real deployment: real analytics, real X.

    railway ssh --service <backend>                       # inside the container: env + state volume
    python -m scripts.learning_smoke                      # all checks
    python -m scripts.learning_smoke --no-x               # skip the X API (no read spent)
    python -m scripts.learning_smoke --tweet-id 1871...   # check X with a known post when none are on record
    python -m scripts.learning_smoke --json report.json   # also write the full report

Run it where the backend runs (Railway: `railway ssh`), not on a laptop with `railway run`:
the posts and leads it checks live on the service's volume, and a private DATABASE_URL
(*.railway.internal) only resolves inside Railway. On a laptop it still checks the database
and X, and says the posts are missing.

What it proves, in order:
  1. Configuration: DATABASE_URL, TWITTER_BEARER_TOKEN, state files on a volume.
  2. The post links carry utm_medium=social and utm_content=<post id>, which the visits query joins on.
  3. analytics_events has the columns and types the query needs.
  4. UTM coverage over 30 days: social events, how many name a post we know.
  5. The real visits query (hour buckets in UTC) runs on this Postgres and returns usable rows.
  6. The tracking-gap check the orchestrator uses.
  7. A dry run of outcome collection on a copy of the posts: what would be written, X included.
  8. The learning report as the panel would show it.

Nothing is written: every state save, config save and alert is blocked for the run, and any
attempt is reported. The only outside calls are SELECTs on analytics_events and, unless --no-x,
one X API read per 100 posts (X bills reads on pay-per-use plans).

Exit code 1 when any check FAILs; WARN means it works but learning will be blind or slow.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import datetime as dt
import json
import os
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlsplit

from app.agents import learning, orchestrator, sales_ops, social_state, store
from app.agents.config import ConfigStore
from app.agents.jsonstate import JsonFile

PASS, WARN, FAIL, SKIP, INFO = "PASS", "WARN", "FAIL", "SKIP", "INFO"
LOOKBACK_DAYS = 30
REQUIRED_COLUMNS = {"metadata", "created_at", "session_id", "event_name"}

Query = Callable[[str, Dict[str, Any]], Any]


class Report:
    def __init__(self) -> None:
        self.checks: List[Dict[str, Any]] = []

    def add(self, name: str, status: str, detail: str, **data: Any) -> None:
        self.checks.append({"check": name, "status": status, "detail": detail, **({"data": data} if data else {})})

    @property
    def failed(self) -> bool:
        return any(c["status"] == FAIL for c in self.checks)

    def print(self) -> None:
        width = max(len(c["check"]) for c in self.checks) if self.checks else 10
        for c in self.checks:
            print(f"[{c['status']:4}] {c['check']:<{width}}  {c['detail']}")
        counts = {s: sum(1 for c in self.checks if c["status"] == s) for s in (PASS, WARN, FAIL, SKIP)}
        print("\n" + ", ".join(f"{n} {s.lower()}" for s, n in counts.items() if n))


# ════════════════════════════════════════════════════════════
# READ-ONLY GUARD
# ════════════════════════════════════════════════════════════

class ReadOnly:
    """Blocks every state write and alert for the duration, and remembers what tried."""

    def __init__(self) -> None:
        self.attempts: List[str] = []
        self._saved: List[Tuple[Any, str, Any]] = []

    def _block(self, owner: Any, attr: str, label: str, coro: bool = False) -> None:
        self._saved.append((owner, attr, getattr(owner, attr)))

        if coro:
            async def blocked(*a: Any, **k: Any) -> None:
                self.attempts.append(label)
        else:
            def blocked(*a: Any, **k: Any) -> None:  # type: ignore[misc]
                self.attempts.append(label)
        setattr(owner, attr, blocked)

    def __enter__(self) -> "ReadOnly":
        from app.agents import notify

        self._block(JsonFile, "save", "agent state file")
        self._block(social_state, "save", "social state file")
        self._block(ConfigStore, "_save", "agent config file")
        self._block(orchestrator, "save", "orchestrator state file")
        self._block(notify, "alert", "alert", coro=True)
        return self

    def __exit__(self, *exc: Any) -> None:
        for owner, attr, original in reversed(self._saved):
            setattr(owner, attr, original)


def load_state() -> Tuple[int, int]:
    """Posts and leads from the volume, the way startup does, minus startup's repairs (which write)."""
    posts = social_state.load({})
    sales_ops.restore()
    learning.restore()
    return posts, len(store.LEADS)


async def db_query(sql: str, params: Dict[str, Any]) -> List[Any]:
    from sqlalchemy import text as sa_text

    from app.models.database import AsyncSessionLocal

    async with AsyncSessionLocal() as db:
        return (await db.execute(sa_text(sql), params)).fetchall()


# ════════════════════════════════════════════════════════════
# CHECKS
# ════════════════════════════════════════════════════════════

def check_config(rep: Report) -> None:
    if os.getenv("DATABASE_URL", "").strip():
        rep.add("config: database", PASS, "DATABASE_URL is set")
    else:
        rep.add("config: database", FAIL, "DATABASE_URL is not set: visits can't be measured")
    if os.getenv("TWITTER_BEARER_TOKEN", "").strip():
        rep.add("config: X token", PASS, "TWITTER_BEARER_TOKEN is set")
    else:
        rep.add("config: X token", WARN, "TWITTER_BEARER_TOKEN is not set: the X engagement objective has no data")
    if not learning.enabled():
        rep.add("config: learning", WARN, "AGENT_LEARNING=false: the agents rotate instead of learning")
    if learning.persistent() and social_state._path() is not None:
        rep.add("config: state volume", PASS, f"state files under {social_state._path().parent}")
    else:
        rep.add("config: state volume", WARN, "no AGENT_CONFIG_PATH/state paths: pins, suspensions and outcomes "
                                             "are lost on restart (and this run sees no posts)")


def _tweet_posts() -> List[Dict[str, Any]]:
    return [p for p in store.POSTS if p.get("status") == "published" and learning.tweet_id(p)]


def check_records(rep: Report, posts_loaded: int, leads_loaded: int, at: dt.datetime) -> None:
    published = [p for p in store.POSTS if p.get("status") == "published"]
    autopilot = [p for p in published if p.get("origin") == "autopilot"]
    tracked = [p for p in published if p.get("trackedLinks")]
    firsts = [l for l in store.LEADS.values() if (l.get("firstEmail") or {}).get("angle")]
    data = {"posts": posts_loaded, "published": len(published), "autopilot": len(autopilot),
            "withLinks": len(tracked), "withXId": len(_tweet_posts()), "leads": leads_loaded,
            "firstEmailsOnRecord": len(firsts)}
    summary = (f"{posts_loaded} posts ({len(published)} published, {len(autopilot)} autopilot, {len(tracked)} with "
               f"links, {len(_tweet_posts())} on X); {leads_loaded} leads, {len(firsts)} first emails on record")
    if not posts_loaded:
        rep.add("state: records", WARN, "no posts loaded. Run this inside the backend container (railway ssh), "
                                        "where the state volume is mounted", **data)
        return
    rep.add("state: records", PASS if published else WARN, summary, **data)
    finished = [p for p in autopilot if (w := learning.window(p)) and w[1] <= at]
    if finished:
        share = sum(1 for p in finished if p.get("trackedLinks")) / len(finished)
        rep.add("state: link share", WARN if share < 0.3 else PASS,
                f"{share:.0%} of {len(finished)} finished autopilot posts carry a link to the site"
                + (": visits will mostly measure 'had a link'; consider the X engagement objective"
                   if share < 0.3 else ""), share=round(share, 3))
    if firsts:
        rep.add("state: email results", INFO, "first emails are recorded on leads (sent from this release on)")
    elif any(m.get("touch") == 1 and m.get("status") == "sent" for m in sales_ops.MESSAGES):
        rep.add("state: email results", INFO, "earlier first emails predate this release and carry no opening; "
                                              "email learning starts with the next sends")


def check_links(rep: Report) -> None:
    """The visits query joins on utm_medium=social and utm_content=<post id>: the links must say exactly that."""
    bad, checked = [], 0
    for p in store.POSTS:
        for url in p.get("trackedLinks") or []:
            q = dict(parse_qsl(urlsplit(url).query))
            checked += 1
            if q.get("utm_medium") != "social" or q.get("utm_content") != p["id"]:
                bad.append({"post": p["id"], "url": url[:200]})
    if not checked:
        rep.add("links: UTM format", SKIP, "no tracked links on record")
    elif bad:
        rep.add("links: UTM format", FAIL, f"{len(bad)} of {checked} links don't carry utm_medium=social and "
                                           "utm_content=<post id>: their visits can't be attributed", bad=bad[:5])
    else:
        rep.add("links: UTM format", PASS, f"all {checked} tracked links carry utm_medium=social and the post id")


async def check_database(rep: Report, query: Query, at: dt.datetime) -> bool:
    try:
        await query("SELECT 1", {})
    except Exception as exc:  # noqa: BLE001
        rep.add("db: connect", FAIL, f"can't reach the database: {type(exc).__name__}: {str(exc)[:160]}")
        return False
    rep.add("db: connect", PASS, "connected")

    try:
        cols = {r[0]: r[1] for r in await query(
            "SELECT column_name, data_type FROM information_schema.columns WHERE table_name = 'analytics_events'", {})}
    except Exception as exc:  # noqa: BLE001
        rep.add("db: schema", FAIL, f"can't read analytics_events columns: {type(exc).__name__}")
        return False
    missing = REQUIRED_COLUMNS - set(cols)
    if missing:
        rep.add("db: schema", FAIL, f"analytics_events is missing {', '.join(sorted(missing))}", columns=cols)
        return False
    notes = []
    if cols["metadata"] not in ("jsonb", "json"):
        notes.append(f"metadata is {cols['metadata']}, not json/jsonb")
    if cols["created_at"] != "timestamp with time zone":
        # asyncpg refuses a timezone-aware parameter against a naive column, and every visits and
        # orchestrator metric query passes one: they would all fail, not just this smoke test.
        notes.append(f"created_at is {cols['created_at']}, not timestamp with time zone: the visits query and the "
                     "orchestrator's metric queries pass UTC-aware times and will fail against it")
    rep.add("db: schema", FAIL if notes else PASS,
            "; ".join(notes) or f"columns present (created_at is {cols['created_at']})", columns=cols)
    if notes:
        return False

    since = at - dt.timedelta(days=LOOKBACK_DAYS)
    try:
        row = (await query(
            "SELECT COUNT(*) AS total, "
            "COUNT(*) FILTER (WHERE metadata->>'utm_medium' IS NOT NULL) AS with_utm, "
            "COUNT(*) FILTER (WHERE metadata->>'utm_medium' = 'social') AS social, "
            "COUNT(*) FILTER (WHERE metadata->>'utm_medium' = 'social' AND metadata->>'utm_content' IS NOT NULL) "
            "AS social_with_content, MAX(created_at) AS latest "
            "FROM analytics_events WHERE created_at >= :since", {"since": since}))[0]
        contents = [r[0] for r in await query(
            "SELECT DISTINCT metadata->>'utm_content' FROM analytics_events WHERE metadata->>'utm_medium' = 'social' "
            "AND metadata->>'utm_content' IS NOT NULL AND created_at >= :since LIMIT 500", {"since": since})]
    except Exception as exc:  # noqa: BLE001
        rep.add("db: UTM coverage", FAIL, f"coverage query failed: {type(exc).__name__}: {str(exc)[:160]}")
        return False
    total, with_utm, social, social_content, latest = row
    known = {p["id"] for p in store.POSTS}
    matched = [c for c in contents if c in known]
    data = {"events": total, "withUtm": with_utm, "social": social, "socialWithContent": social_content,
            "latestEvent": str(latest) if latest else None, "distinctContent": len(contents),
            "matchingKnownPosts": len(matched), "unknownSample": [c for c in contents if c not in known][:5]}
    detail = (f"{LOOKBACK_DAYS} days: {total} events, {with_utm} with UTM, {social} from social "
              f"({social_content} name a post); {len(matched)} of {len(contents)} post ids match posts on record")
    if total == 0:
        rep.add("db: UTM coverage", WARN, detail + ". No events at all: is the site writing to this database?", **data)
    elif social == 0:
        rep.add("db: UTM coverage", WARN, detail + ". No social visits recorded: if linked posts went out, the site "
                                          "isn't storing UTM parameters", **data)
    elif contents and not matched and known:
        rep.add("db: UTM coverage", WARN, detail + ". None match a post on record: wrong database, or the state "
                                          "volume isn't this deployment's", **data)
    else:
        rep.add("db: UTM coverage", PASS, detail, **data)
    return True


async def check_visits_query(rep: Report, at: dt.datetime) -> None:
    rows, why = await learning.fetch_post_visits(at - dt.timedelta(days=LOOKBACK_DAYS))
    if rows is None:
        rep.add("query: visits", FAIL, f"the learning visits query failed: {why}")
        return
    bad = [r for r in rows if not isinstance(r.get("hour"), (dt.datetime, dt.date))]
    if bad:
        rep.add("query: visits", FAIL, f"{len(bad)} rows have an hour bucket that isn't a timestamp: "
                                       f"{type(bad[0].get('hour')).__name__}")
        return
    hours = [learning._as_utc(r["hour"]) for r in rows]
    off_hour = [h for h in hours if h and (h.minute or h.second)]
    total = sum(r["visits"] for r in rows)
    span = f"{min(hours):%Y-%m-%d %H:00} → {max(hours):%Y-%m-%d %H:00} UTC" if hours else "no rows"
    if off_hour:
        rep.add("query: visits", FAIL, f"hour buckets aren't on the hour ({off_hour[0]}): the time zone conversion "
                                       "isn't doing what the window math expects")
        return
    rep.add("query: visits", PASS, f"{len(rows)} post-hour rows, {total} visits ({span})",
            rows=len(rows), visits=total)


async def check_tracking_gap(rep: Report, at: dt.datetime) -> None:
    gap = await orchestrator._social_tracking_gap(at, signups=False)
    rep.add("tracking gap", WARN if gap else PASS, gap or "no gap: a zero from tracked posts can be trusted")


async def check_x(rep: Report, tweet_id: Optional[str]) -> None:
    ids = [learning.tweet_id(p) for p in _tweet_posts()][:5] or ([tweet_id] if tweet_id else [])
    if not ids:
        rep.add("x: metrics", SKIP, "no published X posts on record; pass --tweet-id to check the API anyway")
        return
    metrics, why = await learning.fetch_x_metrics(ids)
    if metrics is None:
        rep.add("x: metrics", FAIL if os.getenv("TWITTER_BEARER_TOKEN") else WARN, f"X read failed: {why}")
        return
    if not metrics:
        rep.add("x: metrics", WARN, f"X returned none of {len(ids)} posts (deleted, protected, or another account's "
                                    "token)", ids=ids)
        return
    keys = {"like_count", "reply_count", "retweet_count", "quote_count"}
    lacking = [tid for tid, m in metrics.items() if not keys <= set(m)]
    if lacking:
        rep.add("x: metrics", FAIL, f"public_metrics is missing fields for {lacking[:3]}", sample=metrics)
        return
    impressions = sum(1 for m in metrics.values() if m.get("impression_count") is not None)
    rep.add("x: metrics", PASS, f"read {len(metrics)} of {len(ids)} posts; impressions present on {impressions}",
            sample={k: metrics[k] for k in list(metrics)[:2]})


async def check_dry_refresh(rep: Report, at: dt.datetime, use_x: bool) -> None:
    """Outcome collection on a copy of the posts: what a real refresh would write."""
    original = store.POSTS[:]
    before = {p["id"]: copy.deepcopy(p.get("outcome")) for p in original}
    gap = learning.STATE.get("trackingGap")
    fetch_x = learning.fetch_x_metrics
    if not use_x:
        async def no_x(ids: List[str]) -> Tuple[None, str]:
            return None, "skipped (--no-x)"  # filtered from the errors below
        learning.fetch_x_metrics = no_x  # type: ignore[assignment]
    store.POSTS[:] = copy.deepcopy(original)
    try:
        result = await learning.refresh_post_outcomes(at)
        changes = []
        for p in store.POSTS:
            out = p.get("outcome") or {}
            if out != (before.get(p["id"]) or {}):
                changes.append({"post": p["id"], "visits": out.get("visits"), "final": out.get("final"),
                                "waiting": bool(out.get("waiting")),
                                "x": (out.get("x") or {}).get("engagements"), "xLate": (out.get("x") or {}).get("late")})
    finally:
        store.POSTS[:] = original
        learning.STATE["trackingGap"] = gap
        learning.fetch_x_metrics = fetch_x  # type: ignore[assignment]
    errors = [e for e in result.get("errors") or [] if "skipped (--no-x)" not in e]
    detail = (f"would update visits on {result['visitsUpdated']} posts and X on {result['xUpdated']}"
              + (f"; {result['unproven']} zero(s) held back until tracking is proven" if result.get("unproven") else "")
              + (f"; errors: {'; '.join(errors)}" if errors else ""))
    status = PASS if not errors else (WARN if result["visitsUpdated"] or result["xUpdated"] else FAIL)
    rep.add("dry run: collect outcomes", status, detail, changes=changes[:20])


def check_report(rep: Report, at: dt.datetime) -> None:
    try:
        r = learning.report(at)
    except Exception as exc:  # noqa: BLE001
        rep.add("learning report", FAIL, f"the panel's report fails: {type(exc).__name__}: {str(exc)[:160]}")
        return
    for e in r["experiments"]:
        n = sum(a["n"] for a in e["arms"])
        pending = sum(a["pending"] for a in e["arms"])
        rep.add(f"learning: {e['name']}", INFO,
                f"{e['status']}{' → ' + str(e['leader']) if e['leader'] else ''}; {n} results, {pending} pending, "
                f"objective {e['objective']}")


# ════════════════════════════════════════════════════════════
# MAIN
# ════════════════════════════════════════════════════════════

async def run(*, use_x: bool = True, tweet_id: Optional[str] = None, query: Query = db_query,
              at: Optional[dt.datetime] = None, load: Callable[[], Tuple[int, int]] = load_state) -> Report:
    at = at or store.now()
    rep = Report()
    with ReadOnly() as guard:
        posts, leads = load()
        check_config(rep)
        check_records(rep, posts, leads, at)
        check_links(rep)
        db_ok = await check_database(rep, query, at) if os.getenv("DATABASE_URL", "").strip() else False
        if db_ok:
            await check_visits_query(rep, at)
            await check_tracking_gap(rep, at)
        else:
            rep.add("query: visits", SKIP, "skipped: the database checks above failed")
        if use_x:
            await check_x(rep, tweet_id)
        else:
            rep.add("x: metrics", SKIP, "--no-x")
        x_ready = use_x and bool(os.getenv("TWITTER_BEARER_TOKEN", "").strip())  # a missing token is reported above
        if db_ok or x_ready:
            await check_dry_refresh(rep, at, x_ready)
        check_report(rep, at)
    if guard.attempts:
        rep.add("read-only", WARN, f"blocked {len(guard.attempts)} write(s): {', '.join(sorted(set(guard.attempts)))}")
    else:
        rep.add("read-only", PASS, "nothing was written")
    return rep


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--no-x", action="store_true", help="skip the X API")
    ap.add_argument("--tweet-id", help="an X post id to check when none are on record")
    ap.add_argument("--json", metavar="PATH", help="also write the full report as JSON")
    args = ap.parse_args(argv)
    rep = asyncio.run(run(use_x=not args.no_x, tweet_id=args.tweet_id))
    rep.print()
    if args.json:
        with open(args.json, "w") as fh:
            json.dump({"at": store.now().isoformat(), "checks": rep.checks}, fh, indent=2, default=str)
        print(f"report written to {args.json}")
    return 1 if rep.failed else 0


if __name__ == "__main__":
    sys.exit(main())
