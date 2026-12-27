"""
Outbound sales: prospects in, cold email sequences out, replies back.

    import (CSV / JSON / Pretzel.io free accounts)
        └─▶ LEADS ──score (Lead Scorer)──▶ qualified
                     └─ draft touch 1 (Sales Outreach Agent) ──▶ approval queue
                            └─ approve (or sendMode=auto) ──▶ Gmail send, within the daily cap
                                   └─ no reply after followUpDays ─▶ draft touch 2, 3 (same thread)
                                   └─ reply in the thread ─▶ classified:
                                        positive / neutral ─▶ stage "responded", sequence stops
                                        negative ─▶ stage "lost" (declined), sequence stops
                                        out-of-office ─▶ follow-up paused OOO_PAUSE_DAYS, then resumes
                                   └─ bounce / "unsubscribe" / one-click opt-out ─▶ suppressed forever

The loop (tick) runs every OUTREACH_INTERVAL seconds (default 600). Every step
is bounded per tick so a big import can't fire a burst of Claude calls or email.

Compliance is enforced here, not left to the prompt:
    * every email carries the sender's postal address and a working unsubscribe
      link (CAN-SPAM), plus RFC 8058 one-click List-Unsubscribe headers (what
      Gmail and Yahoo require from bulk senders);
    * nothing goes out without a postal address configured;
    * suppressed addresses are never imported, drafted or sent to again;
    * honest subject lines: the agent is told not to fake "Re:" or "Fwd:".
CAN-SPAM covers US recipients. Canada (CASL) and the EU/UK (GDPR, PECR) restrict
cold email far more; keep imports to US businesses unless you have consent.

State (leads, messages, suppression list, daily counts) lives in
sales-state.json next to the agent settings (SALES_STATE_PATH overrides).
"""
from __future__ import annotations

import asyncio
import base64
import csv
import datetime as dt
import hashlib
import hmac
import io
import logging
import os
import re
import uuid
from email import policy as email_policy
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any, Dict, List, Optional, Tuple

from app.agents import facts, gmail_tickets, spend, store
from app.agents.config import LeadgenConfig
from app.agents.config import store as config_store
from app.agents.jsonstate import JsonFile
from app.agents.llm import AgentRuntimeError, get_llm

logger = logging.getLogger(__name__)

_file = JsonFile("SALES_STATE_PATH", "sales-state.json")
EMAIL_RE = re.compile(r"^[^@\s<>\"']+@[^@\s<>\"']+\.[A-Za-z]{2,}$")
OPT_OUT_RE = re.compile(r"\b(unsubscribe|remove me|stop emailing|opt.?out|take me off|do not contact|don'?t contact)\b", re.I)
BOUNCE_RE = re.compile(r"mailer-daemon|postmaster|delivery status notification|undeliverable", re.I)

MESSAGES: List[Dict[str, Any]] = []          # outreach emails: draft → approved → sent | failed | cancelled
SUPPRESSED: Dict[str, Dict[str, Any]] = {}   # email → {reason, at}
STATE: Dict[str, Any] = {"sentByDay": {}, "lastRunAt": None, "lastResult": None, "loop": False,
                         "breaker": None}  # breaker: deliverability.py stops sending when the mailbox slips

MAX_DRAFTS_PER_TICK = 8
MAX_SCORES_PER_TICK = 15
MAX_SENDS_PER_TICK = 6
MAX_REPLY_CHECKS_PER_TICK = 40
ROTATION_SLOTS = 10  # of those, kept for leads that aren't due a follow-up yet
MAX_MESSAGES = 3000


def cfg() -> LeadgenConfig:
    return config_store.get("leadgen")


# ════════════════════════════════════════════════════════════
# PERSISTENCE
# ════════════════════════════════════════════════════════════

def persist() -> None:
    del MESSAGES[MAX_MESSAGES:]
    _file.save({"leads": list(store.LEADS.values()), "messages": MESSAGES, "suppressed": SUPPRESSED,
                "state": {k: v for k, v in STATE.items() if k != "loop"}})


def restore() -> None:
    raw = _file.load()
    for lead in raw.get("leads", []):
        if isinstance(lead, dict) and lead.get("id") and lead["id"] not in store.LEADS:
            store.LEADS[lead["id"]] = lead
    known = {m["id"] for m in MESSAGES}
    MESSAGES.extend(m for m in raw.get("messages", []) if isinstance(m, dict) and m.get("id") not in known)
    SUPPRESSED.update({k: v for k, v in (raw.get("suppressed") or {}).items() if isinstance(v, dict)})
    for k, v in (raw.get("state") or {}).items():
        if k in STATE and k != "loop":
            STATE[k] = v
    gmail_tickets.outreach_threads.update(
        m["threadId"] for m in MESSAGES if m.get("threadId"))
    # The process died between "sending" and Gmail's answer: it may or may not have gone out.
    # The lead stays blocked until reconcile_unknown() has looked in the Sent folder.
    stuck = [m for m in MESSAGES if m.get("status") == "sending"]
    for m in stuck:
        m.update(status="failed", outcomeUnknown=True,
                 error="Interrupted while sending: it may have gone out. The agent checks Gmail's Sent folder "
                       "before this lead is emailed again.")
    if stuck:
        persist()


def reset() -> None:
    """For tests."""
    store.LEADS.clear()
    MESSAGES.clear()
    SUPPRESSED.clear()
    STATE.update(sentByDay={}, lastRunAt=None, lastResult=None, breaker=None)


def _id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _parse_ts(value: Any) -> Optional[dt.datetime]:
    if not value:
        return None
    try:
        ts = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


# ════════════════════════════════════════════════════════════
# SUPPRESSION + UNSUBSCRIBE
# ════════════════════════════════════════════════════════════

def norm_email(email: str) -> str:
    return (email or "").strip().lower()


def is_suppressed(email: str) -> bool:
    return norm_email(email) in SUPPRESSED


def suppress(email: str, reason: str) -> None:
    email = norm_email(email)
    if not email:
        return
    SUPPRESSED.setdefault(email, {"reason": reason, "at": store.now().isoformat()})
    for lead in store.LEADS.values():
        if norm_email(lead.get("email", "")) == email:
            lead["unsubscribed"] = True
            if lead.get("stage") not in ("converted",):
                lead["stage"] = "lost"
            (lead.get("sequence") or {}).update(nextAt=None, stoppedReason=reason)
    for m in MESSAGES:
        if norm_email(m.get("to", "")) == email and m["status"] in ("draft", "approved"):
            m.update(status="cancelled", error=f"recipient opted out ({reason})")
    persist()


def _secret() -> bytes:
    return (os.getenv("OUTREACH_UNSUBSCRIBE_SECRET") or os.getenv("AUTH_SECRET") or "dev-only-secret").encode()


def unsubscribe_token(email: str) -> str:
    return hmac.new(_secret(), norm_email(email).encode(), hashlib.sha256).hexdigest()[:32]


def encode_email(email: str) -> str:
    return base64.urlsafe_b64encode(norm_email(email).encode()).decode().rstrip("=")


def decode_email(value: str) -> str:
    try:
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
    except Exception:
        return ""


def public_base_url() -> Optional[str]:
    """Where the unsubscribe endpoint is reachable from the internet."""
    explicit = os.getenv("PUBLIC_API_URL", "").strip().rstrip("/")
    if explicit:
        return explicit
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
    return f"https://{domain}" if domain else None


def unsubscribe_url(email: str) -> Optional[str]:
    base = public_base_url()
    if not base:
        return None
    return f"{base}/api/hooks/unsubscribe?e={encode_email(email)}&t={unsubscribe_token(email)}"


def verify_unsubscribe(e: str, t: str) -> Optional[str]:
    email = decode_email(e)
    if email and EMAIL_RE.match(email) and hmac.compare_digest(unsubscribe_token(email), t or ""):
        return email
    return None


# ════════════════════════════════════════════════════════════
# IMPORT
# ════════════════════════════════════════════════════════════

_COLUMN_ALIASES = {
    "email": ("email", "email address", "work email", "e-mail"),
    "name": ("name", "full name", "contact", "contact name"),
    "firstName": ("first name", "firstname", "first"),
    "lastName": ("last name", "lastname", "last"),
    "company": ("company", "company name", "organization", "business", "account"),
    "role": ("role", "title", "job title", "position"),
    "website": ("website", "domain", "company website", "url"),
    "linkedinUrl": ("linkedin", "linkedin url", "person linkedin url"),
    "location": ("location", "city", "state", "city/state"),
    "industry": ("industry", "trade", "specialty"),
    "companySize": ("company size", "employees", "# employees", "size"),
    "painPoint": ("pain", "pain point", "painpoint", "need"),
    "notes": ("notes", "note", "context", "personalization"),
}


def _map_row(row: Dict[str, Any]) -> Dict[str, Any]:
    lowered = {str(k).strip().lower(): (str(v).strip() if v is not None else "") for k, v in row.items()}
    out: Dict[str, Any] = {}
    for field, aliases in _COLUMN_ALIASES.items():
        for alias in (field.lower(), *aliases):
            if lowered.get(alias):
                out[field] = lowered[alias][:500]
                break
    if not out.get("name"):
        out["name"] = " ".join(x for x in (out.get("firstName"), out.get("lastName")) if x).strip()
    out.pop("firstName", None)
    out.pop("lastName", None)
    return out


def parse_csv(text: str) -> List[Dict[str, Any]]:
    reader = csv.DictReader(io.StringIO(text.strip()))
    return [_map_row(r) for r in reader]


def import_leads(rows: List[Dict[str, Any]], source: str, tags: Optional[List[str]] = None) -> Dict[str, Any]:
    """Add prospects. Dedupe by email; never re-import a suppressed address."""
    by_email = {norm_email(l.get("email", "")): l for l in store.LEADS.values() if l.get("email")}
    added, updated, skipped = [], 0, []
    for raw in rows[:5000]:
        row = _map_row(raw) if any(k not in store.LEAD_FIELDS for k in raw) else dict(raw)
        email = norm_email(row.get("email", ""))
        if not EMAIL_RE.match(email):
            skipped.append({"row": row.get("name") or row.get("company") or "?", "reason": "no valid email"})
            continue
        if is_suppressed(email):
            skipped.append({"row": email, "reason": "opted out earlier"})
            continue
        clean = {k: v for k, v in row.items() if k in store.LEAD_FIELDS and v not in (None, "")}
        clean["email"] = email
        existing = by_email.get(email)
        if existing:  # fill blanks only: a re-import never overwrites what we already know
            existing.update({k: v for k, v in clean.items()
                             if k not in ("id", "stage", "score") and not existing.get(k)})
            existing["updatedAt"] = store.now().isoformat()
            updated += 1
            continue
        lead = {
            "id": _id("lead"), "stage": "discovered", "score": None,
            "name": clean.get("name") or email.split("@")[0], "handle": email,
            "source": source, "sourcePlatform": "import",
            "tags": list(dict.fromkeys([*(tags or []), *clean.pop("tags", [])])),
            "createdAt": store.now().isoformat(), "dateDiscovered": store.now().date().isoformat(),
            "sequence": {"touch": 0, "nextAt": None, "threadId": None},
            **{k: v for k, v in clean.items() if k not in ("id", "stage", "score", "tags")},
        }
        store.LEADS[lead["id"]] = lead
        by_email[email] = lead
        added.append(lead["id"])
    if added or updated:
        store.log_activity(store.ROUTING["lead_score"], f"Imported {len(added)} lead(s)", f"from {source}",
                           "Leads", "violet")
        persist()
    return {"added": len(added), "updated": updated, "skipped": skipped[:50], "skippedCount": len(skipped)}


async def pretzel_free_users(limit: int = 200, min_age_days: int = 2) -> Tuple[List[Dict[str, Any]], str]:
    """Pretzel.io accounts with no current paid subscription: the warmest prospects there are."""
    from app import pricing

    try:
        from sqlalchemy import text as sa_text

        from app.models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            rows = (await db.execute(sa_text("""
                SELECT u.email, u.full_name, u.created_at
                FROM users u
                WHERE u.email IS NOT NULL AND COALESCE(u.is_active, true)
                  AND u.created_at < now() - make_interval(days => :age)
                  AND NOT EXISTS (
                    SELECT 1 FROM user_subscriptions s
                    WHERE s.user_id = u.id AND s.status = ANY(:current) AND LOWER(s.provider) = :prov)
                ORDER BY u.created_at DESC
                LIMIT :limit
            """), {"age": min_age_days, "limit": max(1, min(limit, 2000)),
                   "current": list(pricing.CURRENT_STATUSES), "prov": pricing.PAID_PROVIDER})).fetchall()
    except Exception as exc:
        return [], f"Pretzel.io database unavailable ({type(exc).__name__})"
    return [{"email": r.email, "name": r.full_name or "", "notes":
             f"Existing Pretzel.io user since {r.created_at:%b %Y} on the free plan (no paid subscription)."}
            for r in rows], ""


# ════════════════════════════════════════════════════════════
# DRAFTING
# ════════════════════════════════════════════════════════════

EMAIL_SCHEMA = {
    "type": "object",
    "properties": {
        "subject": {"type": "string", "description": "Under 60 characters, lowercase-casual is fine, no fake Re:/Fwd:"},
        "body": {"type": "string", "description": "Plain text, no signature, no unsubscribe line (added later)"},
    },
    "required": ["subject", "body"],
    "additionalProperties": False,
}


def _history(lead: Dict[str, Any]) -> List[Dict[str, Any]]:
    return sorted([m for m in MESSAGES if m["leadId"] == lead["id"] and m["status"] == "sent"],
                  key=lambda m: m.get("touch", 0))


def _lead_context(lead: Dict[str, Any]) -> str:
    keys = ["name", "role", "company", "industry", "companySize", "location", "website", "source",
            "painPoint", "notes"]
    return "\n".join(f"{k}: {lead[k]}" for k in keys if lead.get(k))


def sales_system(c: LeadgenConfig) -> str:
    from app.agents.prompts import NUMBERS_RULE, _custom, company_context

    return f"""You are the outbound sales rep for Project Pretzel, and you carry a number. Every email
you write exists to start a real conversation with someone who has the problem we solve.

{company_context()}

Ideal customer:
{c.idealCustomerProfile}

What we offer them right now: {c.outreach.offer}

How you write cold email (these rules are what get replies; break them and you get spam-foldered):
- 50 to 110 words. Short paragraphs. Plain text. Write like a busy founder, not a marketer.
- Open with something specific to THEM: a detail from <research> (quoted from their own website)
  first, then their trade, company, location or notes. Use research quotes as they are written;
  never embellish them or guess at things the page didn't say. With nothing specific, open with
  the plain problem their trade has; never fake familiarity.
  Never "I hope this finds you well", never "I came across your profile".
- One problem they plausibly have, in their words. One sentence on how Pretzel fixes it.
- One low-friction ask: a yes/no question or "want me to send the 2-minute walkthrough?".
- Never invent customers, numbers, case studies, discounts or deadlines. No fake urgency.
{NUMBERS_RULE}
- Subject: honest and short, never "Re:" or "Fwd:" on a first email.
- Follow-ups (touch 2+): shorter (under 60 words), add one new angle or useful detail, never guilt-trip.
- Existing Pretzel.io users on the free plan: speak to them as users, offer help getting more out
  of it and the upgrade that fits.
- Do not add a signature, postal address or unsubscribe line; the system appends them.
{_custom(c.customInstructions)}"""


def _first_email_angle(lead: Dict[str, Any]) -> str:
    """The opening for a lead's first email. A redraft keeps the one already chosen, so each lead is
    one decision (and one result), however many times the draft is rewritten; unless that opening
    has since been suspended for opt-outs, in which case it's chosen again."""
    from app.agents import learning

    angles = list(learning.ANGLES)
    current = lead.get("outreachAngle")
    if current in learning.live_arms("email_angle", angles):
        return current
    # Rotation when learning is off or paused: spread by lead, stable across redrafts and restarts.
    spread = int(hashlib.sha256(str(lead.get("id")).encode()).hexdigest(), 16) % len(angles)
    angle = learning.choose("email_angle", angles, lambda: angles[spread])
    lead.update(outreachAngle=angle, outreachAngleAt=store.now().isoformat())
    return angle


async def draft_email(lead: Dict[str, Any], *, instructions: Optional[str] = None,
                      c: Optional[LeadgenConfig] = None) -> Dict[str, Any]:
    from app.agents.runtime import _require_enabled, working

    c = c or cfg()
    _require_enabled(c, "leadgen")
    if not lead.get("email"):
        raise AgentRuntimeError("This lead has no email address", 422)
    if is_suppressed(lead["email"]):
        raise AgentRuntimeError("This address opted out; it can't be emailed", 409)
    if any(m["leadId"] == lead["id"] and m.get("outcomeUnknown") for m in MESSAGES):
        raise AgentRuntimeError("An earlier email to this lead may have gone out (send interrupted); "
                                "the agent is checking Gmail's Sent folder first", 409)
    from app.agents import exemplars, learning, research

    history = _history(lead)
    touch = len(history) + 1
    llm = get_llm()
    # Only pick an opening when Claude will write the email: the template ignores it, and a choice
    # nobody follows would count as a try with no result.
    angle = (_first_email_angle(lead) if llm.available else None) if touch == 1 else lead.get("outreachAngle")
    async with working(store.ROUTING["lead_outreach"]):
        if llm.available:
            if touch == 1 and c.outreach.researchLeads and research.enabled():
                await research.research_lead(lead)
            found = research.context(lead)
            past = "\n\n".join(f"[Touch {m['touch']}, sent {m.get('sentAt', '')[:10]}]\nSubject: {m['subject']}\n{m['body']}"
                               for m in history)
            prompt = (exemplars.email(touch, exclude_lead=lead["id"])
                      + f"<lead>\n{_lead_context(lead)}\n</lead>\n\n"
                      + (f"<research>\n{found}\n</research>\n\n" if found else "")
                      + (f"<already_sent>\n{past}\n</already_sent>\n\n" if past else "")
                      + (f"Opening approach: {learning.ANGLES[angle]}\n\n" if touch == 1 and angle in learning.ANGLES
                         else "")
                      + (f"Operator guidance: {instructions}\n\n" if instructions else "")
                      + (f"Write touch {touch} (a follow-up in the same thread; no reply yet)." if history
                         else "Write the first email."))
            result = await llm.generate(system=sales_system(c), prompt=prompt, max_tokens=1500,
                                        model=c.model, effort=c.outreach.draftEffort, json_schema=EMAIL_SCHEMA,
                                        purpose="sales.email")
            data = result.data or {}
            source, model, run_id = result.source, result.model, result.run_id
        else:
            first = (lead.get("name") or "there").split()[0]
            data = {"subject": f"quick question for {lead.get('company') or first}",
                    "body": f"Hi {first},\n\nDo change orders and job updates still live across texts and email "
                            f"at {lead.get('company') or 'your company'}? Pretzel keeps each project's messages, "
                            "documents and budget in one place.\n\nWorth a 2-minute look?"}
            source, model, run_id = "template", None, ""
    subject = (data.get("subject") or "").strip()[:120]
    if touch > 1 and history:
        first_subject = history[0]["subject"]
        subject = first_subject if first_subject.lower().startswith("re:") else f"Re: {first_subject}"
    msg = {"id": _id("om"), "leadId": lead["id"], "to": norm_email(lead["email"]), "toName": lead.get("name"),
           "touch": touch, "subject": subject, "body": (data.get("body") or "").strip()[:5000],
           "status": "draft", "source": source, "model": model, "runId": run_id, "createdAt": store.now().isoformat(),
           "researched": (lead.get("research") or {}).get("status") == "ok",
           "angle": angle if source == "claude" else None,  # template output didn't follow it
           "factsVersion": facts.version(),
           "threadId": history[-1].get("threadId") if history else None,
           "originalSubject": subject, "originalBody": (data.get("body") or "").strip()[:5000]}
    from app.agents import review  # rules always; the Claude reviewer here only in shadow mode
    await review.review_email(msg, lead, c, history,
                              critic_on=review.shadow_mode() and source == "claude" and c.outreach.sendMode != "auto")
    # One open draft per lead: a new draft replaces an unsent one.
    replaced = [m for m in MESSAGES if m["leadId"] == lead["id"] and m["status"] in ("draft", "approved")]
    first = next((m for m in reversed(replaced) if m["status"] == "draft" and int(m.get("touch") or 1) == touch
                  and not m.get("humanDecision") and m.get("originalBody") is not None), None)
    if first:
        # Asking for a rewrite is a verdict on the earlier draft: measure the approval against the
        # agent's first attempt, so "redraft twice, then approve" counts as edited, not unedited.
        msg.update(originalSubject=first["originalSubject"], originalBody=first["originalBody"],
                   redrafts=int(first.get("redrafts") or 0) + 1)
    for m in replaced:
        m.update(status="cancelled", error="replaced by a newer draft")
    MESSAGES.insert(0, msg)
    lead["updatedAt"] = store.now().isoformat()
    store.log_activity(store.ROUTING["lead_outreach"], f"Drafted email (touch {touch})",
                       f"{lead.get('name')} — {lead.get('company') or lead['email']}")
    persist()
    return msg


# ════════════════════════════════════════════════════════════
# SENDING
# ════════════════════════════════════════════════════════════

def _today() -> str:
    return store.now().date().isoformat()


def sent_today() -> int:
    return int(STATE["sentByDay"].get(_today(), 0))


def send_blockers(c: Optional[LeadgenConfig] = None) -> List[str]:
    """Reasons nothing can be sent right now (empty = good to go)."""
    c = c or cfg()
    out = []
    breaker = STATE.get("breaker")
    if breaker:
        out.append(f"Sending is paused: {breaker.get('reason')}. Check the list and copy, then reset it "
                   "(Leads → Outreach → Mailbox health)")
    # The opt-out list and daily send cap live in this file. Without persistent storage
    # a redeploy forgets who unsubscribed and resets the cap, so people who opted out would
    # be emailed again (a CAN-SPAM violation). Refuse to send rather than risk it.
    if not _file.persistent() and os.getenv("ALLOW_EPHEMERAL_SALES_STATE", "").lower() not in ("1", "true", "yes"):
        out.append(
            "Sales state isn't on persistent storage: mount a volume and set AGENT_CONFIG_PATH (or SALES_STATE_PATH) "
            "so opt-outs and the daily send cap survive redeploys"
        )
    if not gmail_tickets.configured():
        out.append("Gmail isn't connected (GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET / GMAIL_REFRESH_TOKEN)")
    elif gmail_tickets.STATUS.get("canSend") is False:
        out.append("The Gmail token can only read mail: re-authorize it with the gmail.send scope")
    if not c.outreach.postalAddress.strip():
        out.append("Add your postal address in Settings → Lead Gen Agent → Cold email outreach (required in every commercial email by CAN-SPAM)")
    if not public_base_url():
        out.append("Set PUBLIC_API_URL so unsubscribe links work")
    return out


def in_send_window(c: Optional[LeadgenConfig] = None, at: Optional[dt.datetime] = None) -> bool:
    c = c or cfg()
    at = at or store.now()
    return at.weekday() in c.outreach.sendDays and at.hour in c.outreach.sendHoursUtc


def compose(msg: Dict[str, Any], c: LeadgenConfig) -> EmailMessage:
    unsub = unsubscribe_url(msg["to"])
    footer = [c.outreach.signature.strip()] if c.outreach.signature.strip() else []
    footer += ["--", c.outreach.postalAddress.strip()]
    if unsub:
        footer.append(f"Not a fit? Unsubscribe in one click: {unsub}")
    # Long unfolded lines allowed: the default policy would RFC 2047-encode the long
    # List-Unsubscribe URL, which mail clients then can't parse.
    email = EmailMessage(policy=email_policy.SMTP.clone(max_line_length=998))
    email["To"] = formataddr((msg.get("toName") or "", msg["to"]))
    sender = os.getenv("OUTREACH_FROM", "").strip()
    if sender:
        email["From"] = sender if "<" in sender else formataddr((c.outreach.fromName, sender))
    email["Subject"] = msg["subject"]
    if unsub:
        mailto = os.getenv("OUTREACH_UNSUBSCRIBE_MAILTO", "").strip()
        email["List-Unsubscribe"] = f"<{unsub}>" + (f", <mailto:{mailto}?subject=unsubscribe>" if mailto else "")
        email["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    if msg.get("inReplyTo"):
        email["In-Reply-To"] = msg["inReplyTo"]
        email["References"] = msg["inReplyTo"]
    email.set_content(msg["body"].rstrip() + "\n\n" + "\n".join(footer) + "\n")
    return email


def _send_blocking(raw: str, thread_id: Optional[str]) -> Dict[str, Any]:
    body: Dict[str, Any] = {"raw": raw}
    if thread_id:
        body["threadId"] = thread_id
    sent = gmail_tickets._send_blocking(body)
    try:  # our Message-ID, so follow-ups thread in the recipient's mail client too
        meta = gmail_tickets._build_service().users().messages().get(
            userId="me", id=sent["id"], format="metadata", metadataHeaders=["Message-ID"]).execute()
        headers = {h["name"].lower(): h["value"] for h in meta.get("payload", {}).get("headers", [])}
        sent["messageIdHeader"] = headers.get("message-id")
    except Exception as exc:
        logger.info("Could not read Message-ID of sent outreach: %s", exc)
    return sent


def approve(msg_id: str, *, subject: Optional[str] = None, body: Optional[str] = None, by: str) -> Dict[str, Any]:
    from app.agents import autonomy

    msg = get_message(msg_id)
    if msg["status"] not in ("draft", "failed"):
        raise AgentRuntimeError(f"Message is {msg['status']}", 409)
    if by in autonomy.AGENT_APPROVERS and (cfg().outreach.sendMode != "auto" or STATE.get("breaker")):
        # Read fresh: a kill switch (or a breaker trip) during this tick's drafting must win.
        raise AgentRuntimeError("Auto send is off or sending is paused; the draft waits for a person", 409)
    judged = msg["status"] in autonomy.JUDGEABLE
    if msg.get("outcomeUnknown"):
        raise AgentRuntimeError("This email may already have gone out. The agent is checking Gmail's Sent folder; "
                                "it can be approved again once that's settled", 409)
    if is_suppressed(msg["to"]):
        raise AgentRuntimeError("The recipient opted out", 409)
    if subject is not None:
        msg["subject"] = subject.strip()[:200]
    if body is not None:
        msg["body"] = body.strip()[:5000]
    if not msg["subject"] or not msg["body"]:
        raise AgentRuntimeError("Subject and body are required", 422)
    msg.update(status="approved", approvedBy=by, approvedAt=store.now().isoformat(), error=None)
    if judged:
        autonomy.record(msg, autonomy.email_text(msg.get("originalSubject"), msg.get("originalBody")),
                        autonomy.email_text(msg["subject"], msg["body"]), outcome="approved", by=by)
    persist()
    return msg


def reject(msg_id: str, *, by: str = "Operator") -> Dict[str, Any]:
    from app.agents import autonomy

    msg = get_message(msg_id)
    if msg["status"] not in ("draft", "approved", "failed"):
        raise AgentRuntimeError(f"Message is {msg['status']}", 409)
    judged = msg["status"] in autonomy.JUDGEABLE and not msg.get("sentAt")
    msg["status"] = "cancelled"
    if judged:
        autonomy.record(msg, None, None, outcome="rejected", by=by)
    persist()
    return msg


def get_message(msg_id: str) -> Dict[str, Any]:
    msg = next((m for m in MESSAGES if m["id"] == msg_id), None)
    if msg is None:
        raise KeyError(msg_id)
    return msg


_IN_FLIGHT: set = set()  # message ids being sent right now (claimed before the first await)


async def send_message(msg: Dict[str, Any], *, force_window: bool = False) -> Dict[str, Any]:
    """Send one approved message now. Enforces opt-outs, compliance and the daily cap.

    The loop and "Run now" / "Send now" can overlap: a message is claimed synchronously so
    two callers can never both send it, and every check is repeated after the last await.
    """
    if msg["id"] in _IN_FLIGHT:
        raise AgentRuntimeError("This message is already being sent", 409)
    _IN_FLIGHT.add(msg["id"])
    try:
        return await _send_message(msg, force_window=force_window)
    finally:
        _IN_FLIGHT.discard(msg["id"])


def _send_checks(msg: Dict[str, Any], c: LeadgenConfig) -> None:
    if msg["status"] != "approved":
        raise AgentRuntimeError(f"Only approved messages are sent (this one is {msg['status']})", 409)
    blockers = send_blockers()  # fresh: the breaker or the kill switch may have tripped meanwhile
    if blockers:
        raise AgentRuntimeError("Can't send: " + "; ".join(blockers), 503)
    if is_suppressed(msg["to"]):
        msg.update(status="cancelled", error="recipient opted out")
        persist()
        raise AgentRuntimeError("The recipient opted out", 409)
    if sent_today() >= c.outreach.dailyCap:
        raise AgentRuntimeError(f"Daily cap reached ({c.outreach.dailyCap}); it resets at 00:00 UTC", 429)


async def _send_message(msg: Dict[str, Any], *, force_window: bool = False) -> Dict[str, Any]:
    c = cfg()
    if msg["status"] != "approved":
        raise AgentRuntimeError(f"Only approved messages are sent (this one is {msg['status']})", 409)
    blockers = send_blockers(c)
    if blockers:
        raise AgentRuntimeError("Can't send: " + "; ".join(blockers), 503)
    if is_suppressed(msg["to"]):
        msg.update(status="cancelled", error="recipient opted out")
        persist()
        raise AgentRuntimeError("The recipient opted out", 409)
    if sent_today() >= c.outreach.dailyCap:
        raise AgentRuntimeError(f"Daily cap reached ({c.outreach.dailyCap}); it resets at 00:00 UTC", 429)
    if not force_window and not in_send_window(c):
        raise AgentRuntimeError("Outside the send window (Sales settings: send hours/days)", 409)
    lead = store.LEADS.get(msg["leadId"]) or {}
    prev = _history(lead) if lead else []
    if prev:
        msg["threadId"] = msg.get("threadId") or prev[-1].get("threadId")
        msg["inReplyTo"] = prev[-1].get("messageIdHeader")
    if prev and lead.get("stage") == "contacted" and (lead.get("sequence") or {}).get("threadId"):
        # Sequence follow-ups only. A person answering a prospect who already replied
        # (stage "responded") is a conversation, not a follow-up, and isn't held back.
        await _confirm_no_reply(lead, msg)
        _send_checks(msg, c)  # an opt-out, a reject or another send may have landed meanwhile
    raw = base64.urlsafe_b64encode(compose(msg, c).as_bytes()).decode()
    msg.update(status="sending", sendingAt=store.now().isoformat())
    persist()
    try:
        sent = await asyncio.to_thread(_send_blocking, raw, msg.get("threadId"))
    except gmail_tickets.GmailSendError as exc:
        if exc.status_code == 403:
            gmail_tickets.STATUS["canSend"] = False
        msg.update(status="failed", error=str(exc))
        spend.event("outcome", itemId=msg.get("id"), runId=msg.get("runId"), result="send_failed", channel="cold_email")
        if getattr(exc, "ambiguous", False):
            # A timeout or 5xx can come after Gmail accepted it: keep the lead blocked until
            # reconcile_unknown() has looked in the Sent folder, or a retry could send it twice.
            msg.update(outcomeUnknown=True,
                       error=f"{exc} — it may have gone out; the agent checks Gmail's Sent folder before retrying")
        persist()
        raise AgentRuntimeError(str(exc), exc.status_code) from exc
    _record_sent(msg, sent, c)
    return msg


async def _confirm_no_reply(lead: Dict[str, Any], msg: Dict[str, Any]) -> None:
    """A follow-up only goes out after a fresh look at the thread. Raises if it must not be sent.

    Can't look (Gmail error, account unknown): 503, so the send is retried later rather than
    risk emailing someone who already answered, or asked us to stop.
    """
    own = await _own_account()
    if not own:
        raise AgentRuntimeError("Can't confirm the prospect hasn't replied yet (Gmail account unknown); will retry", 503)
    try:
        inbound = await _inbound(lead, own)
    except Exception as exc:  # noqa: BLE001
        if getattr(getattr(exc, "resp", None), "status", None) == 404:
            # The thread is gone (deleted, or a different Gmail account is connected): this
            # follow-up can never be checked, so it stops being retried and waits for a person.
            msg.update(status="failed", error="The email thread no longer exists in Gmail; check this lead by hand")
            persist()
            raise AgentRuntimeError("Thread not found in Gmail; follow-up held for a person", 409) from exc
        # One unreadable thread must not stall every other send: per-message error, retried later.
        raise AgentRuntimeError(f"Couldn't check the thread for a reply before the follow-up; will retry ({exc})",
                                424) from exc
    lead["replyCheckedAt"] = store.now().isoformat()
    if not inbound:
        return
    category = await handle_inbound(lead, inbound)
    if msg["status"] == "approved":  # e.g. classified as a reply but the message wasn't open
        msg.update(status="cancelled", error=f"prospect wrote back ({category}) before the follow-up went out")
    persist()
    raise AgentRuntimeError(f"Not sent: the prospect wrote back ({category.replace('_', ' ')})", 409)


def _record_sent(msg: Dict[str, Any], sent: Dict[str, Any], c: LeadgenConfig) -> None:
    lead = store.LEADS.get(msg["leadId"]) or {}
    now = store.now()
    msg.update(status="sent", sentAt=now.isoformat(), gmailId=sent.get("id"),
               threadId=sent.get("threadId") or msg.get("threadId"),
               messageIdHeader=sent.get("messageIdHeader"), error=None, outcomeUnknown=False)
    if msg.get("threadId"):
        gmail_tickets.outreach_threads.add(msg["threadId"])
    spend.event("outcome", itemId=msg.get("id"), runId=msg.get("runId"), result="sent", channel="cold_email")
    STATE["sentByDay"][_today()] = sent_today() + 1
    STATE["sentByDay"] = dict(sorted(STATE["sentByDay"].items())[-60:])
    if lead:
        seq = lead.setdefault("sequence", {"touch": 0})
        gaps = c.outreach.followUpDays
        seq.update(touch=msg["touch"], threadId=msg.get("threadId"),
                   nextAt=(now + dt.timedelta(days=gaps[msg["touch"] - 1])).isoformat()
                   if msg["touch"] - 1 < len(gaps) else None)
        lead["lastContactedAt"] = now.isoformat()
        if int(msg.get("touch") or 1) == 1 and msg.get("angle") and not lead.get("firstEmail"):
            # What learning reads: kept on the lead because the message log is trimmed.
            lead["firstEmail"] = {"angle": msg["angle"], "sentAt": now.isoformat(), "messageId": msg["id"]}
        if lead.get("stage") in ("discovered", "qualified"):
            lead["stage"] = "contacted"
    store.log_activity(store.ROUTING["lead_outreach"], f"Sent email (touch {msg['touch']})",
                       f"{msg.get('toName') or msg['to']} — {msg['subject'][:50]}", "Sent", "emerald")
    persist()


# ════════════════════════════════════════════════════════════
# REPLIES, BOUNCES, OPT-OUTS
# ════════════════════════════════════════════════════════════

def _thread_inbound_blocking(thread_id: str, own: str) -> List[Dict[str, str]]:
    thread = gmail_tickets._build_service().users().threads().get(
        userId="me", id=thread_id, format="metadata", metadataHeaders=["From", "Subject"]).execute()
    out = []
    for m in thread.get("messages", []):
        headers = {h["name"].lower(): h["value"] for h in m.get("payload", {}).get("headers", [])}
        sender = headers.get("from", "")
        if own and own in sender.lower():
            continue
        out.append({"from": sender, "snippet": m.get("snippet", ""), "id": m.get("id", "")})
    return out


async def _own_account() -> str:
    """The Gmail account we send from, lowercased; "" while it isn't known yet.

    The first tick after a restart runs before anything has told us which account we send
    from. Without it our own sent message looks like a reply and every contacted lead would
    be marked "responded" (sequences stop, follow-ups cancel), so callers must wait for it.
    """
    own = (gmail_tickets.STATUS.get("account") or os.getenv("OUTREACH_FROM", "")).lower()
    if own:
        return own
    try:
        await gmail_tickets.sync(force=True)
    except Exception as exc:  # noqa: BLE001 - best effort; the caller bails out if still unknown
        logger.info("could not learn the Gmail account for reply checks: %s", exc)
    return (gmail_tickets.STATUS.get("account") or "").lower()


async def _inbound(lead: Dict[str, Any], own: str) -> List[Dict[str, str]]:
    """Messages in the lead's thread that we didn't send and haven't handled yet."""
    sender = os.getenv("OUTREACH_FROM", "").lower()
    inbound = await asyncio.to_thread(_thread_inbound_blocking, lead["sequence"]["threadId"], own)
    seen = set(lead.get("seenReplyIds") or [])
    return [m for m in inbound if not (sender and sender in m["from"].lower())
            and not (m.get("id") and m["id"] in seen)]


# ── Reply classification ─────────────────────────────────────
# Regex decides bounces and opt-outs (a hard override: no model can talk us out of honouring an
# opt-out). Claude sorts the rest, so an out-of-office or a "no thanks" isn't counted as interest.
# Fallback only (the model decides when it's up): unmistakable auto-reply markers, nothing a
# person might write ("I'll be back in touch", "back in the office Monday") so unsure stays neutral.
OOO_RE = re.compile(
    r"\b(automatic reply|auto[- ]?reply|autoreply|out of (the )?office|this is an automated (message|response))\b",
    re.I)
REPLY_CLASSES = ("positive", "neutral", "negative", "ooo", "opt_out", "bounce")
COUNTED_REPLIES = {"positive", "neutral"}  # what sales_replies and replyRate count
OOO_PAUSE_DAYS = 7
REPLY_CLASSIFIER_MODEL = os.getenv("REPLY_CLASSIFIER_MODEL", "claude-haiku-5-5")
REPLY_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": ["positive", "neutral", "negative", "ooo", "opt_out"]},
        "reason": {"type": "string", "description": "One short sentence"},
    },
    "required": ["category", "reason"],
    "additionalProperties": False,
}
REPLY_SYSTEM = (
    "You sort replies to a B2B cold email from Project Pretzel (construction project management software). "
    "positive: interested, asks a question, wants info, a demo or a call, or refers us to the right person. "
    "neutral: a human reply that is neither interest nor a refusal (e.g. 'what is this?', 'maybe later'). "
    "negative: declines or is not interested, but does not ask to stop emails. "
    "ooo: an automatic out-of-office, vacation or auto-acknowledgement message, not written by a person. "
    "opt_out: asks not to be contacted again, in any wording. When unsure between opt_out and negative, "
    "choose opt_out."
)


REPLY_PRECEDENCE = ("bounce", "opt_out", "negative", "positive", "neutral", "ooo")


async def _classify_one(m: Dict[str, str]) -> Tuple[str, str]:
    if BOUNCE_RE.search(m["from"]):
        return "bounce", "delivery failure"
    text = m.get("snippet") or ""
    if OPT_OUT_RE.search(text):
        return "opt_out", "asked to stop"
    llm = get_llm()
    if llm.available:
        try:
            result = await llm.generate(system=REPLY_SYSTEM, prompt=f"<reply>\n{text[:3000]}\n</reply>",
                                        max_tokens=300, model=REPLY_CLASSIFIER_MODEL, effort="low",
                                        json_schema=REPLY_SCHEMA,
                                        purpose="sales.classify_reply", essential=True)
            category = (result.data or {}).get("category")
            if category in REPLY_CLASSES:
                return category, str((result.data or {}).get("reason") or "")[:200]
        except AgentRuntimeError as exc:
            logger.info("reply classification failed, using rules: %s", exc)
    if OOO_RE.search(text):
        return "ooo", "looks like an automatic out-of-office"
    # Unsure: treat it as a person answering. The sequence stops and someone looks at it,
    # which is the safe side (a wrongly stopped sequence costs one follow-up, not the domain).
    return "neutral", "reply not classified"


async def classify_reply(inbound: List[Dict[str, str]]) -> Tuple[str, str]:
    """(category, reason) for new inbound messages in an outreach thread.

    Each message is sorted on its own and the strongest outcome wins, so a real answer that
    arrives next to an out-of-office is never hidden by it.
    """
    results = [await _classify_one(m) for m in inbound]
    return min(results, key=lambda r: REPLY_PRECEDENCE.index(r[0]))


def _cancel_open(lead: Dict[str, Any], why: str) -> None:
    for m in MESSAGES:
        if m["leadId"] == lead["id"] and m["status"] in ("draft", "approved"):
            m.update(status="cancelled", error=why)


async def handle_inbound(lead: Dict[str, Any], inbound: List[Dict[str, str]]) -> str:
    """Act on new messages in a lead's thread. Returns the reply category."""
    category, reason = await classify_reply(inbound)
    now = store.now()
    text = " ".join(m["snippet"] for m in inbound)
    agent = store.ROUTING["lead_outreach"]
    seen = list(lead.get("seenReplyIds") or [])
    lead["seenReplyIds"] = (seen + [m["id"] for m in inbound if m.get("id") and m["id"] not in seen])[-20:]
    lead.update(lastReplyClass=category, lastReplyReason=reason)
    spend.event("outcome", leadId=lead.get("id"), result=f"reply_{category}", channel="cold_email")
    seq = lead.get("sequence") or {}
    if category == "bounce":
        suppress(lead["email"], "bounced")
        lead["stage"] = "lost"
        store.log_activity(agent, "Email bounced", lead["email"], "Bounced", "red")
    elif category == "opt_out":
        suppress(lead["email"], "asked to stop")
        store.log_activity(agent, "Prospect opted out", lead["email"], "Opt-out", "slate")
    elif category == "ooo":
        # Not a reply: the sequence pauses until they're likely back, then carries on.
        resume = now + dt.timedelta(days=OOO_PAUSE_DAYS)
        current = _parse_ts(seq.get("nextAt"))
        if current is not None:  # None: the sequence is already finished
            seq["nextAt"] = max(resume, current).isoformat()
        _cancel_open(lead, "out-of-office reply: the follow-up waits until they're back")
        store.log_activity(agent, f"Out-of-office from {lead.get('name') or lead['email']}", text[:80], "Paused", "slate")
    elif category == "negative":
        lead.update(stage="lost", lostReason="declined", declinedAt=now.isoformat(), lastReply=text[:500])
        seq.update(nextAt=None, stoppedReason="declined")
        _cancel_open(lead, "prospect declined")
        store.log_activity(agent, f"{lead.get('name') or lead['email']} declined", text[:80], "Declined", "slate")
    else:  # positive / neutral: a person answered, so we stop and a human picks it up
        lead.update(stage="responded", repliedAt=now.isoformat(), lastReply=text[:500])
        seq.update(nextAt=None, stoppedReason="replied")
        _cancel_open(lead, "prospect replied")
        store.log_activity(agent, f"Reply from {lead.get('name')}", text[:80],
                           "Interested" if category == "positive" else "Replied", "emerald")
    if seq:
        lead["sequence"] = seq
    return category


def _check_order(lead: Dict[str, Any], soon: dt.datetime) -> Tuple[int, str]:
    """Leads whose follow-up is due within a day first, then the ones checked longest ago."""
    due = _parse_ts((lead.get("sequence") or {}).get("nextAt"))
    return (0 if due is not None and due <= soon else 1, lead.get("replyCheckedAt") or "")


async def check_replies(limit: int = MAX_REPLY_CHECKS_PER_TICK) -> int:
    """Classify new replies in outreach threads: stop, pause or suppress the sequence accordingly.

    Leads with a follow-up coming up are checked first, and the rest in rotation, so a prospect
    who answered is never sent the next touch just because newer sends crowded them out.
    """
    if not gmail_tickets.configured():
        return 0
    own = await _own_account()
    if not own:
        return 0
    now = store.now()
    active = [l for l in store.LEADS.values()
              if l.get("stage") == "contacted" and (l.get("sequence") or {}).get("threadId")]
    active.sort(key=lambda l: _check_order(l, now + dt.timedelta(days=1)))
    # Due follow-ups first, but a few slots always rotate through the rest, so replies from
    # leads that aren't due yet are still counted on time when many follow-ups are due at once.
    due = [l for l in active if _check_order(l, now + dt.timedelta(days=1))[0] == 0]
    rotation = [l for l in active if l not in due]
    keep = max(0, min(len(rotation), ROTATION_SLOTS))
    batch = (due[:limit - keep] + rotation)[:limit]
    changed = 0
    checked = 0
    for lead in batch:
        try:
            inbound = await _inbound(lead, own)
        except Exception as exc:
            logger.info("reply check failed for %s: %s", lead["id"], exc)
            continue
        lead["replyCheckedAt"] = now.isoformat()
        checked += 1
        if inbound:
            await handle_inbound(lead, inbound)
            changed += 1
    if checked:
        persist()
    return changed


# ── Sends interrupted by a restart ───────────────────────────

RECONCILE_MIN_AGE_MINUTES = 15


def _sent_search_blocking(to: str, after_epoch: int) -> List[Dict[str, Any]]:
    res = gmail_tickets._build_service().users().messages().list(
        userId="me", q=f"in:sent to:{to} after:{after_epoch}", maxResults=5).execute()
    return res.get("messages", []) or []


async def reconcile_unknown(limit: int = 10) -> int:
    """Settle emails whose send was interrupted: look in Gmail's Sent folder for them.

    Found: recorded as sent (the sequence carries on). Not found: marked safe to send again.
    Gmail unreachable: left as is, and the lead stays blocked (never risk a double send).
    """
    pending = [m for m in MESSAGES if m["status"] == "failed" and m.get("outcomeUnknown")]
    if not pending or not gmail_tickets.configured():
        return 0
    known = {m.get("gmailId") for m in MESSAGES if m.get("gmailId")}
    settled = 0
    for msg in pending[:limit]:
        since = _parse_ts(msg.get("sendingAt") or msg.get("approvedAt") or msg.get("createdAt")) or store.now()
        try:
            found = await asyncio.to_thread(_sent_search_blocking, msg["to"], int(since.timestamp()) - 120)
        except Exception as exc:  # noqa: BLE001
            logger.info("could not check Sent for %s: %s", msg["id"], exc)
            continue
        hit = next((f for f in found if f.get("id") and f["id"] not in known), None)
        if not hit and store.now() - since < dt.timedelta(minutes=RECONCILE_MIN_AGE_MINUTES):
            continue  # Gmail search can lag a fresh send; don't call it "not sent" yet
        if hit:
            _record_sent(msg, {"id": hit["id"], "threadId": hit.get("threadId")}, cfg())
            msg["reconciled"] = "found in Gmail's Sent folder after a restart"
            known.add(hit["id"])
        else:
            msg.update(outcomeUnknown=False, reconciled="not in Gmail's Sent folder",
                       error="Interrupted before it went out (not in Gmail's Sent folder); safe to send again")
        settled += 1
    if settled:
        persist()
    return settled


# ════════════════════════════════════════════════════════════
# THE LOOP
# ════════════════════════════════════════════════════════════

def _has_open_message(lead: Dict[str, Any]) -> bool:
    return any(m["leadId"] == lead["id"] and (m["status"] in ("draft", "approved", "sending")
                                              or (m["status"] == "failed" and m.get("outcomeUnknown")))
               for m in MESSAGES)


def _eligible(lead: Dict[str, Any]) -> bool:
    return bool(lead.get("email")) and not lead.get("unsubscribed") and not is_suppressed(lead["email"])


async def tick(force: bool = False) -> Dict[str, Any]:
    """One pass: replies → scoring → drafting → sending. `force` ignores enabled + send window."""
    from app.agents import runtime

    c = cfg()
    o = c.outreach
    STATE["lastRunAt"] = store.now().isoformat()
    result: Dict[str, Any] = {"reconciled": 0, "replies": 0, "scored": 0, "drafted": 0, "sent": 0, "errors": []}

    def done(extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        result.update(extra or {})
        STATE["lastResult"] = result
        persist()
        return result

    if not force and not (c.enabled and o.enabled):
        return done({"skipped": "outreach is off (Sales settings)"})

    result["reconciled"] = await reconcile_unknown()
    result["replies"] = await check_replies()
    from app.agents import deliverability, notify

    tripped = deliverability.evaluate()
    if tripped:
        result["breaker"] = tripped
        await notify.alert(f"breaker:{tripped['trippedAt']}", "Cold email sending is paused",
                           f"{tripped['reason']}. Sending stays off until you reset it (Leads → Outreach).",
                           severity="critical")

    if o.autoScore:
        unscored = [l for l in store.LEADS.values() if l.get("score") is None and _eligible(l)]
        for lead in unscored[:MAX_SCORES_PER_TICK]:
            try:
                await runtime.score_lead(lead)
                result["scored"] += 1
            except AgentRuntimeError as exc:
                result["errors"].append(f"score {lead['id']}: {exc}")
                break  # LLM trouble: don't burn the rest of the tick retrying

    if o.autoDraft:
        now = store.now()
        queue_room = max(0, o.dailyCap * 2 - sum(1 for m in MESSAGES if m["status"] in ("draft", "approved")))
        due = []
        for lead in store.LEADS.values():
            if not _eligible(lead) or _has_open_message(lead):
                continue
            seq = lead.get("sequence") or {}
            touches = seq.get("touch", 0)
            if touches == 0 and (lead.get("stage") == "qualified"
                                 or (lead.get("score") or 0) >= c.qualifyThreshold):
                due.append(lead)
            elif (lead.get("stage") == "contacted" and seq.get("nextAt")
                  and (_parse_ts(seq["nextAt"]) or now) <= now and touches < 1 + len(o.followUpDays)):
                due.append(lead)
        due.sort(key=lambda l: -(l.get("score") or 0))
        for lead in due[:min(MAX_DRAFTS_PER_TICK, queue_room)]:
            try:
                msg = await draft_email(lead, c=c)
                result["drafted"] += 1
                if o.sendMode == "auto" and msg["source"] == "claude":
                    from app.agents import review

                    verdict = await review.review_email(msg, lead, c, _history(lead), critic_on=True)
                    if verdict["passed"]:
                        approve(msg["id"], by="Sales Outreach Agent")
                    else:
                        result.setdefault("held", []).append({"messageId": msg["id"], "issues": verdict["issues"][:3]})
                        persist()
            except AgentRuntimeError as exc:
                result["errors"].append(f"draft {lead['id']}: {exc}")
                break

    blockers = send_blockers(c)
    if blockers:
        return done({"sendBlockedBy": blockers})
    if not force and not in_send_window(c):
        return done({"sendWindow": "closed"})
    approved = sorted((m for m in MESSAGES if m["status"] == "approved"), key=lambda m: m.get("approvedAt") or "")
    for msg in approved[:MAX_SENDS_PER_TICK]:
        if sent_today() >= o.dailyCap:
            result["capReached"] = True
            break
        try:
            await send_message(msg, force_window=force)
            result["sent"] += 1
        except AgentRuntimeError as exc:
            result["errors"].append(f"send {msg['id']}: {exc}")
            if exc.status_code in (403, 503):
                break
        await asyncio.sleep(0)  # yield between sends
    return done()


def status() -> Dict[str, Any]:
    c = cfg()
    counts: Dict[str, int] = {}
    for m in MESSAGES:
        counts[m["status"]] = counts.get(m["status"], 0) + 1
    stages: Dict[str, int] = {}
    for l in store.LEADS.values():
        stages[l.get("stage", "discovered")] = stages.get(l.get("stage", "discovered"), 0) + 1
    month = store.now().strftime("%Y-%m")
    sent_month = sum(v for k, v in STATE["sentByDay"].items() if k.startswith(month))
    # Only people who answered count as replies; declines, out-of-office and bounces don't.
    replies_month = sum(1 for l in store.LEADS.values() if str(l.get("repliedAt") or "").startswith(month))
    declined_month = sum(1 for l in store.LEADS.values() if str(l.get("declinedAt") or "").startswith(month))
    return {
        "enabled": c.enabled and c.outreach.enabled,
        "sendMode": c.outreach.sendMode,
        "dailyCap": c.outreach.dailyCap,
        "sentToday": sent_today(),
        "sentThisMonth": sent_month,
        "repliesThisMonth": replies_month,
        "replyRate": round(100 * replies_month / sent_month, 1) if sent_month else None,
        "declinedThisMonth": declined_month,
        "sendsOutcomeUnknown": sum(1 for m in MESSAGES if m["status"] == "failed" and m.get("outcomeUnknown")),
        "heldByReview": sum(1 for m in MESSAGES if m["status"] == "draft" and (m.get("review") or {}).get("passed") is False),
        "health": _health(),
        "messages": counts,
        "stages": stages,
        "leads": len(store.LEADS),
        "suppressed": len(SUPPRESSED),
        "blockers": send_blockers(c),
        "inSendWindow": in_send_window(c),
        "unsubscribeBase": public_base_url(),
        "gmail": {"configured": gmail_tickets.configured(), "account": gmail_tickets.STATUS.get("account"),
                  "canSend": gmail_tickets.STATUS.get("canSend")},
        "lastRunAt": STATE["lastRunAt"],
        "lastResult": STATE["lastResult"],
        "loop": STATE["loop"],
        "persistent": _file.persistent(),
    }


def _health() -> Dict[str, Any]:
    from app.agents import deliverability

    return deliverability.health()


async def _loop(interval: int) -> None:
    STATE["loop"] = True
    while True:
        try:
            await tick()
        except Exception:
            logger.exception("sales outreach tick failed")
        await asyncio.sleep(interval)


_task: Optional[asyncio.Task] = None


def start_loop() -> None:
    """OUTREACH_LOOP=false turns it off (>1 replica: POST /agents/sales/run?force=false from a cron)."""
    global _task
    if os.getenv("OUTREACH_LOOP", "true").lower() == "false" or _task is not None:
        return
    interval = max(60, int(os.getenv("OUTREACH_INTERVAL", "600")))
    _task = asyncio.get_event_loop().create_task(_loop(interval))


async def stop_loop() -> None:
    global _task
    if _task:
        _task.cancel()
        _task = None
        STATE["loop"] = False
