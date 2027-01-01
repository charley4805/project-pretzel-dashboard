"""
Growth orchestrator: one monthly goal, measured daily, steering the other agents.

    Monthly goal ("120 signups in 2026-12")
            │
      daily tick (runHourUtc)
      ├─ measure: read the goal metric for this month from its real source
      ├─ pace:    expected-by-today vs actual → ahead / on_track / behind / at_risk
      └─ plan:    actions on the levers it controls
            ├─ set_cadence       social autopilot postsPerWeek, within the goal's bounds
            ├─ reorder_topics    topics whose posts brought visits/signups go first
            ├─ add_topics        new topic ideas from Claude (always needs a human)
            ├─ enable_autopilot  when the cadence lever is off (always needs a human)
            ├─ draft_campaign_posts  keep every active campaign stocked with drafts
            ├─ enable_outreach   cold email sequences off while the goal is open (needs a human)
            ├─ set_outreach_cap  raise the daily cold-email cap, ramped ≤ +50%/week (deliverability)
            └─ operator_task     things only a person can do (checklist, never automated)

Safety rails
    * Publishing is untouched: posts still go through Social's publishMode
      (approval by default). The orchestrator changes *how much* and *what about*,
      never *whether a human reviews*.
    * autoApply=false (default): every action waits for an Apply click.
      autoApply=true: set_cadence, reorder_topics, set_outreach_cap and
      draft_campaign_posts apply on their own; turning an engine on never does.
    * Cadence moves at most once per CADENCE_COOLDOWN_DAYS, so it can't ratchet
      up daily before the last change has had time to show in the numbers.
    * A metric whose source is unreachable produces no actions, only a report
      saying why. It never steers on a zero it can't trust.

State (goal, plans, month history) lives in one JSON file next to the agent
settings on the Railway volume: ORCHESTRATOR_STATE_PATH, or
<dir of AGENT_CONFIG_PATH>/orchestrator-state.json. Without either it stays in
memory (tests, local dev).
"""
from __future__ import annotations

import asyncio
import calendar
import datetime as dt
import json
import logging
import math
import os
import re
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Tuple

from pydantic import BaseModel, Field, field_validator, model_validator

from app.agents import store
from app.agents.config import store as config_store
from app.agents.llm import AgentRuntimeError, get_llm

logger = logging.getLogger(__name__)

AGENT_ID = "or-1"
CADENCE_COOLDOWN_DAYS = 7
MAX_PLANS = 90
MAX_HISTORY = 36
EARLY_FRACTION = 0.1  # first ~3 days of a month: too early to judge pace


# ════════════════════════════════════════════════════════════
# METRICS
# ════════════════════════════════════════════════════════════

@dataclass(frozen=True)
class MetricDef:
    key: str
    label: str
    unit: str            # "count" | "usd"
    kind: str            # "flow": counted within the month | "level": a running total to grow
    source: str
    social_lever: bool   # can the social autopilot plausibly move it?
    outreach_lever: bool = False  # can cold email plausibly move it?


METRICS: Dict[str, MetricDef] = {m.key: m for m in [
    MetricDef("signups", "Pretzel.io signups", "count", "flow", "Pretzel.io users created this month", True, True),
    MetricDef("social_signups", "Signups from social posts", "count", "flow",
              "Signup events tagged utm_medium=social this month", True),
    MetricDef("social_visits", "Visits from social posts", "count", "flow",
              "Distinct sessions tagged utm_medium=social this month", True),
    MetricDef("paid_subscriptions", "New paid subscriptions", "count", "flow",
              "Paid-tier subscriptions started this month", True, True),
    MetricDef("mrr", "Monthly recurring revenue", "usd", "level",
              "MRR from active/trialing subscriptions (Sales tier prices)", False, True),
    MetricDef("knot_contractors", "PretzelKnot contractors", "count", "level",
              "Directory profiles (Knot /api/admin/metrics)", True, True),
    MetricDef("knot_active_listings", "PretzelKnot active listings", "count", "level",
              "Listings homeowners can find (Knot /api/admin/metrics)", True, True),
    MetricDef("sales_replies", "Replies to cold email", "count", "flow",
              "Prospects who answered an outreach email this month (Sales pipeline)", False, True),
]}

MetricKey = Literal["signups", "social_signups", "social_visits", "paid_subscriptions",
                    "mrr", "knot_contractors", "knot_active_listings", "sales_replies"]

# (value, reason). value None means "couldn't measure"; reason says why.
Reading = Tuple[Optional[float], str]
Collector = Callable[[dt.datetime, dt.datetime], Awaitable[Reading]]


async def _db_scalar(sql: str, params: Dict[str, Any]) -> Reading:
    try:
        from sqlalchemy import text as sa_text

        from app.models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            value = (await db.execute(sa_text(sql), params)).scalar()
        return float(value or 0), ""
    except Exception as exc:  # no DATABASE_URL, table missing, DB down
        logger.warning("orchestrator metric query failed: %s", exc)
        return None, f"Pretzel.io database unavailable ({type(exc).__name__})"


async def _signups(start: dt.datetime, end: dt.datetime) -> Reading:
    return await _db_scalar("SELECT COUNT(*) FROM users WHERE created_at >= :s AND created_at < :e",
                            {"s": start, "e": end})


SIGNUP_EVENTS = "('signup', 'sign_up', 'user_signed_up')"
TRACKING_LOOKBACK_DAYS = 90
TRACKED_POST_GRACE_DAYS = 2  # a post needs a little time before "no visits at all" means broken tracking


def _tracked_posts_published(end: dt.datetime) -> int:
    """Posts with UTM-tagged links published in the 30 days before now (or the month end, if past)."""
    ref = min(end, store.now())
    lo, hi = ref - dt.timedelta(days=30), ref - dt.timedelta(days=TRACKED_POST_GRACE_DAYS)
    n = 0
    for p in store.POSTS:
        ts = _parse_ts(p.get("publishedAt"))
        if p.get("status") == "published" and p.get("trackedLinks") and ts is not None and lo <= ts < hi:
            n += 1
    return n


async def _social_tracking_gap(end: dt.datetime, *, signups: bool) -> Optional[str]:
    """Why a zero for a UTM-attributed metric can't be trusted, or None when it can.

    0 is only a real zero when attribution demonstrably works, or when nothing that could
    produce it has gone out yet. Otherwise the orchestrator would steer hard on a number that
    is zero only because the site never records UTM data.
    """
    since = {"since": end - dt.timedelta(days=TRACKING_LOOKBACK_DAYS), "e": end}
    visits, why = await _db_scalar(
        "SELECT COUNT(*) FROM analytics_events WHERE metadata->>'utm_medium' = 'social' "
        "AND created_at >= :since AND created_at < :e", since)
    if visits is None:
        return why
    if signups and visits > 0:
        tagged, why = await _db_scalar(
            f"SELECT COUNT(*) FROM analytics_events WHERE event_name IN {SIGNUP_EVENTS} "
            "AND metadata->>'utm_medium' IS NOT NULL AND created_at >= :since AND created_at < :e", since)
        if tagged is None:
            return why
        if tagged == 0:
            return (f"visits from social are recorded, but no signup event in {TRACKING_LOOKBACK_DAYS} days carries "
                    "UTM data: the signup flow isn't passing attribution through, so 0 can't be trusted")
        return None
    if visits == 0:
        posted = _tracked_posts_published(end)
        if posted:
            return (f"{posted} post(s) with tracked links went out in the last 30 days but no visit tagged "
                    f"utm_medium=social was recorded in {TRACKING_LOOKBACK_DAYS} days: check that the site "
                    "records UTM parameters in analytics_events")
    return None  # tracking works, or nothing tracked has gone out yet: 0 is real


async def _social_signups(start: dt.datetime, end: dt.datetime) -> Reading:
    value, reason = await _db_scalar(
        "SELECT COUNT(*) FROM analytics_events WHERE metadata->>'utm_medium' = 'social' "
        f"AND event_name IN {SIGNUP_EVENTS} AND created_at >= :s AND created_at < :e",
        {"s": start, "e": end})
    if value == 0:
        gap = await _social_tracking_gap(end, signups=True)
        if gap:
            return None, gap
    return value, reason


async def _social_visits(start: dt.datetime, end: dt.datetime) -> Reading:
    value, reason = await _db_scalar(
        "SELECT COUNT(DISTINCT session_id) FROM analytics_events WHERE metadata->>'utm_medium' = 'social' "
        "AND created_at >= :s AND created_at < :e", {"s": start, "e": end})
    if value == 0:
        gap = await _social_tracking_gap(end, signups=False)
        if gap:
            return None, gap
    return value, reason


async def _paid_subscriptions(start: dt.datetime, end: dt.datetime) -> Reading:
    # New paying Stripe subscriptions on a recurring plan (same rule as Sales).
    from app import pricing

    codes = pricing.recurring_codes()
    placeholders = ", ".join(f":t{i}" for i in range(len(codes)))
    return await _db_scalar(
        "SELECT COUNT(*) FROM user_subscriptions WHERE status = :st AND LOWER(provider) = :prov "
        f"AND tier IN ({placeholders}) "
        "AND COALESCE(subscription_started_at, created_at) >= :s AND COALESCE(subscription_started_at, created_at) < :e",
        {"s": start, "e": end, "st": pricing.PAID_STATUS, "prov": pricing.PAID_PROVIDER,
         **{f"t{i}": t for i, t in enumerate(codes)}})


async def _mrr(start: dt.datetime, end: dt.datetime) -> Reading:
    try:
        from sqlalchemy import text as sa_text

        from app import pricing
        from app.models.database import AsyncSessionLocal

        # Same definition as the Sales page's MRR card: paying Stripe subscriptions × plan price.
        async with AsyncSessionLocal() as db:
            rows = (await db.execute(sa_text(
                "SELECT tier, COUNT(*) AS n FROM user_subscriptions "
                "WHERE status = :st AND LOWER(provider) = :prov GROUP BY tier"
            ), {"st": pricing.PAID_STATUS, "prov": pricing.PAID_PROVIDER})).fetchall()
        return round(float(sum(r.n * pricing.monthly_price(r.tier) for r in rows)), 2), ""
    except Exception as exc:
        logger.warning("orchestrator MRR query failed: %s", exc)
        return None, f"Pretzel.io database unavailable ({type(exc).__name__})"


async def _knot(field: str) -> Reading:
    from app.knot import knot_get

    data, reason = await knot_get("/api/admin/metrics")
    if data is None:
        return None, reason
    value = data.get(field)
    if not isinstance(value, (int, float)):
        return None, f"PretzelKnot metrics have no {field}"
    return float(value), ""


async def _knot_contractors(start: dt.datetime, end: dt.datetime) -> Reading:
    return await _knot("total_contractors")


async def _knot_active_listings(start: dt.datetime, end: dt.datetime) -> Reading:
    return await _knot("active_listings")


async def _sales_replies(start: dt.datetime, end: dt.datetime) -> Reading:
    from app.agents import sales_ops

    n = sum(1 for l in store.LEADS.values()
            if (ts := sales_ops._parse_ts(l.get("repliedAt"))) and start <= ts < end)
    return float(n), ""


# Tests replace entries here instead of standing up a database.
COLLECTORS: Dict[str, Collector] = {
    "sales_replies": _sales_replies,
    "signups": _signups,
    "social_signups": _social_signups,
    "social_visits": _social_visits,
    "paid_subscriptions": _paid_subscriptions,
    "mrr": _mrr,
    "knot_contractors": _knot_contractors,
    "knot_active_listings": _knot_active_listings,
}


async def measure(metric: str, month: str) -> Reading:
    start, end = month_bounds(month)
    return await COLLECTORS[metric](start, end)


async def topic_performance(days: int = 30) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    """Visits and signups per autopilot topic, joining UTM attribution to each post's brief."""
    try:
        from sqlalchemy import text as sa_text

        from app.models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            rows = (await db.execute(sa_text("""
                SELECT metadata->>'utm_content' AS post_id,
                       COUNT(DISTINCT session_id) AS visits,
                       COUNT(*) FILTER (WHERE event_name IN ('signup', 'sign_up', 'user_signed_up')) AS signups
                FROM analytics_events
                WHERE metadata->>'utm_medium' = 'social'
                  AND created_at >= now() - make_interval(days => :days)
                GROUP BY 1
            """), {"days": days})).fetchall()
    except Exception as exc:
        return None, f"attribution unavailable ({type(exc).__name__})"
    return aggregate_topics([{"postId": r.post_id, "visits": r.visits, "signups": r.signups} for r in rows]), ""


def aggregate_topics(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    briefs = {p["id"]: (p.get("brief") or "").strip() for p in store.POSTS if p.get("origin") == "autopilot"}
    by_topic: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        topic = briefs.get(r.get("postId") or "")
        if not topic:
            continue
        t = by_topic.setdefault(topic, {"topic": topic, "visits": 0, "signups": 0, "posts": 0})
        t["visits"] += int(r.get("visits") or 0)
        t["signups"] += int(r.get("signups") or 0)
        t["posts"] += 1
    return sorted(by_topic.values(), key=lambda t: (-t["signups"], -t["visits"], t["topic"]))


# ════════════════════════════════════════════════════════════
# GOAL + PACE
# ════════════════════════════════════════════════════════════

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def current_month(at: Optional[dt.datetime] = None) -> str:
    at = at or store.now()
    return f"{at.year:04d}-{at.month:02d}"


def month_bounds(month: str) -> Tuple[dt.datetime, dt.datetime]:
    year, mon = (int(x) for x in month.split("-"))
    start = dt.datetime(year, mon, 1, tzinfo=dt.timezone.utc)
    days = calendar.monthrange(year, mon)[1]
    return start, start + dt.timedelta(days=days)


class GoalIn(BaseModel):
    """What the operator sets. Everything else on a goal is derived."""
    model_config = {"extra": "forbid"}

    metric: MetricKey
    target: float = Field(..., gt=0, le=10_000_000)
    month: Optional[str] = None          # "YYYY-MM"; default: the current month
    autoApply: bool = False
    repeat: bool = True                  # roll the same target into next month
    minPostsPerWeek: int = Field(3, ge=1, le=42)
    maxPostsPerWeek: int = Field(14, ge=1, le=42)
    runHourUtc: int = Field(13, ge=0, le=23)
    maxDailyEmails: int = Field(50, ge=1, le=200)   # ceiling the orchestrator may raise the outreach cap to
    notes: str = Field("", max_length=1000)

    @field_validator("month")
    @classmethod
    def _month(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and not MONTH_RE.match(v):
            raise ValueError("month must look like 2026-12")
        return v

    @model_validator(mode="after")
    def _bounds(self) -> "GoalIn":
        if self.minPostsPerWeek > self.maxPostsPerWeek:
            raise ValueError("minPostsPerWeek must not exceed maxPostsPerWeek")
        return self


def compute_pace(goal: Dict[str, Any], value: Optional[float], at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """Where the goal stands right now. Pure: no I/O, so it is easy to test."""
    at = at or store.now()
    metric = METRICS[goal["metric"]]
    start, end = month_bounds(goal["month"])
    total_days = (end - start).days
    elapsed = min(1.0, max(0.0, (at - start).total_seconds() / (end - start).total_seconds()))
    days_left = max(0.0, (end - at).total_seconds() / 86400)

    out: Dict[str, Any] = {
        "metric": metric.key, "label": metric.label, "unit": metric.unit, "kind": metric.kind,
        "month": goal["month"], "target": goal["target"], "elapsedFraction": round(elapsed, 4),
        "daysInMonth": total_days, "daysLeft": round(days_left, 1),
        "value": value, "progress": None, "goalAmount": None, "expected": None, "projected": None,
        "neededPerDay": None, "percentComplete": None, "status": "unknown",
    }
    if value is None:
        return out

    if metric.kind == "level":
        baseline = goal.get("baseline")
        if baseline is None:
            out["status"] = "unknown"
            return out
        progress = value - baseline
        goal_amount = goal["target"] - baseline
        out["baseline"] = baseline
    else:
        progress, goal_amount = value, goal["target"]

    out.update(progress=round(progress, 2), goalAmount=round(goal_amount, 2))
    if goal_amount <= 0 or progress >= goal_amount:
        out.update(status="achieved", percentComplete=100.0, neededPerDay=0.0,
                   expected=round(max(goal_amount, 0) * elapsed, 2))
        if elapsed > 0:
            out["projected"] = round(progress / elapsed, 2)
        return out

    expected = goal_amount * elapsed
    out["expected"] = round(expected, 2)
    out["percentComplete"] = round(100 * progress / goal_amount, 1)
    out["neededPerDay"] = round((goal_amount - progress) / days_left, 2) if days_left > 0 else None
    if elapsed >= 1.0:
        out["status"] = "missed"
        out["projected"] = round(progress, 2)
        return out
    out["projected"] = round(progress / elapsed, 2) if elapsed > 0 else None
    if elapsed < EARLY_FRACTION:
        out["status"] = "early"
        return out
    ratio = progress / expected if expected > 0 else 1.0
    out["paceRatio"] = round(ratio, 3)
    out["status"] = ("ahead" if ratio >= 1.05 else "on_track" if ratio >= 0.85
                     else "behind" if ratio >= 0.6 else "at_risk")
    return out


# ════════════════════════════════════════════════════════════
# STATE (persisted)
# ════════════════════════════════════════════════════════════

STATE: Dict[str, Any] = {"goal": None, "plans": [], "history": [], "lastRunAt": None,
                         "lastCadenceChangeAt": None, "lastOutreachChangeAt": None, "loop": False,
                         "checkins": [], "checkinTimezone": None}
_lock = threading.Lock()


def _path() -> Optional[Path]:
    explicit = os.getenv("ORCHESTRATOR_STATE_PATH", "").strip()
    if explicit:
        return Path(explicit)
    cfg = os.getenv("AGENT_CONFIG_PATH", "").strip()
    return Path(cfg).parent / "orchestrator-state.json" if cfg else None


def persistent() -> bool:
    return _path() is not None


def save() -> None:
    path = _path()
    if path is None:
        return
    with _lock:
        STATE["plans"] = STATE["plans"][:MAX_PLANS]
        STATE["history"] = STATE["history"][:MAX_HISTORY]
        payload = {"version": 1, **{k: v for k, v in STATE.items() if k != "loop"}}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, default=str))
            tmp.replace(path)
        except OSError as exc:
            logger.error("Could not persist orchestrator state to %s: %s", path, exc)


def restore() -> None:
    path = _path()
    if path is None or not path.exists():
        return
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        logger.warning("Ignoring unreadable orchestrator state at %s: %s", path, exc)
        return
    for key in ("goal", "plans", "history", "lastRunAt", "lastCadenceChangeAt", "lastOutreachChangeAt",
                "checkins", "checkinTimezone"):
        if key in raw:
            STATE[key] = raw[key]
    logger.info("Loaded orchestrator state from %s", path)


def reset_state() -> None:
    """For tests."""
    STATE.update(goal=None, plans=[], history=[], lastRunAt=None, lastCadenceChangeAt=None,
                 lastOutreachChangeAt=None, checkins=[], checkinTimezone=None)


def _parse_ts(value: Any) -> Optional[dt.datetime]:
    if not value:
        return None
    try:
        ts = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


# ════════════════════════════════════════════════════════════
# GOAL MANAGEMENT
# ════════════════════════════════════════════════════════════

async def _capture_baseline(goal: Dict[str, Any]) -> None:
    """Level metrics measure growth from where the month started; record that point."""
    if METRICS[goal["metric"]].kind != "level" or goal.get("baseline") is not None:
        return
    value, reason = await measure(goal["metric"], goal["month"])
    if value is not None:
        goal["baseline"] = value
        goal["baselineAt"] = store.now().isoformat()
        goal.pop("baselineReason", None)
    else:
        goal["baselineReason"] = reason


async def set_goal(data: GoalIn) -> Dict[str, Any]:
    month = data.month or current_month()
    old = STATE.get("goal")
    goal = {**data.model_dump(), "month": month,
            "createdAt": (old or {}).get("createdAt") or store.now().isoformat(),
            "updatedAt": store.now().isoformat()}
    # Keep the baseline when only the target or policy changed, so editing a goal
    # mid-month doesn't reset "progress so far" to zero.
    if old and old.get("metric") == goal["metric"] and old.get("month") == month and old.get("baseline") is not None:
        goal["baseline"], goal["baselineAt"] = old["baseline"], old.get("baselineAt")
    else:
        goal["createdAt"] = store.now().isoformat()
    await _capture_baseline(goal)
    STATE["goal"] = goal
    metric = METRICS[goal["metric"]]
    store.log_activity(AGENT_ID, "Set monthly goal", f"{_fmt(goal['target'], metric.unit)} {metric.label} in {month}",
                       "Goal", "violet")
    save()
    return goal


def clear_goal() -> None:
    goal = STATE.get("goal")
    STATE["goal"] = None
    if goal:
        store.log_activity(AGENT_ID, "Cleared monthly goal", METRICS[goal["metric"]].label, "Paused", "slate")
    save()


async def roll_month(at: Optional[dt.datetime] = None) -> Optional[Dict[str, Any]]:
    """At a month boundary: file the finished month in history; repeat the goal if asked."""
    goal = STATE.get("goal")
    month = current_month(at)
    if not goal or goal["month"] >= month:
        return None
    value, reason = await measure(goal["metric"], goal["month"])
    end = month_bounds(goal["month"])[1]
    final = compute_pace(goal, value, at=end)
    record = {"month": goal["month"], "metric": goal["metric"], "target": goal["target"],
              "value": value, "progress": final.get("progress"), "goalAmount": final.get("goalAmount"),
              "status": "achieved" if final["status"] == "achieved" else ("unknown" if value is None else "missed"),
              "reason": reason or None, "closedAt": store.now().isoformat()}
    STATE["history"].insert(0, record)
    label = METRICS[goal["metric"]].label
    store.log_activity(AGENT_ID, f"Closed {goal['month']}",
                       f"{label}: {record['progress']} of {record['goalAmount']} ({record['status']})",
                       record["status"].capitalize(), "emerald" if record["status"] == "achieved" else "amber")
    if goal.get("repeat"):
        nxt = {k: v for k, v in goal.items() if k not in ("baseline", "baselineAt", "baselineReason")}
        nxt.update(month=month, createdAt=store.now().isoformat(), updatedAt=store.now().isoformat())
        await _capture_baseline(nxt)
        STATE["goal"] = nxt
    else:
        STATE["goal"] = None
    save()
    return record


# ════════════════════════════════════════════════════════════
# PLANNING
# ════════════════════════════════════════════════════════════

AUTO_APPLICABLE = {"set_cadence", "reorder_topics", "set_outreach_cap", "draft_campaign_posts"}
OUTREACH_COOLDOWN_DAYS = 7


def _new_id(prefix: str) -> str:
    # Not store.new_id: that counter restarts with the process, and plans outlive it on the volume.
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _action(kind: str, description: str, change: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {"id": _new_id("oa"), "type": kind, "description": description, "change": change or {},
            "autoApplicable": kind in AUTO_APPLICABLE, "status": "todo" if kind == "operator_task" else "proposed"}


def cadence_target(status: str, current: int, lo: int, hi: int) -> int:
    """Posts per week the autopilot should run at, given pace. Moves one notch at a time."""
    if status == "at_risk":
        wanted = max(current + 2, math.ceil(current * 1.5))
    elif status == "behind":
        wanted = max(current + 1, math.ceil(current * 1.25))
    else:
        wanted = current
    return int(min(hi, max(lo, wanted)))


def outreach_cap_target(status: str, current: int, hi: int) -> int:
    """Daily cold-email cap, given pace. Ramps (deliverability): at most +50% a week, never past hi."""
    if status == "at_risk":
        wanted = math.ceil(current * 1.5)
    elif status == "behind":
        wanted = math.ceil(current * 1.25)
    else:
        wanted = current
    return int(max(current, min(hi, wanted)))  # never lowers a cap someone set above the ceiling


def plan_actions(goal: Dict[str, Any], pace: Dict[str, Any], topics: Optional[List[Dict[str, Any]]],
                 at: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    """Deterministic levers. The LLM only adds topic ideas and the written brief on top.

    The orchestrator carries the number: while the goal isn't hit, every engine that can
    move it should be running, and when pace slips it pushes volume on all of them.
    """
    from app.agents import sales_ops

    at = at or store.now()
    metric = METRICS[goal["metric"]]
    cfg = config_store.get("social")
    ap = cfg.autopilot
    lead_cfg = config_store.get("leadgen")
    out_cfg = lead_cfg.outreach
    actions: List[Dict[str, Any]] = []
    status = pace["status"]
    behind = status in ("behind", "at_risk")
    open_goal = status not in ("achieved", "unknown", "missed")

    if status in ("unknown",):
        return actions  # never steer on a number we couldn't read

    # ── Social engine ──────────────────────────────────────
    if metric.social_lever and open_goal:
        if not (cfg.enabled and ap.enabled):
            actions.append(_action(
                "enable_autopilot",
                "Turn on the social autopilot: every day it's off is reach we don't get back. "
                f"Posts still follow your publish mode ({cfg.publishMode}).",
                {"autopilot.enabled": True}))
        active = [c for c in store.CAMPAIGNS if c.get("status") == "active"]
        # In auto mode with the autopilot on, the autopilot feeds active campaigns itself (within
        # the weekly cadence) and schedules them. Drafts made here would sit in the approval
        # queue that nobody reads in auto mode, so they're only proposed while a human approves.
        autopilot_feeds = cfg.enabled and ap.enabled and cfg.publishMode == "auto"
        for camp in ([] if autopilot_feeds else active):
            queued = sum(1 for p in store.POSTS if p.get("campaignId") == camp["id"]
                         and p.get("status") in ("draft", "needs_review", "scheduled"))
            if queued < 2:
                actions.append(_action(
                    "draft_campaign_posts",
                    f"Campaign \"{_clip(camp['name'], 60)}\" has {queued} post(s) in the pipe: draft 3 more now "
                    "so it never goes quiet.", {"campaignId": camp["id"], "count": 3}))
        if not active and behind:
            actions.append(_action(
                "operator_task",
                "No active campaign. Launch one this week (Social → Campaigns) aimed squarely at this goal's "
                "audience, with 4-6 angles; I'll keep it fed with drafts."))
    if metric.social_lever and behind:
        last = _parse_ts(STATE.get("lastCadenceChangeAt"))
        cooling = last is not None and at - last < dt.timedelta(days=CADENCE_COOLDOWN_DAYS)
        target = cadence_target(status, ap.postsPerWeek, goal["minPostsPerWeek"], goal["maxPostsPerWeek"])
        if target > ap.postsPerWeek and not cooling:
            actions.append(_action(
                "set_cadence",
                f"Raise autopilot cadence from {ap.postsPerWeek} to {target} posts/week "
                f"(pace is {status.replace('_', ' ')}: {_fmt(pace['progress'], metric.unit)} so far, "
                f"{_fmt(pace['expected'], metric.unit)} expected by today).",
                {"autopilot.postsPerWeek": {"from": ap.postsPerWeek, "to": target}}))
        elif target <= ap.postsPerWeek and ap.postsPerWeek >= goal["maxPostsPerWeek"]:
            actions.append(_action(
                "operator_task",
                f"Cadence is already at your ceiling ({goal['maxPostsPerWeek']}/week). Raise maxPostsPerWeek, "
                "or lean harder on outreach and partners."))

    from app.agents import learning

    # With learning choosing (or a pin in force), the rotation order no longer decides anything.
    topic_learning = learning.enabled() and not learning.settings("social_topic").get("paused")
    if metric.social_lever and topics and not topic_learning:
        winners = [t["topic"] for t in topics if t["visits"] > 0 or t["signups"] > 0]
        current_topics = list(ap.topics)
        ranked = [t for t in winners if t in current_topics]
        reordered = ranked + [t for t in current_topics if t not in ranked]
        if ranked and reordered != current_topics:
            best = topics[0]
            actions.append(_action(
                "reorder_topics",
                f"Lead with what converts: \"{_clip(best['topic'], 80)}\" brought {best['signups']} signup(s) and "
                f"{best['visits']} visit(s) in 30 days. Move proven topics to the front of the rotation.",
                {"autopilot.topics": reordered}))

    # ── Outbound sales engine ──────────────────────────────
    if metric.outreach_lever and open_goal:
        if not (lead_cfg.enabled and out_cfg.enabled):
            actions.append(_action(
                "enable_outreach",
                "Turn on cold email: the sequences draft, send within the daily cap and follow up on their own. "
                f"Mode stays {out_cfg.sendMode} (every first email waits for approval in approval mode).",
                {"outreach.enabled": True}))
        fresh = [l for l in store.LEADS.values() if (l.get("sequence") or {}).get("touch", 0) == 0
                 and not l.get("unsubscribed") and l.get("email")]
        if len(fresh) < out_cfg.dailyCap * 3:
            actions.append(_action(
                "operator_task",
                f"The pipeline is thin: {len(fresh)} uncontacted prospect(s), {out_cfg.dailyCap * 3} needed for "
                "3 days of sends. Import a list (Leads → Import: a trade association directory, an Apollo export, "
                "local GC/remodeler lists), or pull Pretzel.io free-plan users as upgrade prospects."))
        drafts = sum(1 for m in sales_ops.MESSAGES if m["status"] == "draft")
        if drafts >= 5 and out_cfg.sendMode == "approval":
            actions.append(_action(
                "operator_task",
                f"{drafts} cold emails are waiting for your approval (Leads → Outreach). Unsent email books no "
                "meetings: approve them today, or switch to auto mode once you trust the drafts."))
    from app.agents import deliverability

    if lead_cfg.enabled and out_cfg.enabled and sales_ops.STATE.get("breaker"):
        actions.append(_action(
            "operator_task",
            f"Cold email is paused: {sales_ops.STATE['breaker'].get('reason')}. Fix the cause (clean the list, "
            "tighten targeting or the copy), then reset sending in Leads → Outreach."))
    if metric.outreach_lever and behind and lead_cfg.enabled and out_cfg.enabled:
        last = _parse_ts(STATE.get("lastOutreachChangeAt"))
        cooling = last is not None and at - last < dt.timedelta(days=OUTREACH_COOLDOWN_DAYS)
        target = outreach_cap_target(status, out_cfg.dailyCap, goal.get("maxDailyEmails", 50))
        # Volume follows mailbox health, never just the goal: a burned domain ends the pipeline.
        if target > out_cfg.dailyCap and not cooling and deliverability.cap_raise_blocker(at) is None:
            actions.append(_action(
                "set_outreach_cap",
                f"Raise the cold-email cap from {out_cfg.dailyCap} to {target}/day. Pace is "
                f"{status.replace('_', ' ')}; the ramp stays within +50% a week so the mailbox keeps its reputation.",
                {"outreach.dailyCap": {"from": out_cfg.dailyCap, "to": target}}))

    # ── What the learning loop found ───────────────────────
    if learning.enabled() and metric.social_lever and open_goal:
        try:
            actions += _learning_actions(at)
        except Exception:  # noqa: BLE001 - a bonus: the rest of the plan must still go out
            logger.exception("learning actions failed")

    # ── Channels that have earned auto mode ────────────────
    from app.agents import autonomy

    ready = autonomy.readiness(at)["channels"]
    if ready["social"]["ready"] and cfg.publishMode == "approval" and metric.social_lever:
        actions.append(_action("operator_task", "Social: " + ready["social"]["recommendation"]
                               + " (Settings → Social → Publish mode)."))
    if ready["outreach_first"]["ready"] and ready["outreach_followup"]["ready"] and out_cfg.sendMode == "approval" \
            and metric.outreach_lever and out_cfg.enabled:
        actions.append(_action("operator_task", "Cold email: " + ready["outreach_first"]["recommendation"]
                               + " (Settings → Lead Gen → Cold email → Send mode)."))

    # ── Conversations already waiting ──────────────────────
    open_mentions = sum(1 for i in store.ENGAGEMENT if i.get("status") in ("new", "drafted"))
    if open_mentions:
        actions.append(_action(
            "operator_task",
            f"{open_mentions} X mention(s) or LinkedIn comment(s) are waiting for a reply (Social → Engagement). "
            "People who talk to us first are the cheapest customers we'll ever get: drafts are ready, reply today."))
    replied = [l for l in store.LEADS.values() if l.get("stage") == "responded"]
    if replied:
        actions.append(_action(
            "operator_task",
            f"{len(replied)} prospect(s) replied and are waiting on us: answer within the hour and book the call. "
            "Speed to reply is the single biggest driver of conversion."))

    if behind and metric.key in ("paid_subscriptions", "mrr"):
        actions.append(_action(
            "operator_task",
            "Revenue moves with conversion, not just reach: import free-plan users as upgrade prospects "
            "(Leads → Import → Pretzel.io users) and personally email every trial that hasn't upgraded."))
    if behind and metric.key.startswith("knot_"):
        actions.append(_action(
            "operator_task",
            "Directory growth: invite unclaimed imported contractors to claim their listing "
            "(claimed listings count as new contractors)."))
    return actions


def _learning_actions(at: dt.datetime) -> List[Dict[str, Any]]:
    """Operator tasks from the learning report. It never changes a setting itself: topics are the
    operator's words, and the objective is a judgment call about what the posts are for."""
    from app.agents import learning

    out: List[Dict[str, Any]] = []
    rep = {e["name"]: e for e in learning.report(at)["experiments"]}
    uses_visits = any(e["objective"] == "visits" for e in rep.values())
    if learning.STATE.get("trackingGap") and uses_visits:  # only matters while something learns from visits
        out.append(_action("operator_task", "The learning loop can't see visits from posts: "
                           f"{learning.STATE['trackingGap']}. Until that's fixed, it learns nothing from links."))
    has_x = any(((p.get("outcome") or {}).get("x") or {}).get("final") for p in store.POSTS)
    since = at - dt.timedelta(days=learning.LOOKBACK_DAYS)
    finished = [p for p in store.POSTS if p.get("origin") == "autopilot" and p.get("status") == "published"
                and (w := learning.window(p)) and since <= w[0] and w[1] <= at]
    linked = sum(1 for p in finished if p.get("trackedLinks"))
    if has_x and len(finished) >= learning.MIN_N["count"] and linked < 0.3 * len(finished):
        # Posts with no link count as 0 visits, so a visits objective mostly measures "carried a link".
        for name in ("social_hook", "social_topic"):
            e = rep.get(name)
            if e and e["objective"] == "visits" and e["status"] not in ("paused", "pinned", "off"):
                out.append(_action(
                    "operator_task",
                    f"{e['label']}: only {linked} of {len(finished)} finished posts carried a link to our site, so "
                    "visits mostly measure which posts had a link. X engagement is being measured: switch this "
                    "experiment's objective to X engagement (Orchestrator → What's working)."))
    topics = rep.get("social_topic")
    if topics and topics["status"] == "winner":
        lead = next(a for a in topics["arms"] if a["arm"] == topics["leader"])
        for a in topics["arms"]:
            if a["arm"] != lead["arm"] and a["n"] >= learning.MIN_N["count"] and a["pBest"] < 0.02:
                out.append(_action(
                    "operator_task",
                    f"Topic \"{_clip(a['arm'], 70)}\" trails: {a['observedMean']:g} per post over {a['n']} posts vs "
                    f"{lead['observedMean']:g} for \"{_clip(lead['arm'], 50)}\". Consider replacing it with a new angle "
                    "(Settings → Social → Topics); the learner already posts it less."))
    return out


# ════════════════════════════════════════════════════════════
# DID IT WORK? (before/after on the goal metric, 7 days each side)
# ════════════════════════════════════════════════════════════

FOLLOW_UP_DAYS = 7
FOLLOW_UP_KINDS = {"set_cadence", "reorder_topics", "add_topics", "set_outreach_cap", "enable_autopilot",
                   "enable_outreach"}


async def follow_up_actions(at: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    """Measure the goal metric in the week before and the week after each applied lever action.

    It's a before/after, not an experiment: other changes in the same weeks move the number too.
    The brief and the dashboard say so; nothing is automated on it.
    """
    at = at or store.now()
    done = []
    for plan in STATE["plans"]:
        for a in plan["actions"]:
            fu = a.get("followUp")
            if not fu or fu.get("measuredAt") or a.get("status") != "applied":
                continue
            due = _parse_ts(fu.get("dueAt"))
            applied = _parse_ts(a.get("appliedAt"))
            if due is None or applied is None or at < due:
                continue
            metric = METRICS.get(fu.get("metric") or "")
            if metric is None or metric.kind != "flow":
                fu.update(measuredAt=at.isoformat(), note="Running-total metric: compare months in the history.")
                continue
            span = dt.timedelta(days=FOLLOW_UP_DAYS)
            before, why_b = await COLLECTORS[metric.key](applied - span, applied)
            after, why_a = await COLLECTORS[metric.key](applied, applied + span)
            if before is None or after is None:
                if at - due > span:  # a week of retries: give up rather than nag forever
                    fu.update(measuredAt=at.isoformat(), note=f"Couldn't measure: {why_b or why_a}")
                continue
            others = sum(1 for p in STATE["plans"] for b in p["actions"] if b is not a and b.get("status") == "applied"
                         and (t := _parse_ts(b.get("appliedAt"))) and abs(t - applied) < span)
            fu.update(before=before, after=after, measuredAt=at.isoformat(),
                      change=round((after - before) / before, 3) if before else None,
                      note="Before/after, not proof" + (f": {others} other change(s) landed the same fortnight"
                                                        if others else ""))
            done.append({"action": a["description"][:120], **fu})
    if done:
        save()
    return done


def recent_follow_ups(limit: int = 5) -> List[Dict[str, Any]]:
    out = []
    for plan in STATE["plans"]:
        for a in plan["actions"]:
            fu = a.get("followUp") or {}
            if fu.get("measuredAt") and fu.get("before") is not None:
                out.append({"action": a["description"][:160], "appliedAt": a.get("appliedAt"),
                            "metric": fu.get("metric"), "weekBefore": fu["before"], "weekAfter": fu["after"],
                            "note": fu.get("note")})
    return out[:limit]


BRIEF_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "risks": {"type": "array", "items": {"type": "string"}},
        "topicIdeas": {"type": "array", "items": {"type": "string"}},
        "operatorActions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "risks", "topicIdeas", "operatorActions"],
    "additionalProperties": False,
}

ORCHESTRATOR_SYSTEM = (
    "You are the growth orchestrator for Project Pretzel (Pretzel.io: construction project coordination) and "
    "PretzelKnot (contractor directory), and you own the monthly number. You are relentless about hitting it: "
    "you think in pipeline math (posts → visits → signups; emails → replies → calls → customers), you notice "
    "the moment pace slips, and every brief ends with the moves that close the gap this week. You push every "
    "engine that works: social posting and campaigns, replying to everyone who engages, cold email sequences, "
    "upgrade outreach to free users, partnerships and anything else a scrappy founder would try. "
    "You hold two lines that protect the number itself: never invent a figure (use only the numbers given), "
    "and never propose spam, fake reviews, bought followers or anything that breaks platform rules or "
    "anti-spam law, because a banned account or a blacklisted domain kills the pipeline. "
    "You get the goal, today's pace, what converted, the state of each engine, and the actions the "
    "deterministic planner already chose. Write the daily brief for the founder: direct, specific, urgent "
    "when it should be, no fluff. summary: where we stand and the gap in plain numbers, then what wins this week. "
    "topicIdeas: up to 3 new post topics aimed at the goal's audience, different from the existing ones. "
    "operatorActions: up to 3 concrete things only a person can do this week, each with a number attached "
    "where possible (e.g. 'Book 5 calls from the 12 replies'). risks: up to 3. "
    "whatWorks is the learning loop's evidence on post openings, topics and cold-email openings (results, "
    "averages, chance each option is best): lean on what's proven, say plainly when it's still too early, and "
    "aim topicIdeas at what's winning. pastActionResults compares the goal metric in the week before and after "
    "earlier changes; it's correlation, so never claim a change caused a result."
)


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


def _fmt(v: Optional[float], unit: str) -> str:
    if v is None:
        return "?"
    return f"${v:,.0f}" if unit == "usd" else f"{v:,.0f}" if float(v).is_integer() else f"{v:,.1f}"


def template_brief(goal: Dict[str, Any], pace: Dict[str, Any], reason: str) -> Dict[str, Any]:
    metric = METRICS[goal["metric"]]
    status = pace["status"]
    if status == "unknown":
        summary = f"Couldn't measure {metric.label} today: {reason or 'no baseline yet'}. No changes made."
    elif status == "achieved":
        summary = f"Goal reached: {_fmt(pace['progress'], metric.unit)} of {_fmt(pace['goalAmount'], metric.unit)} {metric.label}."
    else:
        summary = (f"{metric.label}: {_fmt(pace['progress'], metric.unit)} of {_fmt(pace['goalAmount'], metric.unit)} "
                   f"({pace['percentComplete']}%), with {pace['daysLeft']:.0f} days left. "
                   f"Status: {status.replace('_', ' ')}.")
        if pace.get("projected") is not None and status not in ("early",):
            summary += f" At this rate the month ends near {_fmt(pace['projected'], metric.unit)}."
        if pace.get("neededPerDay"):
            summary += f" Needed from here: {_fmt(pace['neededPerDay'], metric.unit)}/day."
    return {"summary": summary, "risks": [], "topicIdeas": [], "operatorActions": []}


def _outreach_snapshot() -> Dict[str, Any]:
    from app.agents import sales_ops

    st = sales_ops.status()
    return {k: st.get(k) for k in ("enabled", "sendMode", "dailyCap", "sentToday", "sentThisMonth",
                                  "repliesThisMonth", "replyRate", "stages", "leads", "blockers", "health")}


def _what_works() -> List[Dict[str, Any]]:
    from app.agents import learning

    if not learning.enabled():
        return []
    try:
        return learning.summary_for_brief()
    except Exception:  # noqa: BLE001 - the brief goes out without it
        logger.exception("learning summary failed")
        return []


async def write_brief(goal: Dict[str, Any], pace: Dict[str, Any], topics: Optional[List[Dict[str, Any]]],
                      actions: List[Dict[str, Any]], reason: str) -> Tuple[Dict[str, Any], str, Optional[str]]:
    """(brief, source, error). Falls back to a template brief if Claude is unavailable or fails."""
    fallback = template_brief(goal, pace, reason)
    llm = get_llm()
    if not llm.available or pace["status"] == "unknown":
        return fallback, "template", None if pace["status"] == "unknown" else llm.status().get("reason")
    cfg = config_store.get("social")
    prompt = json.dumps({
        "goal": {k: goal.get(k) for k in ("metric", "target", "month", "notes")},
        "metricDefinition": METRICS[goal["metric"]].source,
        "pace": pace,
        "plannedActions": [a["description"] for a in actions],
        "topicPerformanceLast30Days": (topics or [])[:10],
        "existingTopics": cfg.autopilot.topics,
        "autopilot": {"enabled": cfg.enabled and cfg.autopilot.enabled,
                      "postsPerWeek": cfg.autopilot.postsPerWeek, "publishMode": cfg.publishMode},
        "campaigns": [{"name": c["name"], "status": c.get("status"), "goal": c.get("goal")}
                      for c in store.CAMPAIGNS[:10]],
        "outreach": _outreach_snapshot(),
        "openMentions": sum(1 for i in store.ENGAGEMENT if i.get("status") in ("new", "drafted")),
        "whatWorks": _what_works(),
        "pastActionResults": recent_follow_ups(),
    }, default=str)
    try:
        result = await llm.generate(system=ORCHESTRATOR_SYSTEM, prompt=prompt, max_tokens=1500,
                                    effort="low", json_schema=BRIEF_SCHEMA, purpose="orchestrator.brief")
    except AgentRuntimeError as exc:
        return fallback, "template", str(exc)
    data = result.data or {}
    brief = {
        "summary": str(data.get("summary") or fallback["summary"])[:1500],
        "risks": [str(x)[:300] for x in data.get("risks", [])][:3],
        "topicIdeas": [str(x).strip()[:300] for x in data.get("topicIdeas", []) if str(x).strip()][:3],
        "operatorActions": [str(x)[:300] for x in data.get("operatorActions", [])][:3],
    }
    return brief, "claude", None


# ════════════════════════════════════════════════════════════
# APPLYING ACTIONS
# ════════════════════════════════════════════════════════════

def find_action(plan_id: str, action_id: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    plan = next((p for p in STATE["plans"] if p["id"] == plan_id), None)
    if plan is None:
        raise KeyError(plan_id)
    action = next((a for a in plan["actions"] if a["id"] == action_id), None)
    if action is None:
        raise KeyError(action_id)
    return plan, action


def apply_action(action: Dict[str, Any], *, by: str) -> Dict[str, Any]:
    """Make the change an action describes. Raises AgentRuntimeError if it can't."""
    if action["status"] == "applied":
        return action
    if action["type"] == "operator_task":
        raise AgentRuntimeError("Operator tasks are done by a person; mark them done instead", 409)

    from app.agents import social_ops

    cfg = config_store.get("social")
    change = action["change"]
    try:
        if action["type"] == "set_cadence":
            config_store.update("social", {"autopilot": {"postsPerWeek": int(change["autopilot.postsPerWeek"]["to"])}})
            STATE["lastCadenceChangeAt"] = store.now().isoformat()
        elif action["type"] == "reorder_topics":
            config_store.update("social", {"autopilot": {"topics": list(change["autopilot.topics"])}})
            social_ops.AUTOPILOT_STATE["topicIndex"] = 0  # next post uses the best topic
            social_ops.persist()
        elif action["type"] == "add_topics":
            merged = list(cfg.autopilot.topics) + [t for t in change["autopilot.topics.add"] if t not in cfg.autopilot.topics]
            config_store.update("social", {"autopilot": {"topics": merged}})
        elif action["type"] == "set_outreach_cap":
            from app.agents import deliverability

            blocker = deliverability.cap_raise_blocker()
            if blocker:  # health can change between the plan and the click
                raise AgentRuntimeError(f"Not raising the cap: {blocker}", 409)
            config_store.update("leadgen", {"outreach": {"dailyCap": int(change["outreach.dailyCap"]["to"])}})
            STATE["lastOutreachChangeAt"] = store.now().isoformat()
        elif action["type"] == "enable_outreach":
            lead_cfg = config_store.get("leadgen")
            patch2: Dict[str, Any] = {"outreach": {"enabled": True}}
            if not lead_cfg.enabled:
                patch2["enabled"] = True
            config_store.update("leadgen", patch2)
        elif action["type"] == "draft_campaign_posts":
            # Drafting is async; schedule it and report applied (the drafts land in the approval queue).
            from app.agents import campaigns as campaigns_mod

            campaigns_mod.get(change["campaignId"])  # KeyError → failed if the campaign is gone
            _spawn(campaigns_mod.generate(change["campaignId"], int(change.get("count", 3))))
        elif action["type"] == "enable_autopilot":
            patch: Dict[str, Any] = {"autopilot": {"enabled": True}}
            if not cfg.enabled:
                patch["enabled"] = True
            config_store.update("social", patch)
        else:
            raise AgentRuntimeError(f"Unknown action type {action['type']}", 400)
    except (ValueError, KeyError, TypeError) as exc:  # pydantic ValidationError is a ValueError
        action.update(status="failed", error=str(exc)[:300])
        save()
        raise AgentRuntimeError(f"Could not apply: {exc}", 422) from exc

    action.update(status="applied", appliedAt=store.now().isoformat(), appliedBy=by, error=None)
    goal = STATE.get("goal")
    if action["type"] in FOLLOW_UP_KINDS and goal:
        action["followUp"] = {"metric": goal["metric"],
                              "dueAt": (store.now() + dt.timedelta(days=FOLLOW_UP_DAYS)).isoformat()}
    store.log_activity(AGENT_ID, "Applied action", action["description"][:120],
                       "Auto" if by == "Orchestrator" else "Applied", "violet")
    save()
    return action


_background: set = set()


def _spawn(coro) -> None:
    """Fire-and-forget on the running loop, keeping a reference so the task isn't GC'd mid-flight."""
    try:
        task = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:  # no running loop (sync caller in tests)
        coro.close()
        return
    _background.add(task)
    task.add_done_callback(_background.discard)


def dismiss_action(action: Dict[str, Any]) -> Dict[str, Any]:
    if action["status"] == "applied":
        raise AgentRuntimeError("Already applied; change it back in Settings if needed", 409)
    action["status"] = "done" if action["type"] == "operator_task" else "dismissed"
    action["dismissedAt"] = store.now().isoformat()
    save()
    return action


# ════════════════════════════════════════════════════════════
# THE TICK
# ════════════════════════════════════════════════════════════

def _today_plan(at: dt.datetime) -> Optional[Dict[str, Any]]:
    day = at.date().isoformat()
    return next((p for p in STATE["plans"] if str(p.get("createdAt", ""))[:10] == day), None)


async def tick(force: bool = False, at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    """One daily planning step. `force` ignores the run hour and once-a-day limit ("Run now")."""
    at = at or store.now()
    STATE["lastRunAt"] = at.isoformat()
    await roll_month(at)
    from app.agents import learning

    # Outcomes and the opt-out guardrail run daily whether or not a goal is set or it's the run hour:
    # posts and emails go out (and can do harm) without one.
    refreshed = learning.refresh_due(at)
    if refreshed:
        await learning.refresh(at)
    goal = STATE.get("goal")
    if not goal:
        return {"action": "skipped", "reason": "no monthly goal set"}
    if not force:
        if at.hour < goal.get("runHourUtc", 13):
            return {"action": "skipped", "reason": f"runs daily at {goal.get('runHourUtc', 13):02d}:00 UTC"}
        if _today_plan(at):
            return {"action": "skipped", "reason": "already planned today"}

    await _capture_baseline(goal)  # level metric whose source was down when the goal was set
    if force and not refreshed and learning.enabled():
        await learning.refresh(at)  # "Run now": fresh outcomes for the plan and brief
    await follow_up_actions(at)
    value, reason = await measure(goal["metric"], goal["month"])
    pace = compute_pace(goal, value, at)
    if value is not None and pace["status"] == "unknown" and goal.get("baselineReason"):
        reason = f"no baseline yet: {goal['baselineReason']}"
    topics, topics_reason = (await topic_performance()) if METRICS[goal["metric"]].social_lever else (None, "")

    actions = plan_actions(goal, pace, topics, at)
    brief, source, llm_error = await write_brief(goal, pace, topics, actions, reason)
    if brief["topicIdeas"] and METRICS[goal["metric"]].social_lever and pace["status"] not in ("achieved", "unknown"):
        actions.append(_action("add_topics", "Add new topic ideas to the autopilot rotation: "
                               + "; ".join(f"\"{_clip(t, 70)}\"" for t in brief["topicIdeas"]),
                               {"autopilot.topics.add": brief["topicIdeas"]}))
    actions += [_action("operator_task", t) for t in brief["operatorActions"]]

    plan = {
        "id": _new_id("plan"), "createdAt": at.isoformat(), "month": goal["month"],
        "goal": {k: goal.get(k) for k in ("metric", "target", "month", "autoApply")},
        "pace": pace, "measureError": reason or None, "topics": (topics or [])[:10],
        "topicsError": topics_reason or None, "brief": brief, "source": source, "llmError": llm_error,
        "actions": actions, "forced": force,
    }
    STATE["plans"].insert(0, plan)

    if goal.get("autoApply"):
        for a in actions:
            if a["autoApplicable"] and a["status"] == "proposed":
                try:
                    apply_action(a, by="Orchestrator")
                except AgentRuntimeError as exc:
                    logger.warning("auto-apply of %s failed: %s", a["type"], exc)

    metric = METRICS[goal["metric"]]
    store.log_activity(AGENT_ID, "Daily plan",
                       f"{metric.label}: {pace['status'].replace('_', ' ')}, {len(actions)} action(s)",
                       pace["status"].replace("_", " ").title(),
                       {"ahead": "emerald", "on_track": "emerald", "achieved": "emerald", "behind": "amber",
                        "at_risk": "red"}.get(pace["status"], "slate"))
    save()
    return {"action": "planned", "planId": plan["id"], "status": pace["status"], "actions": len(actions)}


# ════════════════════════════════════════════════════════════
# STATUS
# ════════════════════════════════════════════════════════════

def metrics_catalog() -> List[Dict[str, Any]]:
    return [{"key": m.key, "label": m.label, "unit": m.unit, "kind": m.kind, "source": m.source,
             "socialLever": m.social_lever, "outreachLever": m.outreach_lever} for m in METRICS.values()]


async def status() -> Dict[str, Any]:
    goal = STATE.get("goal")
    pace, reason = None, None
    if goal:
        value, reason = await measure(goal["metric"], goal["month"])
        pace = compute_pace(goal, value)
    cfg = config_store.get("social")
    return {
        "goal": goal,
        "pace": pace,
        "measureError": reason or None,
        "latestPlan": STATE["plans"][0] if STATE["plans"] else None,
        "plans": [{"id": p["id"], "createdAt": p["createdAt"], "status": p["pace"]["status"],
                   "summary": p["brief"]["summary"][:200], "actions": len(p["actions"]),
                   "applied": sum(1 for a in p["actions"] if a["status"] == "applied")}
                  for p in STATE["plans"][:30]],
        "history": STATE["history"],
        "metrics": metrics_catalog(),
        "levers": {"autopilotEnabled": cfg.enabled and cfg.autopilot.enabled,
                   "postsPerWeek": cfg.autopilot.postsPerWeek, "publishMode": cfg.publishMode,
                   "topics": len(cfg.autopilot.topics),
                   "lastCadenceChangeAt": STATE.get("lastCadenceChangeAt"),
                   "outreach": _outreach_snapshot(),
                   "activeCampaigns": sum(1 for c in store.CAMPAIGNS if c.get("status") == "active"),
                   "openMentions": sum(1 for i in store.ENGAGEMENT if i.get("status") in ("new", "drafted"))},
        "lastRunAt": STATE.get("lastRunAt"),
        "loop": STATE.get("loop", False),
        "persistent": persistent(),
        "runtime": get_llm().status(),
    }


# ════════════════════════════════════════════════════════════
# LOOP
# ════════════════════════════════════════════════════════════

async def _loop(interval: int) -> None:
    STATE["loop"] = True
    while True:
        try:
            await tick()
        except Exception:
            logger.exception("orchestrator tick failed")
        try:
            from app.agents import checkin

            await checkin.maybe_auto()  # end-of-day check-in with every agent
        except Exception:
            logger.exception("daily check-in failed")
        try:
            from app.agents import notify

            await notify.watch()  # tell the founder about anything that needs them
        except Exception:
            logger.exception("alert watch failed")
        await asyncio.sleep(interval)


_task: Optional[asyncio.Task] = None


def start_loop() -> None:
    """Checks every ORCHESTRATOR_INTERVAL seconds (default 15 min); plans at most once a day.
    Off with ORCHESTRATOR_LOOP=false (e.g. >1 replica: call POST /orchestrator/run?force=false from cron)."""
    global _task
    if os.getenv("ORCHESTRATOR_LOOP", "true").lower() == "false" or _task is not None:
        return
    interval = max(60, int(os.getenv("ORCHESTRATOR_INTERVAL", "900")))
    _task = asyncio.get_event_loop().create_task(_loop(interval))


async def stop_loop() -> None:
    global _task
    if _task:
        _task.cancel()
        _task = None
        STATE["loop"] = False
