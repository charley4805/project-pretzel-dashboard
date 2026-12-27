"""
Daily check-in: the Growth Orchestrator asks every agent what it got done today.

    collect(day)  ──▶ one report per agent, counted from the records each agent
                      leaves behind (sent emails, published posts, replies...),
                      not from the in-memory activity feed, so a redeploy at noon
                      doesn't erase the morning
    write()       ──▶ the orchestrator's stand-up: headline, wins, gaps and the
                      next move per agent (Claude; counts-only template without it)
    run()         ──▶ both, saved in the orchestrator state (last 30 days)

"Today" is a calendar day in the operator's time zone: the dashboard sends the
browser's zone with "Check in now" and the automatic end-of-day check-in reuses
the last one it was given (UTC until then). The automatic run happens once a day
at CHECKIN_HOUR local time (default 18:00).
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.agents import store
from app.agents.llm import AgentRuntimeError, get_llm

logger = logging.getLogger(__name__)

MAX_CHECKINS = 30
AGENT_ID = "or-1"


# ════════════════════════════════════════════════════════════
# TIME WINDOW
# ════════════════════════════════════════════════════════════

def zone(name: Optional[str]) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def window(day: dt.date, tz: ZoneInfo) -> Tuple[dt.datetime, dt.datetime]:
    start = dt.datetime.combine(day, dt.time.min, tzinfo=tz).astimezone(dt.timezone.utc)
    return start, start + dt.timedelta(days=1)


def _ts(value: Any) -> Optional[dt.datetime]:
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    if not value:
        return None
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=dt.timezone.utc)


def _count(items, when: Callable[[Any], Any], start: dt.datetime, end: dt.datetime,
           where: Callable[[Any], bool] = lambda _: True) -> int:
    n = 0
    for i in items:
        t = _ts(when(i))
        if t is not None and start <= t < end and where(i):
            n += 1
    return n


def _metric(label: str, value: int, tone: str = "") -> Dict[str, Any]:
    return {"label": label, "value": value, **({"tone": tone} if tone else {})}


# Where the founder clears each blocker. Dashboard paths open the right tab; the
# check-in card renders these as buttons so a blocker is one click from its fix.
SETTINGS = "/admin/agents/settings"
FIX_CONNECTIONS = {"label": "Open Connections", "href": f"{SETTINGS}?tab=integrations"}
FIX_SOCIAL = {"label": "Social settings", "href": f"{SETTINGS}?tab=social"}
FIX_OUTREACH = {"label": "Cold email settings", "href": f"{SETTINGS}?tab=leadgen"}
FIX_IMPORT = {"label": "Import prospects", "href": "/admin/agents/leads?tab=import"}
FIX_X_CREDITS = {"label": "Top up X credits", "href": "https://console.x.com", "external": True}
FIX_PLAN = {"label": "Review today's plan", "href": "/admin/agents/orchestrator#todays-plan"}
FIX_GOAL = {"label": "Set a goal", "href": "/admin/agents/orchestrator"}


def _add_fix(fixes: List[Dict[str, Any]], fix: Dict[str, Any]) -> None:
    if all(f["href"] != fix["href"] for f in fixes):
        fixes.append(fix)


def _source_error(source: str, message: str) -> str:
    """'X: X answered 402' reads like a stutter; only prefix when the message doesn't name its source."""
    return message if message.lower().startswith(source.lower()) else f"{source}: {message}"


# ════════════════════════════════════════════════════════════
# PER-AGENT REPORTS
# ════════════════════════════════════════════════════════════

def _support(start: dt.datetime, end: dt.datetime) -> Dict[str, Any]:
    from app.agents import gmail_tickets

    convs = list(store.CONVERSATIONS.values())
    msgs = [(c, m) for c in convs for m in c.get("messages", [])]
    replies = _count(msgs, lambda cm: cm[1].get("at"), start, end, lambda cm: cm[1].get("type") == "agent")
    customers = {c["id"] for c, m in msgs if m.get("type") == "customer"
                 and (t := _ts(m.get("at"))) is not None and start <= t < end}
    blockers, fixes = [], []
    if not gmail_tickets.configured():
        blockers.append("Gmail isn't connected, so there is no ticket inbox")
        _add_fix(fixes, FIX_CONNECTIONS)
    elif gmail_tickets.STATUS.get("lastError"):
        blockers.append(_source_error("Gmail", str(gmail_tickets.STATUS["lastError"])))
        _add_fix(fixes, FIX_CONNECTIONS)
    return {
        "done": [_metric("Replies sent", replies), _metric("Tickets with new customer email", len(customers))],
        "open": [_metric("Waiting on our reply", sum(1 for c in convs if c.get("status") == "active"), "amber"),
                 _metric("Escalated", sum(1 for c in convs if c.get("status") == "escalated"), "red")],
        "blockers": blockers,
        "fixes": fixes,
    }


def _social(start: dt.datetime, end: dt.datetime) -> Dict[str, Any]:
    from app.agents.publisher import get_publisher

    posts = store.POSTS
    published = _count(posts, lambda p: p.get("publishedAt"), start, end, lambda p: p.get("status") == "published")
    blockers, fixes = [], []
    pub = get_publisher()
    if getattr(pub, "name", "") == "dry-run":
        blockers.append("Publishing is off (dry run): approved posts are recorded, not posted. "
                        "Turn channels on in Settings → Social Agent")
        _add_fix(fixes, FIX_SOCIAL)
    from app.agents.config import store as config_store

    cfg = config_store.get("social")
    if not (cfg.enabled and cfg.autopilot.enabled):
        blockers.append("Autopilot is off, so nothing is drafted unless someone asks")
        _add_fix(fixes, FIX_SOCIAL)
    return {
        "done": [_metric("Posts published", published),
                 _metric("Posts drafted", _count(posts, lambda p: p.get("createdAt"), start, end)),
                 _metric("Posts approved", _count(posts, lambda p: p.get("approvedAt"), start, end))],
        "open": [_metric("Awaiting approval", sum(1 for p in posts if p.get("status") in ("draft", "needs_review")), "amber"),
                 _metric("Scheduled", sum(1 for p in posts if p.get("status") == "scheduled")),
                 _metric("Failed", sum(1 for p in posts if p.get("status") == "failed"), "red")],
        "blockers": blockers,
        "fixes": fixes,
    }


def _engagement(start: dt.datetime, end: dt.datetime) -> Dict[str, Any]:
    from app.agents import engagement
    from app.agents.publisher import x_configured

    items = store.ENGAGEMENT
    blockers, fixes = [], []
    out_of_credits = engagement.STATUS.get("lastErrorCode") == 402
    if not engagement.configured():
        blockers.append("X mentions aren't connected (set TWITTER_BEARER_TOKEN and TWITTER_USERNAME)")
    elif engagement.STATUS.get("lastError"):
        blockers.append(_source_error("X", str(engagement.STATUS["lastError"])))
        if out_of_credits:
            _add_fix(fixes, FIX_X_CREDITS)
    # Asked live, not from the last mention sync: connecting the account takes effect on the next check-in.
    if engagement.configured() and not x_configured():
        blockers.append("Replies can't be sent until the X account is connected (Settings → Connections → "
                        "Connect X account)")
        _add_fix(fixes, FIX_CONNECTIONS)
    return {
        "done": [_metric("Replies sent", _count(items, lambda i: (i.get("reply") or {}).get("at"), start, end)),
                 _metric("New mentions", _count(items, lambda i: i.get("createdAt"), start, end))],
        "open": [_metric("Mentions to answer", sum(1 for i in items if i.get("status") in ("new", "drafted")), "amber")],
        "blockers": blockers,
        "fixes": fixes,
    }


def _lead_scorer(start: dt.datetime, end: dt.datetime) -> Dict[str, Any]:
    leads = list(store.LEADS.values())
    return {
        "done": [_metric("Leads added", _count(leads, lambda l: l.get("createdAt"), start, end)),
                 _metric("Leads scored", _count(leads, lambda l: l.get("scoredAt"), start, end)),
                 _metric("Qualified", _count(leads, lambda l: l.get("scoredAt"), start, end,
                                             lambda l: l.get("stage") == "qualified"))],
        "open": [_metric("Never scored", sum(1 for l in leads if l.get("score") is None), "amber"),
                 _metric("Leads in pipeline", len(leads))],
        "blockers": [] if leads else ["No prospects imported yet (Sales Pipeline → Import: a CSV, "
                                      "or Pretzel.io accounts that signed up and never paid)"],
        "fixes": [] if leads else [FIX_IMPORT],
    }


def _outreach(start: dt.datetime, end: dt.datetime) -> Dict[str, Any]:
    from app.agents import sales_ops

    msgs = sales_ops.MESSAGES
    leads = list(store.LEADS.values())
    suppressed = list(sales_ops.SUPPRESSED.values())
    st = sales_ops.status()
    blockers = list(st.get("blockers") or [])
    if not st.get("enabled"):
        blockers.insert(0, "Cold email is off (Settings → Lead Gen Agent → Cold email outreach)")
    fixes: List[Dict[str, Any]] = []
    if any("Settings" in b for b in blockers):
        _add_fix(fixes, FIX_OUTREACH)
    if any("Gmail" in b for b in blockers):
        _add_fix(fixes, FIX_CONNECTIONS)
    if not leads:
        # Outreach drafts for leads; with none imported, the postal address alone won't get it moving.
        blockers.append("No leads to write to yet (Sales Pipeline → Import)")
        _add_fix(fixes, FIX_IMPORT)
    return {
        "done": [_metric("Emails sent", _count(msgs, lambda m: m.get("sentAt"), start, end)),
                 _metric("Replies received", _count(leads, lambda l: l.get("repliedAt"), start, end)),
                 _metric("Emails drafted", _count(msgs, lambda m: m.get("createdAt"), start, end)),
                 _metric("Opt-outs and bounces", _count(suppressed, lambda s: s.get("at"), start, end))],
        "open": [_metric("Drafts awaiting approval", sum(1 for m in msgs if m.get("status") == "draft"), "amber"),
                 _metric("Approved, queued to send", sum(1 for m in msgs if m.get("status") == "approved"))],
        "blockers": blockers[:4],
        "fixes": fixes,
    }


def _orchestrator(start: dt.datetime, end: dt.datetime) -> Dict[str, Any]:
    from app.agents import orchestrator

    plans = [p for p in orchestrator.STATE["plans"] if (t := _ts(p.get("createdAt"))) and start <= t < end]
    actions = [a for p in orchestrator.STATE["plans"] for a in p.get("actions", [])]
    latest_actions = orchestrator.STATE["plans"][0]["actions"] if orchestrator.STATE["plans"] else []
    waiting = sum(1 for a in latest_actions if a.get("status") in ("proposed", "todo"))
    fixes = [FIX_PLAN] if waiting else []
    if not orchestrator.STATE.get("goal"):
        fixes.append(FIX_GOAL)
    return {
        "done": [_metric("Plans written", len(plans)),
                 _metric("Actions applied", _count(actions, lambda a: a.get("appliedAt"), start, end))],
        "open": [_metric("Actions waiting on you", waiting, "amber")],
        "blockers": [] if orchestrator.STATE.get("goal") else ["No monthly goal set, so there's no number to chase"],
        "fixes": fixes,
    }


REPORTERS = [("sa-3", _support), ("ma-1", _social), ("ma-2", _engagement), ("lg-2", _lead_scorer),
             ("lg-3", _outreach), ("or-1", _orchestrator)]


def collect(start: dt.datetime, end: dt.datetime) -> List[Dict[str, Any]]:
    reports = []
    for agent_id, fn in REPORTERS:
        agent = store.get_agent(agent_id) or {"name": agent_id, "type": "unknown"}
        try:
            body = fn(start, end)
        except Exception as exc:  # one broken engine must not hide the others
            logger.exception("check-in for %s failed", agent_id)
            body = {"done": [], "open": [], "blockers": [f"Couldn't read this agent's work: {exc.__class__.__name__}"]}
        body.setdefault("fixes", [])
        activity = [{"action": a["action"], "detail": a["detail"], "at": a["createdAt"].isoformat()}
                    for a in store.ACTIVITIES if a["agentId"] == agent_id and start <= a["createdAt"] < end][:5]
        total = sum(m["value"] for m in body["done"])
        reports.append({"agentId": agent_id, "name": agent["name"], "type": agent["type"],
                        "status": "blocked" if body["blockers"] and total == 0 else "worked" if total else "idle",
                        **body, "activity": activity})
    return reports


# ════════════════════════════════════════════════════════════
# THE STAND-UP
# ════════════════════════════════════════════════════════════

CHECKIN_SCHEMA = {
    "type": "object",
    "properties": {
        "headline": {"type": "string"},
        "wins": {"type": "array", "items": {"type": "string"}},
        "gaps": {"type": "array", "items": {"type": "string"}},
        "nextMoves": {"type": "array", "items": {
            "type": "object",
            "properties": {"agentId": {"type": "string"}, "move": {"type": "string"}},
            "required": ["agentId", "move"], "additionalProperties": False}},
    },
    "required": ["headline", "wins", "gaps", "nextMoves"],
    "additionalProperties": False,
}

CHECKIN_SYSTEM = (
    "You are the growth orchestrator for Project Pretzel, running the end-of-day check-in with your agents: "
    "support, social, engagement, lead scoring, cold email outreach, and yourself. You own the monthly number "
    "and you hold every agent to it. You get each agent's counts for today, what is still open, what is "
    "blocking it, and the goal's pace. Use only those numbers; never invent one. Be direct and specific: "
    "praise real output, call out idle or blocked engines plainly, and turn every gap into a move. "
    "headline: one sentence, the day in numbers against the goal. wins: up to 3. gaps: up to 3, the biggest "
    "leaks first (a blocked engine, a backlog waiting on approval, zero output where there should be some). "
    "nextMoves: one per agent that needs it (agentId from the input), concrete and sized, e.g. "
    "'Approve the 4 drafts waiting so tomorrow's 9am slot isn't empty'. When a move needs the founder "
    "(approvals, connecting an account), say so. Never suggest spam or anything that breaks platform rules "
    "or anti-spam law."
)


def template(reports: List[Dict[str, Any]], pace: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    by = {r["agentId"]: {m["label"]: m["value"] for m in r["done"]} for r in reports}
    parts = [f"{by['ma-1'].get('Posts published', 0)} posts published",
             f"{by['lg-3'].get('Emails sent', 0)} cold emails sent",
             f"{by['sa-3'].get('Replies sent', 0) + by['ma-2'].get('Replies sent', 0)} replies sent"]
    headline = "Today: " + ", ".join(parts) + "."
    if pace and pace.get("status") not in (None, "unknown"):
        headline += f" Goal is {str(pace['status']).replace('_', ' ')} ({pace.get('percentComplete', 0)}% done)."
    wins = [f"{r['name']}: " + ", ".join(f"{m['value']} {m['label'].lower()}" for m in r["done"] if m["value"])
            for r in reports if any(m["value"] for m in r["done"])][:3]
    gaps = [f"{r['name']}: {r['blockers'][0]}" for r in reports if r["blockers"]][:3]
    moves = []
    for r in reports:
        waiting = next((m for m in r["open"] if m.get("tone") == "amber" and m["value"]), None)
        if waiting:
            moves.append({"agentId": r["agentId"], "move": f"Clear {waiting['value']} {waiting['label'].lower()}"})
    return {"headline": headline, "wins": wins, "gaps": gaps, "nextMoves": moves[:6]}


async def write(reports: List[Dict[str, Any]], pace: Optional[Dict[str, Any]],
                goal: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], str, Optional[str]]:
    fallback = template(reports, pace)
    llm = get_llm()
    if not llm.available:
        return fallback, "template", llm.status().get("reason")
    prompt = json.dumps({
        "goal": {k: (goal or {}).get(k) for k in ("metric", "target", "month")} if goal else None,
        "pace": pace,
        "agents": [{k: r[k] for k in ("agentId", "name", "status", "done", "open", "blockers")} for r in reports],
    }, default=str)
    try:
        result = await llm.generate(system=CHECKIN_SYSTEM, prompt=prompt, max_tokens=1200,
                                    effort="low", json_schema=CHECKIN_SCHEMA, purpose="checkin")
    except AgentRuntimeError as exc:
        return fallback, "template", str(exc)
    data = result.data or {}
    known = {r["agentId"] for r in reports}
    return {
        "headline": str(data.get("headline") or fallback["headline"])[:400],
        "wins": [str(x)[:300] for x in data.get("wins", [])][:3],
        "gaps": [str(x)[:300] for x in data.get("gaps", [])][:3],
        "nextMoves": [{"agentId": m["agentId"], "move": str(m["move"])[:300]}
                      for m in data.get("nextMoves", []) if isinstance(m, dict) and m.get("agentId") in known][:6],
    }, "claude", None


# ════════════════════════════════════════════════════════════
# RUN + SCHEDULE
# ════════════════════════════════════════════════════════════

def checkin_hour() -> int:
    try:
        return min(23, max(0, int(os.getenv("CHECKIN_HOUR", "18"))))
    except ValueError:
        return 18


async def run(tz_name: Optional[str] = None, *, auto: bool = False,
              at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    from app.agents import orchestrator

    at = at or store.now()
    if tz_name:
        orchestrator.STATE["checkinTimezone"] = str(zone(tz_name))
    tz = zone(orchestrator.STATE.get("checkinTimezone"))
    day = at.astimezone(tz).date()
    start, end = window(day, tz)
    reports = collect(start, end)

    goal, pace = orchestrator.STATE.get("goal"), None
    if goal:
        try:
            value, _ = await orchestrator.measure(goal["metric"], goal["month"])
            pace = orchestrator.compute_pace(goal, value, at)
        except Exception:
            logger.exception("check-in couldn't measure the goal")
    summary, source, llm_error = await write(reports, pace, goal)

    entry = {"id": f"ci-{uuid.uuid4().hex[:10]}", "createdAt": at.isoformat(), "date": day.isoformat(),
             "timezone": str(tz), "auto": auto, "summary": summary, "source": source, "llmError": llm_error,
             "pace": {k: pace.get(k) for k in ("status", "percentComplete", "progress", "goalAmount")} if pace else None,
             "agents": reports}
    # One manual and one automatic check-in per day: running it again replaces that day's report.
    checkins = [c for c in orchestrator.STATE.get("checkins", [])
                if not (c.get("date") == day.isoformat() and bool(c.get("auto")) == auto)]
    orchestrator.STATE["checkins"] = [entry, *checkins][:MAX_CHECKINS]
    orchestrator.save()
    store.log_activity(AGENT_ID, "Daily check-in", summary["headline"][:160], "Check-in", "violet")
    return entry


async def maybe_auto(at: Optional[dt.datetime] = None) -> Optional[Dict[str, Any]]:
    """End-of-day check-in, once per local day at CHECKIN_HOUR. Called from the orchestrator loop."""
    from app.agents import orchestrator

    if os.getenv("CHECKIN_AUTO", "true").lower() == "false":
        return None
    at = at or store.now()
    tz = zone(orchestrator.STATE.get("checkinTimezone"))
    local = at.astimezone(tz)
    if local.hour < checkin_hour():
        return None
    if any(c.get("date") == local.date().isoformat() and c.get("auto") for c in orchestrator.STATE.get("checkins", [])):
        return None
    entry = await run(auto=True, at=at)
    from app.agents import notify

    await notify.digest(entry)
    return entry


def latest() -> Dict[str, Any]:
    from app.agents import orchestrator

    checkins = orchestrator.STATE.get("checkins", [])
    return {"latest": checkins[0] if checkins else None,
            "history": [{"id": c["id"], "date": c["date"], "createdAt": c["createdAt"], "auto": c.get("auto", False),
                         "headline": c["summary"]["headline"]} for c in checkins],
            "timezone": orchestrator.STATE.get("checkinTimezone") or "UTC",
            "autoHour": checkin_hour(), "auto": os.getenv("CHECKIN_AUTO", "true").lower() != "false"}


def get(checkin_id: str) -> Dict[str, Any]:
    from app.agents import orchestrator

    found = next((c for c in orchestrator.STATE.get("checkins", []) if c["id"] == checkin_id), None)
    if found is None:
        raise KeyError(checkin_id)
    return found
