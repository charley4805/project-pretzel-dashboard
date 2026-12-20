"""
Learning from outcomes: which opening styles, topics and cold-email openings actually work.

    publish / send ──► wait out the window ──► outcome on the record ──► posterior per option
         ▲                                                                     │
         └──────────── next choice (Thompson sampling, with an exploration floor) ◄┘

Experiments
    social_hook   opening style of every autopilot post (runtime.HOOKS)
    social_topic  which autopilot topic gets the next post (the operator's own topic list)
    email_angle   framing of a lead's first cold email (ANGLES)

Outcomes
    Posts: distinct site visits tagged utm_content=<post id> in the 7×24 hours after publishing (the
    goal signal; a post with no link to our site counts as 0 once its week is over), or X engagements
    (likes, replies, reposts, quotes) read within 2 days of the week's end, when the operator picks that
    objective because visits are too sparse. Posts that failed or were rejected count as tries, never
    as results.
    First emails: the lead replied positively (or booked a meeting) within 14 days of the send. The
    result is kept on the lead (lead.firstEmail), so trimming the message log loses nothing. Bounces
    don't count either way; opt-outs are tracked as harm.

Safety rails
    * It only chooses among options a person already approved: hooks in code, topics the operator
      wrote, angles in code. It never touches publish/send modes, caps, the review or the breaker.
    * Every option keeps at least an EXPLORE share, so an early fluke can't lock one in.
    * Until each option has WARMUP tries, the least-tried option goes next (like the old rotation).
    * An email opening whose opt-out rate is clearly worse than the others is suspended and alerted;
      only a person reinstates it. A suspension beats a pin and the fallback rotation.
    * A broken outcome feed (tracking gap, query failure) never writes zeros: outcomes stay unmeasured.
      A zero becomes final only once a social visit has been recorded after the post's week ended.
    * Outcomes and the guardrail run once a day from the orchestrator's tick, goal or no goal.
    * AGENT_LEARNING=false, or pausing an experiment, falls back to plain rotation.

State (per-experiment settings, suspensions, the decision log) lives in learning-state.json next to
the other agent state. Outcomes live on the posts and leads themselves.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import logging
import os
import random
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.agents import store
from app.agents.jsonstate import JsonFile

logger = logging.getLogger(__name__)

_file = JsonFile("LEARNING_STATE_PATH", "learning-state.json")

WINDOW_DAYS = int(os.getenv("LEARNING_WINDOW_DAYS", "7"))              # a post's outcome window
EMAIL_WINDOW_DAYS = int(os.getenv("LEARNING_EMAIL_WINDOW_DAYS", "14"))  # first email → reply window
LOOKBACK_DAYS = 120          # older results describe a different audience; let them go
EXPLORE = float(os.getenv("LEARNING_EXPLORE", "0.15"))
WARMUP = 3                   # tries per option before the posterior gets a say
DRAWS = 4000                 # Monte Carlo draws for the report
MAX_DECISIONS = 200
HARM_MIN_N = 30              # first emails before an opening can be suspended for opt-outs
HARM_MIN_EVENTS = 3
HARM_CONFIDENCE = 0.95
WIN_CONFIDENCE = 0.95
LEAN_CONFIDENCE = 0.80
MIN_N = {"count": 6, "rate": 40}   # results the leader needs before it's called a winner
PRIOR_WEIGHT = {"count": 2.0, "rate": 20.0}  # how many results' worth the pooled prior is worth
SIGNUP_EVENTS = ("signup", "sign_up", "user_signed_up")
# What posts are scored on until a person picks otherwise. X engagement by default: no site records
# UTM-tagged visits yet (analytics_events is empty in production), so a visits objective learns nothing.
_SOCIAL_DEFAULT = os.getenv("LEARNING_SOCIAL_OBJECTIVE", "engagement").strip().lower()
SOCIAL_OBJECTIVE = _SOCIAL_DEFAULT if _SOCIAL_DEFAULT in ("visits", "engagement") else "engagement"

# Framing of a lead's first email. Each works with or without research, so every lead can get any
# of them (an opening that needs research would only reach researched leads and bias the result).
ANGLES: Dict[str, str] = {
    "problem": "Lead with one costly, everyday problem their trade has, in their words, then how Pretzel fixes it.",
    "question": "Lead with one specific yes/no question about how they handle that problem today.",
    "outcome": "Lead with the result they want (fewer missed change orders, faster payment), not the product.",
}

EXPERIMENTS: Dict[str, Dict[str, Any]] = {
    "social_hook": {"label": "Post opening style", "unit": "post", "kind": "count", "social": True},
    "social_topic": {"label": "Autopilot topic", "unit": "post", "kind": "count", "social": True},
    "email_angle": {"label": "Cold email opening", "unit": "first email", "kind": "rate", "social": False},
}
OBJECTIVES = {
    "visits": "site visits per post in its first {w} days (posts with a link to our site)",
    "engagement": "X engagements per post in its first {w} days (likes, replies, reposts, quotes)",
    "positive_reply": "positive replies (or meetings) per first email, within {w} days",
}


def _default_settings(name: str) -> Dict[str, Any]:
    return {"paused": False, "pinned": None, "suspended": {},
            "objective": SOCIAL_OBJECTIVE if EXPERIMENTS[name]["social"] else "positive_reply"}


STATE: Dict[str, Any] = {
    "experiments": {name: _default_settings(name) for name in EXPERIMENTS},
    "decisions": [],
    "lastRefreshAt": None,
    "lastRefresh": None,
    "trackingGap": None,
}


def allowed_objectives(name: str) -> List[str]:
    return ["visits", "engagement"] if EXPERIMENTS[name]["social"] else ["positive_reply"]


def enabled() -> bool:
    return os.getenv("AGENT_LEARNING", "true").lower() not in ("0", "false", "no", "off")


def settings(name: str) -> Dict[str, Any]:
    return STATE["experiments"].setdefault(name, _default_settings(name))


# ════════════════════════════════════════════════════════════
# PERSISTENCE
# ════════════════════════════════════════════════════════════

def persist() -> None:
    _file.save({"experiments": STATE["experiments"], "decisions": STATE["decisions"][:MAX_DECISIONS],
                "lastRefreshAt": STATE["lastRefreshAt"], "lastRefresh": STATE["lastRefresh"],
                "trackingGap": STATE["trackingGap"]})


def restore() -> bool:
    raw = _file.load()
    if not raw:
        return False
    for name, saved in (raw.get("experiments") or {}).items():
        if name in EXPERIMENTS and isinstance(saved, dict):
            s = settings(name)
            s["paused"] = bool(saved.get("paused"))
            s["pinned"] = saved["pinned"] if isinstance(saved.get("pinned"), str) else None
            s["suspended"] = {str(k): (v if isinstance(v, dict) else {}) for k, v in
                              (saved.get("suspended") if isinstance(saved.get("suspended"), dict) else {}).items()}
            s["objective"] = saved.get("objective") if saved.get("objective") in allowed_objectives(name) else \
                _default_settings(name)["objective"]
    STATE["decisions"] = [d for d in raw.get("decisions") or [] if isinstance(d, dict)][:MAX_DECISIONS]
    for k in ("lastRefreshAt", "lastRefresh", "trackingGap"):
        STATE[k] = raw.get(k)
    return True


def reset() -> None:
    STATE.update(experiments={name: _default_settings(name) for name in EXPERIMENTS}, decisions=[],
                 lastRefreshAt=None, lastRefresh=None, trackingGap=None)


def persistent() -> bool:
    return _file.persistent()


# ════════════════════════════════════════════════════════════
# OBSERVATIONS (derived from the records each time; nothing to drift out of sync)
# ════════════════════════════════════════════════════════════

def _ts(value: Any) -> Optional[dt.datetime]:
    if not value:
        return None
    try:
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


DEAD = ("cancelled", "rejected", "failed")  # never went out: a try (warm-up must move on), never a result


def live_arms(name: str, arms: List[str]) -> List[str]:
    """Options that may be chosen: suspended ones never are, unless nothing else is left."""
    suspended = settings(name).get("suspended") or {}
    return [a for a in arms if a not in suspended] or list(arms)


def pinned_arm(name: str, arms: List[str]) -> Optional[str]:
    """The pin, only while it's still a live option (a renamed topic or a suspended opening lets it go)."""
    pin = settings(name).get("pinned")
    return pin if pin in live_arms(name, arms) and pin in arms else None


def active(name: str, arms: Optional[List[str]] = None) -> bool:
    """Is the learner choosing (not off, paused or pinned)?"""
    arms = arms if arms is not None else arms_for(name)
    return enabled() and not settings(name).get("paused") and pinned_arm(name, arms) is None


def _post_arm(name: str, post: Dict[str, Any], arms: List[str]) -> Optional[str]:
    if name == "social_hook":
        return post.get("hook") if post.get("hook") in arms else None
    if name == "social_topic":
        brief = (post.get("brief") or "").strip()
        if post.get("origin") == "autopilot" and not post.get("campaignId") and brief in arms:
            return brief
    return None


def _post_reward(post: Dict[str, Any], objective: str, at: dt.datetime) -> Optional[float]:
    out = post.get("outcome") or {}
    if objective == "visits":
        if not post.get("trackedLinks"):
            # No link to our site: it can't send visits, which is a real 0 for "visits per post" once
            # its window is over. Leaving it out would flatter an option that makes Claude drop the link.
            w = window(post)
            return 0.0 if w and at >= w[1] else None
        if not out.get("final") or out.get("visits") is None:
            return None  # not measured yet (or the feed couldn't vouch for a zero)
        return float(out["visits"])
    x = out.get("x") or {}
    if not x.get("final") or x.get("late") or x.get("engagements") is None:
        return None  # a first reading taken long after day 7 is a lifetime total, not comparable
    return float(x["engagements"])


EXCLUDED = (-1.0, False)  # a bounce: says nothing about the opening, so neither a result nor pending


def _email_outcome(first: Dict[str, Any], lead: Dict[str, Any], at: dt.datetime) -> Optional[Tuple[float, bool]]:
    """(success, harmed) for a matured first email; None while it's too early; EXCLUDED if it bounced.

    Success is a positive reply (or a meeting) that came within the window: every opening gets the
    same 14 days, so early picks don't keep collecting wins that later picks haven't had time for.
    """
    sent = _ts(first.get("sentAt"))
    if sent is None or lead.get("lastReplyClass") == "bounce":
        return EXCLUDED
    end = sent + dt.timedelta(days=EMAIL_WINDOW_DAYS)
    if at < end:
        # Too early, even if they already said yes: counting early wins but not early silences would
        # inflate whichever opening got the most recent sends, which is the one already in the lead.
        return None
    replied = _ts(lead.get("repliedAt"))
    in_time = replied is not None and sent <= replied <= end
    success = in_time and (lead.get("lastReplyClass") == "positive"
                           or lead.get("stage") in ("meeting_scheduled", "converted"))
    harmed = lead.get("lastReplyClass") == "opt_out" or bool(lead.get("unsubscribed"))
    return (1.0 if success else 0.0), harmed


def observations(name: str, arms: List[str], at: Optional[dt.datetime] = None) -> Dict[str, Dict[str, Any]]:
    """Per arm: n results, total reward, harms, pending (assigned, no result yet), tries (all assignments)."""
    at = at or store.now()
    since = at - dt.timedelta(days=LOOKBACK_DAYS)
    stats = {a: {"n": 0, "total": 0.0, "harms": 0, "pending": 0, "tries": 0} for a in arms}
    if EXPERIMENTS[name]["social"]:
        objective = settings(name)["objective"]
        for p in store.POSTS:
            arm = _post_arm(name, p, arms)
            created = _ts(p.get("createdAt")) or _ts(p.get("publishedAt"))
            if arm is None or (created and created < since):
                continue
            stats[arm]["tries"] += 1
            if p.get("status") in DEAD:
                continue
            if objective == "engagement" and not tweet_id(p) and p.get("status") == "published" \
                    and (w := window(p)) and at >= w[1]:
                continue  # never went out on X: it can't have X engagement, so neither a result nor pending
            reward = _post_reward(p, objective, at) if p.get("status") == "published" else None
            if reward is None:
                stats[arm]["pending"] += 1
            else:
                stats[arm]["n"] += 1
                stats[arm]["total"] += reward
    else:
        # Read from the leads, not the message log: the log is trimmed, the leads aren't.
        for lead in store.LEADS.values():
            angle = lead.get("outreachAngle")
            if angle in stats and (_ts(lead.get("outreachAngleAt")) or at) >= since:
                stats[angle]["tries"] += 1  # chosen, whether or not it was sent: warm-up must see it
            first = lead.get("firstEmail") or {}
            if first.get("angle") not in stats or (_ts(first.get("sentAt")) or at) < since:
                continue
            result = _email_outcome(first, lead, at)
            if result is EXCLUDED:
                continue
            if result is None:
                stats[first["angle"]]["pending"] += 1
                continue
            reward, harmed = result
            stats[first["angle"]]["n"] += 1
            stats[first["angle"]]["total"] += reward
            stats[first["angle"]]["harms"] += int(harmed)
    return stats


# ════════════════════════════════════════════════════════════
# POSTERIORS
# ════════════════════════════════════════════════════════════

def _prior(kind: str, stats: Dict[str, Dict[str, Any]]) -> Tuple[float, float]:
    """Empirical-Bayes prior centred on the pooled mean: small samples are pulled toward the average."""
    n = sum(s["n"] for s in stats.values())
    total = sum(s["total"] for s in stats.values())
    k = PRIOR_WEIGHT[kind]
    if kind == "count":  # Gamma(shape, rate) over results per post
        mean = total / n if n else 0.0
        return k * mean + 0.5, k
    mean = total / n if n else 0.05
    mean = min(max(mean, 0.0), 1.0)
    return k * mean + 0.5, k * (1 - mean) + 0.5   # Beta(a, b) over a success rate


def _posterior(kind: str, s: Dict[str, Any], prior: Tuple[float, float]) -> Tuple[float, float]:
    a0, b0 = prior
    if kind == "count":
        return a0 + s["total"], b0 + s["n"]
    return a0 + s["total"], b0 + s["n"] - s["total"]


def _draw(kind: str, post: Tuple[float, float], rng: random.Random) -> float:
    a, b = post
    if kind == "count":
        return rng.gammavariate(a, 1.0 / b)
    return rng.betavariate(a, b)


def _mean(kind: str, post: Tuple[float, float]) -> float:
    a, b = post
    return a / b if kind == "count" else a / (a + b)


def _seed(*parts: Any) -> int:
    return int(hashlib.sha256(repr(parts).encode()).hexdigest()[:12], 16)


def analyse(name: str, arms: List[str], at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """Posterior summary per arm: mean, 90% interval, probability of being best. Deterministic for a given dataset."""
    kind = EXPERIMENTS[name]["kind"]
    stats = observations(name, arms, at)
    suspended = settings(name).get("suspended") or {}
    live = live_arms(name, arms)
    key = (name, tuple(arms), tuple(live), tuple((a, stats[a]["n"], stats[a]["total"]) for a in arms))
    cached = _ANALYSIS_CACHE.get(key)
    if cached is not None:  # same data, same answer: the page polls, and 4000 draws per arm add up
        return {**cached, "stats": stats, "arms": [{**r, "pending": stats[r["arm"]]["pending"],
                                                    "tries": stats[r["arm"]]["tries"],
                                                    "harms": stats[r["arm"]]["harms"],
                                                    "suspended": suspended.get(r["arm"])} for r in cached["arms"]]}
    prior = _prior(kind, stats)
    posts = {a: _posterior(kind, stats[a], prior) for a in arms}
    rng = random.Random(_seed(name, sorted((a, s["n"], s["total"]) for a, s in stats.items())))
    samples: Dict[str, List[float]] = {a: [] for a in arms}
    wins = {a: 0 for a in arms}
    for _ in range(DRAWS):
        draw = {a: _draw(kind, posts[a], rng) for a in arms}
        for a in arms:
            samples[a].append(draw[a])
        best = max(live, key=lambda a: draw[a]) if live else None
        if best is not None:
            wins[best] += 1
    out = []
    for a in arms:
        xs = sorted(samples[a])
        s = stats[a]
        out.append({"arm": a, "n": s["n"], "total": round(s["total"], 2), "pending": s["pending"],
                    "tries": s["tries"], "harms": s["harms"],
                    "observedMean": round(s["total"] / s["n"], 4) if s["n"] else None,
                    "posteriorMean": round(_mean(kind, posts[a]), 4),
                    "low": round(xs[int(0.05 * DRAWS)], 4) if xs else None,
                    "high": round(xs[int(0.95 * DRAWS) - 1], 4) if xs else None,
                    "pBest": round(wins[a] / DRAWS, 3) if a in live else 0.0,
                    "suspended": suspended.get(a)})
    if len(_ANALYSIS_CACHE) > 64:
        _ANALYSIS_CACHE.clear()
    _ANALYSIS_CACHE[key] = {"arms": out, "prior": prior}
    return {"arms": out, "prior": prior, "stats": stats}


_ANALYSIS_CACHE: Dict[Any, Dict[str, Any]] = {}


# ════════════════════════════════════════════════════════════
# CHOOSING
# ════════════════════════════════════════════════════════════

def _record(name: str, arm: str, mode: str) -> None:
    STATE["decisions"].insert(0, {"at": store.now().isoformat(), "experiment": name, "arm": arm, "mode": mode})
    del STATE["decisions"][MAX_DECISIONS:]
    persist()


def choose(name: str, arms: List[str], fallback: Callable[[], str],
           rng: Optional[random.Random] = None) -> str:
    """The next option for `name`. Falls back to the caller's rotation when learning is off or paused."""
    arms = list(dict.fromkeys(arms))
    if not arms:
        return fallback()
    s = settings(name)
    live = live_arms(name, arms)
    if not enabled() or s.get("paused"):
        arm = fallback()
        if arm in arms and arm not in live:  # rotation knows nothing about suspensions: skip ahead
            arm = next(a for a in arms[arms.index(arm):] + arms if a in live)
        return arm
    pin = pinned_arm(name, arms)
    if pin is not None:
        _record(name, pin, "pinned")
        return pin
    rng = rng or random.Random()
    kind = EXPERIMENTS[name]["kind"]
    stats = observations(name, live)
    least = min(stats[a]["tries"] for a in live)
    if least < WARMUP:  # every option gets a few tries before the numbers get a say
        arm = rng.choice([a for a in live if stats[a]["tries"] == least])
        _record(name, arm, "warmup")
        return arm
    if rng.random() < EXPLORE:
        arm = rng.choice(live)
        _record(name, arm, "explore")
        return arm
    prior = _prior(kind, stats)
    draws = {a: _draw(kind, _posterior(kind, stats[a], prior), rng) for a in live}
    arm = max(live, key=lambda a: draws[a])
    _record(name, arm, "thompson")
    return arm


# ════════════════════════════════════════════════════════════
# OUTCOME COLLECTION
# ════════════════════════════════════════════════════════════

# Hour buckets in UTC, so a post's window is exactly 7×24 hours whatever the database's time zone.
VISITS_SQL = (
    "SELECT metadata->>'utm_content' AS post_id, date_trunc('hour', created_at AT TIME ZONE 'UTC') AS hour, "
    "COUNT(DISTINCT session_id) AS visits, "
    "COUNT(*) FILTER (WHERE event_name IN ('signup', 'sign_up', 'user_signed_up')) AS signups "
    "FROM analytics_events WHERE metadata->>'utm_medium' = 'social' "
    "AND metadata->>'utm_content' IS NOT NULL AND created_at >= :since GROUP BY 1, 2"
)


async def fetch_post_visits(since: dt.datetime) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    """[{postId, hour (UTC), visits, signups}] from site analytics, or (None, why). Tests replace this."""
    try:
        from sqlalchemy import text as sa_text

        from app.models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            rows = (await db.execute(sa_text(VISITS_SQL), {"since": since})).fetchall()
    except Exception as exc:  # noqa: BLE001 - analytics down must never break the tick
        return None, f"analytics unavailable ({type(exc).__name__})"
    return [{"postId": r.post_id, "hour": r.hour, "visits": int(r.visits or 0), "signups": int(r.signups or 0)}
            for r in rows], ""


TWEET_ID_RE = re.compile(r"/status/(\d+)")


def tweet_id(post: Dict[str, Any]) -> Optional[str]:
    """The X post id, from a direct publish (externalIds) or a release URL (Postiz)."""
    eid = str((post.get("externalIds") or {}).get("twitter") or "")
    if eid.isdigit():
        return eid
    m = TWEET_ID_RE.search(str((post.get("releaseUrls") or {}).get("twitter") or ""))
    return m.group(1) if m else None


async def fetch_x_metrics(ids: List[str]) -> Tuple[Optional[Dict[str, Dict[str, int]]], str]:
    """{tweet id: public_metrics} for up to 100 ids, or (None, why). Tests replace this."""
    if not os.getenv("TWITTER_BEARER_TOKEN", "").strip():
        return None, "TWITTER_BEARER_TOKEN not set"
    from app.agents import engagement
    from app.agents.llm import AgentRuntimeError

    try:
        data = await engagement._get("/tweets", {"ids": ",".join(ids[:100]), "tweet.fields": "public_metrics"})
    except AgentRuntimeError as exc:
        return None, str(exc)[:200]
    return {str(t["id"]): t.get("public_metrics") or {} for t in data.get("data") or [] if t.get("id")}, ""


HOUR = dt.timedelta(hours=1)
X_LATE_DAYS = 2  # an X reading first taken this long after day 7 is a lifetime total: shown, not learned from


def window(post: Dict[str, Any]) -> Optional[Tuple[dt.datetime, dt.datetime]]:
    """[start, end) of the post's measurement window. Starts at the scheduled time when that's earlier:
    publishedAt can be stamped late (a Postiz confirmation, a retry), and clicks start when the post goes up."""
    published = _ts(post.get("publishedAt"))
    if published is None:
        return None
    scheduled = _ts(post.get("scheduledFor"))
    start = min(published, scheduled) if scheduled else published
    return start, start + dt.timedelta(days=WINDOW_DAYS)


async def refresh_post_outcomes(at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """Write visits (and X engagement) onto published posts. Never writes a zero it can't trust."""
    from app.agents import orchestrator

    at = at or store.now()
    since = at - dt.timedelta(days=LOOKBACK_DAYS)
    result: Dict[str, Any] = {"visitsUpdated": 0, "xUpdated": 0, "errors": []}
    published = [p for p in store.POSTS if p.get("status") == "published" and (w := window(p)) and w[0] >= since]

    tracked = [p for p in published if p.get("trackedLinks") and not (p.get("outcome") or {}).get("final")]
    if not tracked:
        STATE["trackingGap"] = None  # nothing waiting on visits: an old warning no longer applies
    else:
        rows, why = await fetch_post_visits(min(window(p)[0] for p in tracked) - dt.timedelta(days=1))
        gap = None
        if rows is not None and not any(r["visits"] for r in rows):
            gap = await orchestrator._social_tracking_gap(at, signups=False)
        STATE["trackingGap"] = gap
        if rows is None:
            result["errors"].append(why)
        elif gap:
            result["errors"].append(f"visits not recorded: {gap}")
        else:
            by_post: Dict[str, List[Dict[str, Any]]] = {}
            for r in rows:
                r["hour"] = _as_utc(r.get("hour"))
                by_post.setdefault(str(r["postId"]), []).append(r)
            latest = max((r["hour"] for r in rows if r["hour"] and r["visits"]), default=None)
            for p in tracked:
                start, end = window(p)
                # Buckets that overlap the window: the hour the post went up counts (its first clicks
                # land there), so the window runs up to an hour long at each edge, never short.
                hits = [r for r in by_post.get(p["id"], []) if r["hour"] and start - HOUR < r["hour"] < end]
                visits = sum(r["visits"] for r in hits)
                # A total is final only once the window is over AND tracking demonstrably still worked
                # after it closed: this post's own visits, or any social visit recorded since. Otherwise
                # a site change that drops UTM data would quietly turn every later post into a final 0.
                proven = visits > 0 or (latest is not None and latest >= end)
                final = at >= end + dt.timedelta(days=1) and proven  # a day's grace for late events
                out = p.setdefault("outcome", {})
                out.update(visits=visits, signups=sum(r["signups"] for r in hits), windowDays=WINDOW_DAYS,
                           measuredAt=at.isoformat(), final=final)
                if at >= end + dt.timedelta(days=1) and not proven:
                    out["waiting"] = "no social visit recorded since this post's week ended; not counted as 0 yet"
                    result["unproven"] = result.get("unproven", 0) + 1
                else:
                    out.pop("waiting", None)
                result["visitsUpdated"] += 1

    wanted = {tid: p for p in published if (tid := tweet_id(p)) and not ((p.get("outcome") or {}).get("x") or {}).get("final")}
    if wanted:
        ids = list(wanted)
        for i in range(0, len(ids), 100):
            metrics, why = await fetch_x_metrics(ids[i:i + 100])
            if metrics is None:
                result["errors"].append(f"X metrics: {why}")
                break
            for tid in ids[i:i + 100]:
                m = metrics.get(tid)
                if m is None:
                    continue  # deleted or not visible: unknown, not zero
                p = wanted[tid]
                out = p.setdefault("outcome", {})
                out["x"] = {"likes": int(m.get("like_count") or 0), "replies": int(m.get("reply_count") or 0),
                            "reposts": int(m.get("retweet_count") or 0), "quotes": int(m.get("quote_count") or 0),
                            "impressions": m.get("impression_count"),
                            "engagements": sum(int(m.get(k) or 0) for k in
                                               ("like_count", "reply_count", "retweet_count", "quote_count")),
                            "measuredAt": at.isoformat(), "final": at >= window(p)[1],
                            # first read well after day 7: a lifetime total, not a 7-day one
                            "late": at > window(p)[1] + dt.timedelta(days=X_LATE_DAYS)}
                result["xUpdated"] += 1
    return result


def _as_utc(value: Any) -> Optional[dt.datetime]:
    """An hour bucket as an aware UTC datetime (the query returns naive UTC)."""
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    if isinstance(value, dt.date):
        return dt.datetime(value.year, value.month, value.day, tzinfo=dt.timezone.utc)
    return _ts(value)


# ════════════════════════════════════════════════════════════
# GUARDRAIL: an email opening that drives opt-outs is suspended
# ════════════════════════════════════════════════════════════

async def check_harm(at: Optional[dt.datetime] = None) -> List[str]:
    """Suspend email openings whose opt-out rate is clearly above the rest. Returns newly suspended arms."""
    from app.agents import notify

    name = "email_angle"
    arms = list(ANGLES)
    s = settings(name)
    stats = observations(name, arms, at)
    suspended: List[str] = []
    for arm in arms:
        live = [a for a in arms if a not in s["suspended"]]
        if arm in s["suspended"] or len(live) <= 1:
            continue
        mine = stats[arm]
        rest_n = sum(stats[a]["n"] for a in arms if a != arm)
        rest_h = sum(stats[a]["harms"] for a in arms if a != arm)
        if mine["n"] < HARM_MIN_N or mine["harms"] < HARM_MIN_EVENTS or rest_n < HARM_MIN_N:
            continue
        rng = random.Random(_seed("harm", arm, mine["n"], mine["harms"], rest_n, rest_h))
        worse = sum(rng.betavariate(1 + mine["harms"], 1 + mine["n"] - mine["harms"])
                    > rng.betavariate(1 + rest_h, 1 + rest_n - rest_h) for _ in range(DRAWS)) / DRAWS
        if worse >= HARM_CONFIDENCE:
            reason = (f"{mine['harms']} opt-outs in {mine['n']} first emails vs {rest_h} in {rest_n} for the other "
                      f"openings ({worse:.0%} sure it's worse)")
            s["suspended"][arm] = {"at": store.now().isoformat(), "reason": reason}
            if s.get("pinned") == arm:
                s["pinned"] = None  # a pin never overrides the guardrail
                reason += "; it was pinned, and the pin has been removed"
            suspended.append(arm)
            store.log_activity("or-1", "Suspended an email opening", f"{arm}: {reason}"[:120], "Suspended", "red")
            await notify.alert(f"learning-harm-{arm}", f"Cold email opening \"{arm}\" suspended", reason + ". "
                               "The other openings carry on; reinstate it on the orchestrator page if you disagree.")
    if suspended:
        persist()
    return suspended


_REFRESH_LOCK = asyncio.Lock()


def refresh_due(at: Optional[dt.datetime] = None) -> bool:
    """Once a day, whether or not the orchestrator has a goal: learning doesn't depend on one."""
    if not enabled():
        return False
    at = at or store.now()
    last = _ts(STATE.get("lastRefreshAt"))
    return last is None or last.date() != at.date() or at - last >= dt.timedelta(days=1)


async def refresh(at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """Collect outcomes and run the guardrail. Called once a day by the orchestrator's tick. Never raises."""
    async with _REFRESH_LOCK:  # the button and the tick must not write the same posts at once
        return await _refresh(at)


async def _refresh(at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    from app.agents import social_ops

    at = at or store.now()
    try:
        result = await refresh_post_outcomes(at)
        if result["visitsUpdated"] or result["xUpdated"]:
            social_ops.persist()
        result["suspended"] = await check_harm(at)
    except Exception as exc:  # noqa: BLE001 - learning is a bonus; the plan must still go out
        logger.exception("learning refresh failed")
        result = {"errors": [f"{type(exc).__name__}: {str(exc)[:160]}"]}
    STATE["lastRefreshAt"] = at.isoformat()
    STATE["lastRefresh"] = result
    persist()
    return result


# ════════════════════════════════════════════════════════════
# REPORTING
# ════════════════════════════════════════════════════════════

def arms_for(name: str) -> List[str]:
    from app.agents import runtime
    from app.agents.config import store as config_store

    if name == "social_hook":
        return list(runtime.HOOKS)
    if name == "social_topic":
        return list(dict.fromkeys(config_store.get("social").autopilot.topics))
    return list(ANGLES)


def _arm_label(name: str, arm: str) -> str:
    from app.agents import runtime

    if name == "social_hook":
        return runtime.HOOKS.get(arm, arm)
    if name == "email_angle":
        return ANGLES.get(arm, arm)
    return arm


def _verdict(name: str, arms: List[Dict[str, Any]]) -> Tuple[str, Optional[str], str]:
    """(status, leader, plain-language note)."""
    s = settings(name)
    kind = EXPERIMENTS[name]["kind"]
    if not enabled():
        return "off", None, "Learning is off (AGENT_LEARNING=false): options rotate evenly."
    if s.get("paused"):
        return "paused", None, "Paused: options rotate evenly until you resume."
    pin = pinned_arm(name, [a["arm"] for a in arms])
    if pin is not None:
        return "pinned", pin, f"Pinned to \"{pin}\" by a person; nothing else is tried."
    if not arms:
        return "no_signal", None, "No options to compare."
    n = sum(a["n"] for a in arms)
    if n == 0:
        pending = sum(a["pending"] for a in arms)
        why = (f"{pending} tried, none with a result yet" if pending else "nothing tried yet")
        if EXPERIMENTS[name]["social"] and s["objective"] == "visits" and pending:
            why += (". Only posts with a link to our site can show visits; if few posts carry one, switch the "
                    "objective to X engagement")
        return "no_signal", None, f"No results yet: {why}."
    leader = max(arms, key=lambda a: a["pBest"])
    if leader["pBest"] >= WIN_CONFIDENCE and leader["n"] >= MIN_N[kind] and n >= 2 * MIN_N[kind]:
        return "winner", leader["arm"], (f"\"{leader['arm']}\" is best with {leader['pBest']:.0%} confidence "
                                         f"after {n} results. It gets most tries; the rest still get a few.")
    if leader["pBest"] >= LEAN_CONFIDENCE:
        return "leaning", leader["arm"], (f"Leaning toward \"{leader['arm']}\" ({leader['pBest']:.0%}), "
                                          f"but {n} results isn't enough to be sure.")
    return "exploring", None, f"Too close to call after {n} results; still spreading tries."


def report(at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    out = []
    for name, meta in EXPERIMENTS.items():
        arms = arms_for(name)
        s = settings(name)
        analysis = analyse(name, arms, at) if arms else {"arms": []}
        rows = [{**row, "label": _arm_label(name, row["arm"])} for row in analysis["arms"]]
        status, leader, note = _verdict(name, rows)
        window = WINDOW_DAYS if meta["social"] else EMAIL_WINDOW_DAYS
        out.append({"name": name, "label": meta["label"], "unit": meta["unit"], "kind": meta["kind"],
                    "objective": s["objective"], "objectiveLabel": OBJECTIVES[s["objective"]].format(w=window),
                    "objectives": allowed_objectives(name),
                    "paused": bool(s.get("paused")), "pinned": pinned_arm(name, arms),
                    "status": status, "leader": leader, "note": note, "arms": rows})
    return {"enabled": enabled(), "experiments": out, "decisions": STATE["decisions"][:30],
            "lastRefreshAt": STATE["lastRefreshAt"], "lastRefresh": STATE["lastRefresh"],
            "trackingGap": STATE["trackingGap"], "explore": EXPLORE, "warmup": WARMUP,
            "persistent": persistent()}


def summary_for_brief(at: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    """Compact version for the orchestrator's daily brief (numbers only, no prose to repeat)."""
    rows = []
    for e in report(at)["experiments"]:
        rows.append({"experiment": e["label"], "objective": e["objectiveLabel"], "status": e["status"],
                     "leader": e["leader"],
                     "options": [{"option": a["arm"], "results": a["n"], "average": a["observedMean"],
                                  "chanceBest": a["pBest"]} for a in e["arms"] if a["n"] or a["pending"]][:8]})
    return rows


# ════════════════════════════════════════════════════════════
# OPERATOR CONTROLS
# ════════════════════════════════════════════════════════════

def update(name: str, *, paused: Optional[bool] = None, pinned: Any = ..., objective: Optional[str] = None,
           reinstate: Optional[str] = None, by: str = "Operator") -> Dict[str, Any]:
    if name not in EXPERIMENTS:
        raise KeyError(name)
    s = settings(name)
    changes = []
    if paused is not None:
        s["paused"] = bool(paused)
        changes.append("paused" if paused else "resumed")
    if pinned is not ...:
        if pinned is not None and pinned not in arms_for(name):
            raise ValueError(f"Unknown option: {pinned}")
        if pinned is not None and pinned in (s.get("suspended") or {}):
            raise ValueError(f"{pinned} is suspended for opt-outs; reinstate it before pinning it")
        s["pinned"] = pinned
        changes.append(f"pinned to {pinned}" if pinned else "unpinned")
    if objective is not None:
        allowed = allowed_objectives(name)
        if objective not in allowed:
            raise ValueError(f"Objective must be one of {', '.join(allowed)}")
        s["objective"] = objective
        changes.append(f"objective {objective}")
    if reinstate is not None:
        if s["suspended"].pop(reinstate, None) is None:
            raise ValueError(f"{reinstate} isn't suspended")
        changes.append(f"reinstated {reinstate}")
    if changes:
        store.log_activity("or-1", f"Learning: {EXPERIMENTS[name]['label']}", f"{by}: {', '.join(changes)}"[:120],
                           "Updated", "violet")
        persist()
    return s
