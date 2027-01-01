"""
Alerts: tell the founder when something needs them, instead of waiting for a dashboard visit.

    ALERT_WEBHOOK_URL   POST {"text": ...} (works with Slack/Discord-style incoming webhooks)
    ALERT_EMAIL         email via the connected Gmail account (every alert, plus the check-in)
    DIGEST_EMAIL        email only the end-of-day check-in here, so alerts can stay on the webhook
    ALERT_COOLDOWN_HOURS  the same alert is repeated at most this often (default 12)
    ALERT_DIGEST        "false" turns off the end-of-day check-in (default on)

Use both if you can: a webhook still works when the thing that broke is Gmail.
A common split: ALERT_WEBHOOK_URL for alerts (Slack) and DIGEST_EMAIL for the daily summary.
If DIGEST_EMAIL is set but Gmail isn't connected, the check-in goes to the alert channels instead
of being lost.

watch() runs from the orchestrator loop (every ORCHESTRATOR_INTERVAL, 15 min) and raises an
alert when a condition starts holding: the email breaker tripped, sending blocked while cold
email is on, a post failed to publish, Claude unavailable, a queue waiting over a day, a send
whose outcome is unknown, or the goal metric unmeasurable. Every alert is also kept in the
recent list the dashboard shows, so nothing depends on a channel being configured.
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import logging
import os
from email.message import EmailMessage
from typing import Any, Dict, List, Optional

from app.agents import store
from app.agents.jsonstate import JsonFile

logger = logging.getLogger(__name__)

_file = JsonFile("ALERTS_STATE_PATH", "alerts-state.json")
STATE: Dict[str, Any] = {"lastSent": {}, "recent": [], "open": {}}  # open: problems already announced
MAX_RECENT = 100
STALL_HOURS = 24
TOKEN_WARNING = dt.timedelta(days=7)
RETRY_AFTER = dt.timedelta(minutes=15)  # when every channel failed, try again this soon, not after the cooldown


def _cooldown() -> dt.timedelta:
    try:
        return dt.timedelta(hours=max(0.0, float(os.getenv("ALERT_COOLDOWN_HOURS", "12"))))
    except ValueError:
        return dt.timedelta(hours=12)


def channels() -> List[str]:
    from app.agents import gmail_tickets, slack_channels

    out = []
    if os.getenv("ALERT_WEBHOOK_URL", "").strip() or slack_channels.ready():  # the chat channel, either way
        out.append("webhook")
    if os.getenv("ALERT_EMAIL", "").strip() and gmail_tickets.configured():
        out.append("email")
    return out


def digest_email() -> str:
    return os.getenv("DIGEST_EMAIL", "").strip()


def digest_channels() -> List[str]:
    """Where the end-of-day check-in goes: email alone when DIGEST_EMAIL is set and Gmail works,
    otherwise wherever alerts go."""
    from app.agents import gmail_tickets

    if digest_email() and gmail_tickets.configured():
        from app.agents import slack_channels

        # With the Slack bot, the check-in also lands in its own channel.
        return ["email", "webhook"] if slack_channels.ready() else ["email"]
    return channels()


def persist() -> None:
    _file.save({"lastSent": STATE["lastSent"], "recent": STATE["recent"][:MAX_RECENT], "open": STATE["open"]})


def restore() -> None:
    raw = _file.load()
    STATE["lastSent"].update(raw.get("lastSent") or {})
    STATE["open"].update(raw.get("open") or {})
    known = {a.get("id") for a in STATE["recent"]}
    STATE["recent"].extend(a for a in raw.get("recent") or [] if isinstance(a, dict) and a.get("id") not in known)


def reset() -> None:
    STATE.update(lastSent={}, recent=[], open={})


def _ts(value: Any) -> Optional[dt.datetime]:
    if not value:
        return None
    try:
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


# ── delivery (tests replace these two) ───────────────────────

async def _post_webhook(payload: Dict[str, Any]) -> None:
    import httpx

    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(os.environ["ALERT_WEBHOOK_URL"].strip(), json=payload)
        r.raise_for_status()


async def _send_email(subject: str, body: str, to: Optional[str] = None) -> None:
    from app.agents import gmail_tickets

    msg = EmailMessage()
    msg["To"] = (to or os.environ["ALERT_EMAIL"]).strip()
    msg["Subject"] = subject
    msg.set_content(body)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    await asyncio.to_thread(gmail_tickets._send_blocking, {"raw": raw})


async def _chat(key: str, payload: Dict[str, Any]) -> str:
    """The Slack bot's channel for this alert, else the plain webhook. Returns which one took it."""
    from app.agents import slack_channels

    if slack_channels.ready():
        try:
            await slack_channels.post(key, payload["text"])
            return "slack"
        except Exception as exc:  # noqa: BLE001 - the webhook is the fallback
            if not os.getenv("ALERT_WEBHOOK_URL", "").strip():
                raise
            logger.warning("alert via Slack bot failed, using the webhook: %s", exc)
    await _post_webhook(payload)
    return "webhook"


def _dashboard_link() -> str:
    base = os.getenv("PUBLIC_DASHBOARD_URL", "").strip().rstrip("/")
    return f"\n\nOpen the dashboard: {base}/admin/agents/orchestrator" if base else ""


async def alert(key: str, title: str, detail: str, *, severity: str = "warning",
                force: bool = False, to: Optional[List[str]] = None,
                email_to: Optional[str] = None, chat_detail: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Record and deliver one alert. Repeats of `key` within the cooldown are dropped. Never raises.

    `to` limits delivery to some of the configured channels (default: all of them); `email_to`
    sends the email channel to that address instead of ALERT_EMAIL; `chat_detail` is a shorter
    body for Slack, where email and the dashboard keep `detail`."""
    chans = channels() if to is None else list(to)
    now = store.now()
    last = _ts(STATE["lastSent"].get(key))
    if not force and last is not None and now - last < _cooldown():
        return None
    entry = {"id": f"al-{hashlib.sha256(f'{key}{now}'.encode()).hexdigest()[:10]}", "key": key, "title": title,
             "detail": detail, "severity": severity, "at": now.isoformat(), "delivered": [], "errors": []}
    body = chat_detail or detail
    text = f"[Pretzel agents] {title}\n{body}"
    for channel in chans:
        try:
            sent_via = channel
            if channel == "webhook":
                sent_via = await _chat(key, {"text": text, "title": title, "detail": body, "severity": severity,
                                             "key": key, "at": entry["at"]})
            else:
                await _send_email(f"[Pretzel agents] {title}", detail + _dashboard_link(), to=email_to)
            entry["delivered"].append(sent_via)
        except Exception as exc:  # noqa: BLE001 - an alert must never take a loop down
            logger.warning("alert via %s failed: %s", channel, exc)
            entry["errors"].append(f"{channel}: {str(exc)[:200]}")
    if not chans:
        logger.warning("ALERT (no channel configured): %s — %s", title, detail)
    if chans and not entry["delivered"]:
        # Nobody heard it: a webhook that's briefly down must not silence a breaker for 12 hours.
        STATE["lastSent"][key] = (now - _cooldown() + RETRY_AFTER).isoformat()
    else:
        STATE["lastSent"][key] = now.isoformat()
    STATE["recent"].insert(0, entry)
    del STATE["recent"][MAX_RECENT:]
    persist()
    return entry


# ════════════════════════════════════════════════════════════
# WATCHDOG
# ════════════════════════════════════════════════════════════

def _held_drafts(at: dt.datetime) -> List[Dict[str, Any]]:
    stall = at - dt.timedelta(hours=STALL_HOURS)
    return [p for p in store.POSTS if p.get("status") in ("draft", "needs_review")
            and (t := _ts(p.get("createdAt"))) and t < stall]


def conditions(at: Optional[dt.datetime] = None) -> List[Dict[str, str]]:
    """Everything that needs a person right now, as alert candidates (key, title, detail, severity)."""
    from app.agents import orchestrator, sales_ops, spend
    from app.agents.config import store as config_store
    from app.agents.llm import get_llm

    at = at or store.now()
    stall = at - dt.timedelta(hours=STALL_HOURS)
    out: List[Dict[str, str]] = []

    money = spend.report(days=0)
    for period, state, spent, cap, key in (
            ("month's", money["monthState"], money["spentUsd"], money["budgetUsd"], money["month"]),
            ("day's", money["dayState"], money["spentTodayUsd"], money["dailyBudgetUsd"], money["date"])):
        if state not in ("essential_only", "stopped"):
            continue
        stopped = state == "stopped"
        label = "this month's" if period == "month's" else "today's"
        out.append({"key": f"budget:{key}:{state}", "severity": "critical" if stopped else "warning",
                    "title": f"Agents {'hit' if stopped else 'are near'} {label} AI budget",
                    "detail": f"${spent:.2f} of ${cap:.2f} ({key}, UTC). "
                              + (f"Every AI call waits until the next {period[:-2]}." if stopped else
                                 "Only customer replies still run; marketing and sales drafting waits.")})

    lead_cfg = config_store.get("leadgen")
    breaker = sales_ops.STATE.get("breaker")
    # A breaker a person tripped (the kill switch) was announced when they pressed it; one the mailbox
    # check tripped keeps nagging while outreach is on and waiting to send.
    if breaker and breaker.get("by") == "deliverability" and lead_cfg.enabled and lead_cfg.outreach.enabled:
        out.append({"key": f"breaker:{breaker.get('trippedAt')}", "severity": "critical",
                    "title": "Cold email sending is paused",
                    "detail": f"{breaker.get('reason')}. Sending stays off until you reset it (Leads → Outreach)."})

    if lead_cfg.enabled and lead_cfg.outreach.enabled:
        blockers = [b for b in sales_ops.send_blockers(lead_cfg) if not b.startswith("Sending is paused")]
        if blockers:
            out.append({"key": "sales-blocked:" + hashlib.sha256(blockers[0].encode()).hexdigest()[:8],
                        "severity": "critical", "title": "Cold email can't send",
                        "detail": "; ".join(blockers)})
        unknown = [m for m in sales_ops.MESSAGES if m["status"] == "failed" and m.get("outcomeUnknown")
                   and (t := _ts(m.get("sendingAt") or m.get("approvedAt"))) and at - t > dt.timedelta(hours=1)]
        if unknown:
            out.append({"key": "send-outcome-unknown", "severity": "warning",
                        "title": f"{len(unknown)} email(s) with an unknown send outcome",
                        "detail": "A send was interrupted and Gmail's Sent folder couldn't be checked for over an "
                                  "hour. Those leads are held until it can. Check the Gmail connection."})
        waiting = [m for m in sales_ops.MESSAGES if m["status"] == "draft" and (t := _ts(m.get("createdAt"))) and t < stall]
        if waiting:
            out.append({"key": "sales-queue-stalled", "severity": "info",
                        "title": f"{len(waiting)} cold email(s) waiting over a day",
                        "detail": "Drafts are waiting for approval (Leads → Outreach). Unsent email books no meetings."})

    failed = [p for p in store.POSTS if p.get("status") == "failed" and (t := _ts(p.get("failedAt"))) and t >= stall]
    if failed:
        out.append({"key": f"publish-failed:{failed[0]['id']}", "severity": "warning",
                    "title": f"{len(failed)} post(s) failed to publish",
                    "detail": "; ".join(f"{p['id']}: {str(p.get('error'))[:120]}" for p in failed[:3])})
    held = _held_drafts(at)
    if held:
        out.append({"key": "social-queue-stalled", "severity": "info",
                    "title": f"{len(held)} post draft(s) waiting over a day",
                    "detail": "Posts are waiting for review (Social → Publishing)."
                              + (" Some were held by the quality review: see the reasons on each."
                                 if any((p.get("review") or {}).get("passed") is False for p in held) else "")})
    from app.agents.publisher import get_publisher, linkedin_rail

    rail = linkedin_rail(get_publisher())
    if rail and rail.token_rejected:
        out.append({"key": "social-linkedin-token", "severity": "critical",
                    "title": "LinkedIn rejected the access token",
                    "detail": "Nothing can be posted to LinkedIn until you replace LINKEDIN_ACCESS_TOKEN on the backend."})
    elif rail and rail.expires_at and rail.expires_at - at < TOKEN_WARNING:
        days = max(0, (rail.expires_at - at).days)
        out.append({"key": f"social-linkedin-expiry:{rail.expires_at:%Y-%m-%d}", "severity": "warning",
                    "title": "LinkedIn token expires " + (f"in {days} day(s)" if days else "today"),
                    "detail": f"Replace LINKEDIN_ACCESS_TOKEN before {rail.expires_at:%d %b %Y} and set "
                              "LINKEDIN_TOKEN_EXPIRES_AT to the new date."})
    tickets = [c for c in store.CONVERSATIONS.values() if c.get("status") == "active"  # the customer spoke last
               and (t := _ts(c.get("updatedAt"))) and t < stall]
    if tickets:
        out.append({"key": "support-waiting", "severity": "warning",
                    "title": f"{len(tickets)} support ticket(s) waiting over a day for a reply",
                    "detail": "Open the Support console to answer them."})
    mentions = [i for i in store.ENGAGEMENT if i.get("status") in ("new", "drafted")
                and (t := _ts(i.get("createdAt"))) and t < stall]
    if mentions:
        out.append({"key": "mentions-stalled", "severity": "info",
                    "title": f"{len(mentions)} mention(s) or comment(s) unanswered for over a day",
                    "detail": "Answer them from their cards in Slack or under Social → Engagement."})

    llm = get_llm()
    if not llm.available and os.getenv("AGENT_ENABLE_LLM", "true").lower() != "false":
        out.append({"key": "llm-unavailable", "severity": "critical", "title": "Agents are running without Claude",
                    "detail": f"{llm.status().get('reason')}. Drafts fall back to templates, which never auto-publish."})

    plan = (orchestrator.STATE.get("plans") or [None])[0]
    if orchestrator.STATE.get("goal") and plan and (plan.get("pace") or {}).get("status") == "unknown":
        out.append({"key": "goal-unmeasurable", "severity": "warning",
                    "title": "The monthly goal can't be measured",
                    "detail": f"{plan.get('measureError') or 'no reading'}. The orchestrator changes nothing until it can."})
    return out


def _reminder() -> dt.timedelta:
    try:
        return dt.timedelta(days=max(0.0, float(os.getenv("ALERT_REMINDER_DAYS", "7"))))
    except ValueError:
        return dt.timedelta(days=7)


async def watch(at: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    """Announce each problem once, then remind every ALERT_REMINDER_DAYS while it stays unfixed.
    A problem that goes away and comes back is announced again (no sooner than the cooldown)."""
    from app.agents import slack_approvals
    from app.agents.publisher import check_tokens

    await check_tokens()
    at = at or store.now()
    current = conditions(at)
    keys = {c["key"] for c in current}
    changed = any(k not in keys for k in STATE["open"])
    STATE["open"] = {k: v for k, v in STATE["open"].items() if k in keys}
    sent = []
    for c in current:
        # Each draft already has its own card in Slack; don't also nag about the queue.
        if (c["key"] == "social-queue-stalled" and slack_approvals.configured()
                and all(p.get("slack") for p in _held_drafts(at))):
            continue
        last = _ts(STATE["open"].get(c["key"]))
        if last and store.now() - last < _reminder():
            continue
        entry = await alert(c["key"], c["title"], c["detail"], severity=c["severity"])
        if entry:
            sent.append(entry)
            if entry["delivered"] or not channels():
                STATE["open"][c["key"]] = entry["at"]
                changed = True
    if changed:
        persist()
    return sent


def _short(text: Any, limit: int = 220) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def chat_digest(checkin: Dict[str, Any]) -> str:
    """The check-in for Slack: what's broken and why first, then the numbers and three moves."""
    s = checkin.get("summary") or {}
    lines: List[str] = []
    blockers = sorted((c for c in conditions() if c["severity"] in ("critical", "warning")
                       and not c["key"].startswith("publish-failed:")), key=lambda c: c["severity"] != "critical")
    if blockers:
        lines += ["*Fix first*"] + [f"• {c['title']}: {_short(c['detail'])}" for c in blockers[:3]] + [""]
    reasons: Dict[str, int] = {}
    for post in store.POSTS:
        if post.get("status") == "failed":
            why = _short(post.get("error") or "no reason recorded", 160)
            reasons[why] = reasons.get(why, 0) + 1
    if reasons:
        lines += ["*Why posts failed*"]
        lines += [f"• {n} × {why}" for why, n in sorted(reasons.items(), key=lambda r: -r[1])[:3]] + [""]
    lines.append(_short(s.get("headline"), 300))
    moves = [_short(m.get("move"), 180) for m in (s.get("nextMoves") or [])[:3]]
    if moves:
        lines += ["", "*Do next*"] + [f"{i}. {m}" for i, m in enumerate(moves, 1)]
    return "\n".join(lines) + _dashboard_link()


async def digest(checkin: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Email/post the end-of-day check-in (to DIGEST_EMAIL alone when that is set)."""
    chans = digest_channels()
    if os.getenv("ALERT_DIGEST", "true").lower() == "false" or not chans:
        return None
    s = checkin.get("summary") or {}
    lines = [s.get("headline", "")]
    if s.get("wins"):
        lines += ["", "Wins:"] + [f"- {w}" for w in s["wins"]]
    if s.get("gaps"):
        lines += ["", "Gaps:"] + [f"- {g}" for g in s["gaps"]]
    if s.get("nextMoves"):
        lines += ["", "Next moves:"] + [f"- {m.get('move')}" for m in s["nextMoves"]]
    from app.agents import slack_channels

    return await alert(f"digest:{checkin.get('date')}", f"Daily check-in {checkin.get('date')}",
                       "\n".join(lines), severity="info", to=chans,
                       email_to=digest_email() if "email" in chans and digest_email() else None,
                       chat_detail=chat_digest(checkin) if slack_channels.ready() else None)
