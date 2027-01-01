"""
Agent fleet API.

Route order matters: FastAPI matches in declaration order, so every static path
(/overview, /runtime, /vault, /support/..., /leads/..., /social/..., /settings/...)
is declared BEFORE the catch-all /{agent_type} and /{agent_id}/... routes.
(Previously /{agent_type} sat above /vault and swallowed it with a 400.)
"""
from typing import Any, Dict, List, Optional

import asyncio
import datetime as dt
import uuid
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from pydantic import ValidationError

from app.agents import (x_oauth, campaigns, engagement, gmail_tickets, integrations, linkedin_comments, orchestrator,
                        runtime, sales_ops, social_ops, store, vault_state)
from app.agents.publisher import get_publisher
from app.auth import require_admin
from app.agents.config import AGENT_KINDS, EFFORTS, MODELS
from app.agents.config import store as config_store
from app.agents.llm import AgentRuntimeError, get_llm
from app.agents.prompts import BUILDERS
from app.schemas import agents as schemas

router = APIRouter()

AGENT_TYPES = {"support", "social", "leadgen"}


def _raise(exc: AgentRuntimeError):
    raise HTTPException(status_code=exc.status_code, detail=str(exc))


# ── Request bodies ─────────────────────────────────────────

class SupportReplyRequest(BaseModel):
    instructions: Optional[str] = Field(None, max_length=2000)
    send: bool = False  # False = draft for human review (default); True = post to thread
    messages: Optional[List[Dict[str, Any]]] = None  # client transcript, if newer than server's


class SendMessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=10000)
    agentName: Optional[str] = None


class StatusRequest(BaseModel):
    status: str = Field(..., pattern="^(active|waiting|resolved|escalated)$")


class LeadContext(BaseModel):
    id: str
    model_config = {"extra": "allow"}


class ScoreRequest(BaseModel):
    lead: LeadContext


class OutreachRequest(BaseModel):
    lead: LeadContext
    channel: str = Field("email", pattern="^(email|twitter|linkedin|reddit|dm)$")
    instructions: Optional[str] = Field(None, max_length=2000)


class GeneratePostRequest(BaseModel):
    brief: str = Field("", max_length=4000)
    platforms: List[str] = ["twitter"]
    postType: str = "educational"
    campaignId: Optional[str] = None


class ApprovePostRequest(BaseModel):
    scheduledFor: Optional[dt.datetime] = None  # None = next free posting slot
    publishNow: bool = False
    variants: Optional[Dict[str, str]] = None   # operator edits, per platform


class LeadStageUpdate(BaseModel):
    stage: str


# ════════════════════════════════════════════════════════════
# FLEET & RUNTIME
# ════════════════════════════════════════════════════════════

@router.get("/runtime")
async def get_runtime_status():
    """Is the LLM wired up? The UI shows this so template output is never mistaken for live."""
    return get_llm().status()


@router.get("/overview")
async def get_agents_overview():
    """The command center: roster, real counts from every engine, and the activity feed."""
    agents = store.AGENTS
    counts = {s: sum(1 for a in agents if a["status"] == s) for s in ("online", "busy", "warning", "error")}
    week_ago = (store.now() - dt.timedelta(days=7)).isoformat()
    posts = store.POSTS
    sales = sales_ops.status()
    social_cfg = config_store.get("social")
    goal = orchestrator.STATE.get("goal")
    return {
        "agents": agents,
        "summary": {"total": len(agents), **counts},
        "recent_activity": [store.serialize_activity(a) for a in store.ACTIVITIES[:20]],
        "runtime": get_llm().status(),
        "kpis": {
            "openTickets": sum(1 for c in store.CONVERSATIONS.values() if c.get("status") in ("active", "waiting")),
            "escalatedTickets": sum(1 for c in store.CONVERSATIONS.values() if c.get("status") == "escalated"),
            "ticketSource": gmail_tickets.source_status()["source"],
            "postsAwaitingApproval": sum(1 for p in posts if p.get("status") in ("draft", "needs_review")),
            "postsScheduled": sum(1 for p in posts if p.get("status") in ("scheduled", "publishing")),
            "postsPublishedWeek": sum(1 for p in posts if p.get("status") == "published"
                                      and str(p.get("publishedAt") or "") >= week_ago),
            "activeCampaigns": sum(1 for c in store.CAMPAIGNS if c.get("status") == "active"),
            "openMentions": sum(1 for i in store.ENGAGEMENT if i.get("status") in ("new", "drafted")),
            "leads": sales["leads"],
            "emailsSentToday": sales["sentToday"],
            "emailDailyCap": sales["dailyCap"],
            "emailsAwaitingApproval": sales["messages"].get("draft", 0),
            "repliesThisMonth": sales["repliesThisMonth"],
            "replyRate": sales["replyRate"],
        },
        "engines": {
            "socialAutopilot": {"on": social_cfg.enabled and social_cfg.autopilot.enabled,
                                "detail": f"{social_cfg.autopilot.postsPerWeek}/week, {social_cfg.publishMode} mode",
                                "publisher": (await get_publisher().status()).get("label")},
            "outreach": {"on": sales["enabled"], "detail": f"{sales['sentToday']}/{sales['dailyCap']} today, "
                                                           f"{sales['sendMode']} mode",
                         "blockers": sales["blockers"]},
            "orchestrator": {"on": goal is not None,
                             "detail": (f"{orchestrator.METRICS[goal['metric']].label}: target {goal['target']:g}"
                                        if goal else "no monthly goal set")},
            "engagement": {"on": engagement.configured() or linkedin_comments.configured(), "detail": engagement.STATUS.get("lastError")
                           or (f"@{engagement.STATUS.get('username')}" if engagement.configured()
                               else "LinkedIn comments only; X mentions not connected"
                               if linkedin_comments.configured() else "X mentions not connected")},
            "supportInbox": {"on": gmail_tickets.configured(), "detail": gmail_tickets.STATUS.get("account")
                             or ("Gmail not connected" if not gmail_tickets.configured() else "waiting for sync")},
        },
    }


@router.get("/activity")
async def get_activity(limit: int = 50, agent_type: Optional[str] = None):
    items = [a for a in store.ACTIVITIES if not agent_type or a["agentType"] == agent_type]
    return [store.serialize_activity(a) for a in items[: max(1, min(limit, 200))]]


# ════════════════════════════════════════════════════════════
# SUPPORT
# ════════════════════════════════════════════════════════════

@router.get("/support/source")
async def get_support_source():
    """Where conversations come from: live Gmail, or the seeded samples (and why)."""
    await gmail_tickets.sync()
    return gmail_tickets.source_status()


@router.post("/support/sync")
async def sync_support_inbox():
    """Pull from Gmail now instead of waiting for the next automatic sync."""
    await gmail_tickets.sync(force=True)
    return gmail_tickets.source_status()


@router.get("/support/conversations")
async def get_support_conversations():
    await gmail_tickets.sync()
    convs = sorted(store.CONVERSATIONS.values(), key=lambda c: c["updatedAt"], reverse=True)
    return [store.serialize_conversation(c) for c in convs]


@router.get("/support/conversations/{conv_id}")
async def get_conversation(conv_id: str):
    conv = store.CONVERSATIONS.get(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return store.serialize_conversation(conv)


@router.post("/support/conversations/{conv_id}/reply")
async def agent_reply(conv_id: str, payload: SupportReplyRequest):
    """Have the support agent draft (or send) the next reply, grounded in the vault."""
    if payload.send and gmail_tickets.is_gmail(conv_id):
        # Real customers get email only after a person has read the draft.
        raise HTTPException(status_code=409, detail="Email tickets are draft-only: review the draft, then send it.")
    gmail = gmail_tickets.is_gmail(conv_id)
    try:
        result = await runtime.support_reply(
            conv_id, instructions=payload.instructions, send=payload.send,
            # For email tickets Gmail is the transcript of record; ignore the client's copy.
            messages_override=None if gmail else payload.messages,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Conversation not found")
    except AgentRuntimeError as exc:
        _raise(exc)
    if gmail and result.get("autoEscalated"):
        gmail_tickets.set_status(store.CONVERSATIONS[conv_id], "escalated")  # survive redeploys
    return result


@router.post("/support/conversations/{conv_id}/messages")
async def post_message(conv_id: str, payload: SendMessageRequest):
    """A human (or approved draft) reply sent from the console. Email tickets go out through Gmail."""
    conv = store.CONVERSATIONS.get(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    agent_name = payload.agentName or "Operator"
    if gmail_tickets.is_gmail(conv_id):
        try:
            msg = await gmail_tickets.send_reply(conv, payload.content, agent_name)
        except gmail_tickets.GmailSendError as exc:
            raise HTTPException(status_code=exc.status_code, detail=str(exc))
        store.log_activity(store.ROUTING["support_reply"], f"Emailed {conv['ticketNumber']}",
                           f"{conv['userName']}: {payload.content[:60]}")
        return msg
    msg = store.append_message(conv, "agent", payload.content, agent_name)
    conv["unread"] = 0
    return msg


@router.post("/support/conversations/{conv_id}/status")
async def set_conversation_status(conv_id: str, payload: StatusRequest):
    conv = store.CONVERSATIONS.get(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    gmail_tickets.set_status(conv, payload.status)
    return store.serialize_conversation(conv)


@router.post("/support/escalate")
async def escalate_conversation(payload: schemas.EscalationRequest):
    conv = store.CONVERSATIONS.get(payload.conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    gmail_tickets.set_status(conv, "escalated")
    store.append_message(conv, "system", f"Escalated to a human: {payload.reason or 'no reason given'}")
    store.log_activity(store.ROUTING["support_reply"], f"Escalated {conv['ticketNumber']}",
                       payload.reason or conv["lastMessage"][:60], "Escalated", "amber")
    return {"status": "escalated", "conversation_id": payload.conversation_id}


@router.post("/support/draft-reply", response_model=schemas.DraftReplyOut)
async def draft_reply(payload: schemas.DraftReplyRequest):
    """Legacy endpoint kept for compatibility: generates a draft, ignores `content` as guidance."""
    try:
        result = await runtime.support_reply(payload.conversation_id, instructions=payload.content or None)
    except KeyError:
        raise HTTPException(status_code=404, detail="Conversation not found")
    except AgentRuntimeError as exc:
        _raise(exc)
    return schemas.DraftReplyOut(draft_id="draft-" + payload.conversation_id, content=result["reply"])


# ════════════════════════════════════════════════════════════
# LEADS
# ════════════════════════════════════════════════════════════

@router.get("/leads/pipeline")
async def get_leads_pipeline():
    leads = sorted(store.LEADS.values(), key=lambda l: (-(l.get("score") or 0), l.get("createdAt") or ""))
    return leads


class LeadImportRequest(BaseModel):
    source: str = Field(..., min_length=2, max_length=120)  # where the addresses came from (kept for compliance)
    csv: Optional[str] = Field(None, max_length=5_000_000)
    leads: Optional[List[Dict[str, Any]]] = None
    tags: List[str] = []


@router.post("/leads/import")
async def import_leads(payload: LeadImportRequest):
    """Add prospects from a CSV export (Apollo, a trade directory, a list you built) or JSON rows."""
    rows = list(payload.leads or [])
    if payload.csv:
        try:
            rows += sales_ops.parse_csv(payload.csv)
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Could not read the CSV: {exc}")
    if not rows:
        raise HTTPException(status_code=422, detail="Nothing to import: send csv or leads")
    return sales_ops.import_leads(rows, payload.source.strip(), payload.tags)


class PretzelUsersImport(BaseModel):
    limit: int = Field(200, ge=1, le=2000)
    minAgeDays: int = Field(2, ge=0, le=365)


@router.post("/leads/import/pretzel-users")
async def import_pretzel_users(payload: PretzelUsersImport):
    """Pretzel.io accounts with no paid plan become upgrade prospects."""
    rows, reason = await sales_ops.pretzel_free_users(payload.limit, payload.minAgeDays)
    if reason:
        raise HTTPException(status_code=503, detail=reason)
    return sales_ops.import_leads(rows, "Pretzel.io free account", ["existing-user"])


@router.delete("/leads/{lead_id}")
async def delete_lead(lead_id: str):
    if store.LEADS.pop(lead_id, None) is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    for m in sales_ops.MESSAGES:
        if m["leadId"] == lead_id and m["status"] in ("draft", "approved"):
            m["status"] = "cancelled"
    sales_ops.persist()
    return {"deleted": lead_id}


@router.get("/leads/sources")
async def get_lead_sources():
    sources: Dict[str, int] = {}
    for lead in store.LEADS.values():
        sources[lead.get("source", "unknown")] = sources.get(lead.get("source", "unknown"), 0) + 1
    return sources


@router.get("/leads/outreach")
async def get_outreach_drafts(lead_id: Optional[str] = None):
    return [d for d in store.OUTREACH_DRAFTS if not lead_id or d["leadId"] == lead_id]


@router.post("/leads/score")
async def score_lead(payload: ScoreRequest):
    try:
        result = await runtime.score_lead(payload.lead.model_dump())
    except AgentRuntimeError as exc:
        _raise(exc)
    sales_ops.persist()
    return result


@router.post("/leads/outreach-draft")
async def outreach_draft(payload: OutreachRequest):
    try:
        return await runtime.draft_outreach(payload.lead.model_dump(), payload.channel, payload.instructions)
    except AgentRuntimeError as exc:
        _raise(exc)


@router.patch("/leads/{lead_id}/stage")
async def update_lead_stage(lead_id: str, payload: LeadStageUpdate):
    if payload.stage not in store.STAGES:
        raise HTTPException(status_code=400, detail=f"stage must be one of {store.STAGES}")
    lead = store.upsert_lead({"id": lead_id, "stage": payload.stage})
    if payload.stage in ("responded", "meeting_scheduled", "converted", "lost"):
        (lead.get("sequence") or {}).update(nextAt=None, stoppedReason=f"moved to {payload.stage}")
    sales_ops.persist()
    return lead


# ════════════════════════════════════════════════════════════
# SALES OUTREACH (cold email sequences)
# ════════════════════════════════════════════════════════════

@router.get("/sales/status")
async def get_sales_status():
    await gmail_tickets.sync()  # learns the account + whether the token can send
    return sales_ops.status()


@router.post("/sales/run")
async def run_sales(force: bool = True):
    """Dashboard "Run now" (force=true ignores the on/off switch and send window), or a cron (force=false)."""
    return await sales_ops.tick(force=force)


@router.get("/sales/messages")
async def get_sales_messages(status: Optional[str] = None, lead_id: Optional[str] = None):
    return [m for m in sales_ops.MESSAGES
            if (not status or m["status"] == status) and (not lead_id or m["leadId"] == lead_id)][:500]


class DraftEmailRequest(BaseModel):
    instructions: Optional[str] = Field(None, max_length=2000)


@router.post("/sales/leads/{lead_id}/draft")
async def draft_sales_email(lead_id: str, payload: DraftEmailRequest):
    lead = store.LEADS.get(lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    try:
        return await sales_ops.draft_email(lead, instructions=payload.instructions)
    except AgentRuntimeError as exc:
        _raise(exc)


@router.post("/sales/leads/{lead_id}/research")
async def research_sales_lead(lead_id: str):
    """Read the lead's company website again now (otherwise cached for LEAD_RESEARCH_TTL_DAYS)."""
    from app.agents import research

    lead = store.LEADS.get(lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    if not research.enabled():
        raise HTTPException(status_code=409, detail="Lead research is off: set LEAD_RESEARCH=true on the backend")
    result = await research.research_lead(lead, force=True)
    sales_ops.persist()
    return result


class ApproveEmailRequest(BaseModel):
    subject: Optional[str] = Field(None, max_length=200)
    body: Optional[str] = Field(None, max_length=5000)
    sendNow: bool = False


@router.post("/sales/messages/{msg_id}/approve")
async def approve_sales_email(msg_id: str, payload: ApproveEmailRequest, session: dict = Depends(require_admin)):
    """Approve (queued for the next send window) or approve and send immediately."""
    try:
        msg = sales_ops.approve(msg_id, subject=payload.subject, body=payload.body,
                                by=session.get("sub") or "Operator")
        if payload.sendNow:
            msg = await sales_ops.send_message(msg, force_window=True)
    except KeyError:
        raise HTTPException(status_code=404, detail="Message not found")
    except AgentRuntimeError as exc:
        _raise(exc)
    return msg


@router.post("/sales/messages/{msg_id}/reject")
async def reject_sales_email(msg_id: str, session: dict = Depends(require_admin)):
    try:
        return sales_ops.reject(msg_id, by=session.get("sub") or "Operator")
    except KeyError:
        raise HTTPException(status_code=404, detail="Message not found")
    except AgentRuntimeError as exc:
        _raise(exc)


class SuppressRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=320)
    reason: str = Field("added by operator", max_length=200)


@router.post("/sales/suppress")
async def suppress_email(payload: SuppressRequest):
    sales_ops.suppress(payload.email, payload.reason)
    return {"suppressed": sales_ops.norm_email(payload.email)}


# ════════════════════════════════════════════════════════════
# COMPANY FACTS (grounding for every writing agent)
# ════════════════════════════════════════════════════════════

class FactsUpdate(BaseModel):
    overview: Optional[str] = Field(None, max_length=2000)
    facts: Optional[List[str]] = None
    pricing: Optional[str] = Field(None, max_length=1500)
    proofPoints: Optional[List[str]] = None
    bannedClaims: Optional[List[str]] = None


# ════════════════════════════════════════════════════════════
# LEARNING (what works: post openings, topics, cold-email openings)
# ════════════════════════════════════════════════════════════

class LearningUpdate(BaseModel):
    paused: Optional[bool] = None
    pinned: Optional[str] = Field(None, max_length=600)   # send null to unpin
    objective: Optional[str] = Field(None, max_length=40)
    reinstate: Optional[str] = Field(None, max_length=600)


@router.get("/learning")
async def get_learning():
    from app.agents import learning

    return learning.report()


@router.put("/learning/{name}")
async def put_learning(name: str, payload: LearningUpdate, session: dict = Depends(require_admin)):
    from app.agents import learning

    sent = payload.model_fields_set
    try:
        learning.update(name, paused=payload.paused, pinned=payload.pinned if "pinned" in sent else ...,
                        objective=payload.objective, reinstate=payload.reinstate,
                        by=session.get("sub") or "Operator")
    except KeyError:
        raise HTTPException(status_code=404, detail="Unknown experiment")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return learning.report()


@router.post("/learning/refresh")
async def refresh_learning(session: dict = Depends(require_admin)):
    from app.agents import learning

    await learning.refresh()
    return learning.report()


@router.get("/facts")
async def get_company_facts():
    from app.agents import facts

    return facts.payload()


@router.put("/facts")
async def put_company_facts(payload: FactsUpdate, session: dict = Depends(require_admin)):
    from app.agents import facts

    try:
        return facts.update(payload.model_dump(exclude_none=True), session.get("sub") or "Operator")
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)[:500])


@router.get("/sales/health")
async def get_sales_health():
    """Mailbox health (7-day bounce and opt-out rates) and the sending breaker."""
    from app.agents import deliverability

    return deliverability.health()


@router.post("/sales/breaker/reset")
async def reset_sales_breaker(session: dict = Depends(require_admin)):
    """Resume cold email after the breaker (or the kill switch) paused it. A person's call, always."""
    from app.agents import deliverability

    return deliverability.reset(session.get("sub") or "Operator")


# ════════════════════════════════════════════════════════════
# AUTONOMY + ALERTS
# ════════════════════════════════════════════════════════════

@router.get("/spend")
async def get_spend(days: int = 14):
    """AI spend against the daily and monthly caps, and totals by purpose for recent days."""
    from app.agents import spend

    return spend.report(days=max(1, min(days, 90)))


@router.get("/autonomy/readiness")
async def get_autonomy_readiness():
    """Per channel: how often people send drafts unedited, and whether it has earned auto mode."""
    from app.agents import autonomy

    return autonomy.readiness()


@router.post("/autonomy/kill-switch")
async def press_kill_switch(session: dict = Depends(require_admin)):
    """Every channel back to approval, agent-approved email back to draft, sending paused."""
    from app.agents import autonomy

    return await autonomy.kill_switch(session.get("sub") or "Operator")


@router.get("/alerts")
async def get_alerts():
    from app.agents import notify

    return {"channels": notify.channels(), "digestChannels": notify.digest_channels(),
            "recent": notify.STATE["recent"][:50],
            "open": notify.conditions()}


@router.post("/alerts/check")
async def check_alerts():
    """Run the watchdog now (also the cron entry point when ORCHESTRATOR_LOOP=false)."""
    from app.agents import notify

    return {"sent": await notify.watch()}


@router.post("/alerts/test")
async def test_alert(session: dict = Depends(require_admin)):
    from app.agents import notify

    if not notify.channels():
        raise HTTPException(status_code=409, detail="No alert channel: set ALERT_WEBHOOK_URL and/or ALERT_EMAIL")
    return await notify.alert("test", "Test alert", f"Sent from the dashboard by {session.get('sub')}.",
                              severity="info", force=True)


@router.get("/sales/suppressed")
async def get_suppressed():
    return [{"email": e, **v} for e, v in sorted(sales_ops.SUPPRESSED.items())]


# ════════════════════════════════════════════════════════════
# CONNECTIONS (Settings → Connections)
# ════════════════════════════════════════════════════════════

@router.get("/integrations")
async def get_integrations():
    """Every outside account the agents use: set / not set, what works, what's missing. Never values."""
    return await integrations.summary()


# ── Publishing channels (Settings → Social Agent) ─────────────────────────

class ChannelsUpdate(BaseModel):
    # Direct rails to publish to. null hands the choice back to SOCIAL_PUBLISHER.
    enabled: Optional[List[str]] = Field(None, max_length=4)


async def _channels_payload() -> Dict[str, Any]:
    import os

    from app.agents import publisher as pub_mod

    choice = pub_mod.publisher_choice()
    ready = pub_mod.channel_readiness()
    pub = await get_publisher().status()
    live = set(pub.get("connectedPlatforms") or []) if pub.get("live") else set()
    postiz = bool(os.getenv("POSTIZ_API_KEY", "").strip())
    channels = []
    for pid in ("twitter", "linkedin"):
        r = ready[pid]
        channels.append({"id": pid, "name": pub_mod.CHANNEL_NAMES[pid], "managedBy": "dashboard",
                         "enabled": pid in choice, "live": pid in live,
                         "ready": r["ready"], "account": r["account"], "reason": r["reason"]})
    for pid in ("instagram", "facebook"):
        channels.append({"id": pid, "name": pub_mod.CHANNEL_NAMES[pid], "managedBy": "postiz",
                         "enabled": pid in live, "live": pid in live, "ready": False, "account": None,
                         "reason": ("Connected in Postiz" if pid in live else
                                    "Connect it in Postiz (no direct rail here)" if postiz else
                                    "Needs Postiz: set POSTIZ_API_KEY and connect it there")})
    return {"channels": channels, "source": "dashboard" if pub_mod.channel_override() is not None else "env",
            "xNoLinks": bool(getattr(config_store.get("social"), "xNoLinks", False)),
            "envValue": os.getenv("SOCIAL_PUBLISHER", "").strip() or None,
            "provider": pub.get("provider"), "ok": pub.get("ok", True), "reason": pub.get("reason")}


@router.get("/social/publishing-channels")
async def get_social_channels():
    """Which networks approved posts actually go to, and what each needs before it can be turned on."""
    return await _channels_payload()


@router.put("/social/publishing-channels")
async def put_social_channels(payload: ChannelsUpdate, session: dict = Depends(require_admin)):
    from app.agents import publisher as pub_mod

    if payload.enabled is not None:
        unknown = [p for p in payload.enabled if p not in pub_mod.DIRECT_CHANNELS]
        if unknown:
            raise HTTPException(status_code=422, detail=f"Can't switch {', '.join(unknown)} on here: it publishes through Postiz")
        ready = pub_mod.channel_readiness()
        blocked = [f"{pub_mod.CHANNEL_NAMES[p]}: {ready[p]['reason']}" for p in payload.enabled if not ready[p]["ready"]]
        if blocked:
            raise HTTPException(status_code=409, detail="; ".join(blocked))
    before = pub_mod.publisher_choice()
    who = session.get("sub") or "Operator"
    pub_mod.set_channels(payload.enabled, by=who)
    after = pub_mod.publisher_choice()
    names = lambda ps: ", ".join(pub_mod.CHANNEL_NAMES.get(p, p) for p in ps if p in pub_mod.CHANNEL_NAMES) or "none (dry run)"
    store.log_activity(store.ROUTING["social_post"], "Publishing channels changed",
                       f"{names(before)} → {names(after)} by {who}", "Settings", "amber")
    return await _channels_payload()


class XLinksUpdate(BaseModel):
    noLinks: bool


@router.put("/social/publishing-channels/x-links")
async def put_x_links(payload: XLinksUpdate, session: dict = Depends(require_admin)):
    """'No links on X': keep URLs out of X posts and replies (X bills a post with a link ~13x)."""
    config_store.update("social", {"xNoLinks": payload.noLinks})
    store.log_activity(store.ROUTING["social_post"], f"No links on X turned {'on' if payload.noLinks else 'off'}",
                       f"by {session.get('sub') or 'Operator'}", "Settings", "amber")
    return await _channels_payload()


@router.get("/x/oauth/status")
async def x_oauth_status():
    return x_oauth.status()


@router.post("/x/oauth/start")
async def x_oauth_start():
    """A one-time x.com link: open it in the browser signed in as the posting account."""
    try:
        return {"url": x_oauth.start(), "callbackUrl": x_oauth.callback_url()}
    except AgentRuntimeError as exc:
        _raise(exc)


@router.post("/x/oauth/disconnect")
async def x_oauth_disconnect():
    return x_oauth.disconnect()


# ════════════════════════════════════════════════════════════
# SOCIAL
# ════════════════════════════════════════════════════════════

# ── Campaigns ──────────────────────────────────────────────

@router.get("/social/campaigns")
async def get_social_campaigns():
    """Campaigns with stats computed from their posts and UTM attribution (never typed in)."""
    att = await campaigns.attribution()
    return [campaigns.stats(c, att) for c in store.CAMPAIGNS]


@router.post("/social/campaigns")
async def create_campaign(payload: Dict[str, Any]):
    try:
        return campaigns.stats(campaigns.create(campaigns.CampaignIn(**payload)))
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_validation_detail(exc))


@router.put("/social/campaigns/{campaign_id}")
async def update_campaign(campaign_id: str, payload: Dict[str, Any]):
    try:
        return campaigns.stats(campaigns.update(campaign_id, payload))
    except KeyError:
        raise HTTPException(status_code=404, detail="Campaign not found")
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_validation_detail(exc))


@router.delete("/social/campaigns/{campaign_id}")
async def delete_campaign(campaign_id: str):
    try:
        campaigns.delete(campaign_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Campaign not found")
    return {"deleted": campaign_id}


class CampaignGenerateRequest(BaseModel):
    count: int = Field(3, ge=1, le=10)
    postType: Optional[str] = Field(None, pattern="^(educational|promotional|engagement)$")


@router.post("/social/campaigns/{campaign_id}/generate")
async def generate_campaign_posts(campaign_id: str, payload: CampaignGenerateRequest):
    """The social agent drafts a batch for the campaign; they land in the approval queue."""
    try:
        posts = await campaigns.generate(campaign_id, payload.count, payload.postType)
    except KeyError:
        raise HTTPException(status_code=404, detail="Campaign not found")
    except AgentRuntimeError as exc:
        _raise(exc)
    return {"posts": posts, "campaign": campaigns.stats(campaigns.get(campaign_id))}


# ── Engagement (X mentions, LinkedIn comments) ────────────────────────────────

@router.get("/social/engagement")
async def get_social_engagement(status: Optional[str] = None):
    await engagement.sync()  # LinkedIn is left to the loop: reading its emails takes Claude calls
    items = [i for i in store.ENGAGEMENT if not status or i.get("status") == status]
    return {"items": items, "status": engagement.summary()}


@router.post("/social/engagement/sync")
async def sync_social_engagement():
    await asyncio.gather(engagement.sync(force=True), linkedin_comments.sync(force=True))
    return {"items": store.ENGAGEMENT, "status": engagement.summary()}


class EngagementDraftRequest(BaseModel):
    instructions: Optional[str] = Field(None, max_length=1000)


@router.post("/social/engagement/{item_id}/draft")
async def draft_engagement_reply(item_id: str, payload: EngagementDraftRequest):
    try:
        return await engagement.draft_reply(item_id, payload.instructions)
    except KeyError:
        raise HTTPException(status_code=404, detail="Mention not found")
    except AgentRuntimeError as exc:
        _raise(exc)


class EngagementSendRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=1250)  # engagement checks each network's own limit


@router.post("/social/engagement/{item_id}/reply")
async def send_engagement_reply(item_id: str, payload: EngagementSendRequest,
                                session: dict = Depends(require_admin)):
    """Human-approved only: sends the reply on X, or records one posted by hand on LinkedIn."""
    try:
        return await engagement.send_reply(item_id, payload.text, session.get("sub") or "Operator")
    except KeyError:
        raise HTTPException(status_code=404, detail="Mention not found")
    except AgentRuntimeError as exc:
        _raise(exc)


@router.post("/social/engagement/{item_id}/dismiss")
async def dismiss_engagement(item_id: str, session: dict = Depends(require_admin)):
    try:
        return engagement.dismiss(item_id, by=session.get("sub") or "Operator")
    except KeyError:
        raise HTTPException(status_code=404, detail="Mention not found")


@router.get("/social/posts")
async def get_social_posts(status: Optional[str] = None):
    return [p for p in store.POSTS if not status or p.get("status") == status]


@router.post("/social/generate-post")
async def generate_post(payload: GeneratePostRequest):
    try:
        return await runtime.generate_post(payload.brief, payload.platforms, payload.postType, payload.campaignId)
    except AgentRuntimeError as exc:
        _raise(exc)


@router.post("/social/schedule-post")
async def schedule_post(payload: schemas.SchedulePostRequest):
    """Operator-written post: recorded, then sent through the same approve path as agent drafts."""
    post = {
        "id": store.new_id("post"),
        "platforms": payload.platforms,
        "type": "operator",
        "variants": {p: payload.content for p in payload.platforms},
        "hashtags": [],
        "flaggedWords": [],
        "status": "draft",
        "origin": "operator",
        "source": "operator",
        "createdAt": store.now().isoformat(),
    }
    store.POSTS.insert(0, post)
    social_ops.persist()
    try:
        post = await social_ops.approve_post(post["id"], when=payload.scheduled_for)
    except AgentRuntimeError as exc:
        _raise(exc)
    return {"status": post["status"], "post_id": post["id"], "platforms": payload.platforms,
            "published": not post.get("dryRun", True), "post": post}


# ── Publishing (Postiz) ────────────────────────────────────

@router.get("/social/publisher")
async def get_publisher_status():
    """Which rail approved posts go out on, and which networks are connected there."""
    return await get_publisher().status()


@router.get("/social/channels")
async def get_publisher_channels():
    try:
        return await get_publisher().channels(refresh=True)
    except AgentRuntimeError as exc:
        _raise(exc)


@router.post("/social/posts/{post_id}/approve")
async def approve_post(post_id: str, payload: ApprovePostRequest, session: dict = Depends(require_admin)):
    """Human-in-the-loop gate: schedule (default: next free slot) or publish now."""
    try:
        # Recorded from the signed-in session, never from the request body.
        return await social_ops.approve_post(post_id, when=payload.scheduledFor, now=payload.publishNow,
                                             variants=payload.variants, approved_by=session.get("sub") or "Operator")
    except KeyError:
        raise HTTPException(status_code=404, detail="Post not found")
    except AgentRuntimeError as exc:
        _raise(exc)


@router.post("/social/posts/{post_id}/cancel")
async def cancel_post(post_id: str):
    try:
        return await social_ops.cancel_post(post_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Post not found")
    except AgentRuntimeError as exc:
        _raise(exc)


@router.post("/social/posts/{post_id}/reject")
async def reject_post(post_id: str, session: dict = Depends(require_admin)):
    try:
        return social_ops.reject_post(post_id, by=session.get("sub") or "Operator")
    except KeyError:
        raise HTTPException(status_code=404, detail="Post not found")
    except AgentRuntimeError as exc:
        _raise(exc)


@router.post("/social/sync")
async def sync_publish_states():
    """Pull publish results from Postiz (fallback when its webhook can't reach this API)."""
    try:
        return {"changed": await social_ops.sync_states()}
    except AgentRuntimeError as exc:
        _raise(exc)


# ── Autopilot (the marketing loop) ─────────────────────────

@router.get("/social/autopilot")
async def get_autopilot():
    return social_ops.autopilot_status()


@router.post("/social/autopilot/run")
async def run_autopilot(force: bool = True):
    """Dashboard "Run now" (force=true), or an external cron (force=false honors cadence and quota)."""
    try:
        return await social_ops.autopilot_tick(force=force)
    except AgentRuntimeError as exc:
        _raise(exc)


@router.get("/social/attribution")
async def get_social_attribution(days: int = 30):
    """Visits and signups per post, from utm_content on Pretzel analytics events."""
    days = max(1, min(days, 365))
    try:
        from sqlalchemy import text as sa_text

        from app.models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            rows = (await db.execute(sa_text("""
                SELECT metadata->>'utm_content' AS post_id,
                       metadata->>'utm_source'  AS platform,
                       COUNT(DISTINCT session_id) AS visits,
                       COUNT(*) FILTER (WHERE event_name IN ('signup', 'sign_up', 'user_signed_up')) AS signups
                FROM analytics_events
                WHERE metadata->>'utm_medium' = 'social'
                  AND created_at >= now() - make_interval(days => :days)
                GROUP BY 1, 2
                ORDER BY visits DESC
                LIMIT 200
            """), {"days": days})).fetchall()
    except Exception as exc:  # no DB configured, or table missing in this environment
        return {"connected": False, "reason": str(exc)[:200], "rows": []}
    titles = {p["id"]: next(iter(p.get("variants", {}).values()), "")[:80] for p in store.POSTS}
    return {"connected": True, "rows": [
        {"postId": r.post_id, "platform": r.platform, "visits": r.visits, "signups": r.signups,
         "preview": titles.get(r.post_id)} for r in rows
    ]}


# ════════════════════════════════════════════════════════════
# ORCHESTRATOR (monthly goal)
# ════════════════════════════════════════════════════════════

@router.get("/orchestrator")
async def get_orchestrator():
    """Goal, live pace, latest plan, recent plans, month history, and the levers it steers."""
    return await orchestrator.status()


@router.put("/orchestrator/goal")
async def put_orchestrator_goal(payload: Dict[str, Any]):
    try:
        goal = orchestrator.GoalIn(**payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_validation_detail(exc))
    await orchestrator.set_goal(goal)
    runtime.sync_agent_status()
    return await orchestrator.status()


@router.delete("/orchestrator/goal")
async def delete_orchestrator_goal():
    orchestrator.clear_goal()
    runtime.sync_agent_status()
    return await orchestrator.status()


@router.post("/orchestrator/run")
async def run_orchestrator(force: bool = True):
    """Dashboard "Run now" (force=true), or an external cron (force=false: once a day at runHourUtc)."""
    try:
        return await orchestrator.tick(force=force)
    except AgentRuntimeError as exc:
        _raise(exc)


# ── Daily check-in: what every agent got done today ──────────────────────

class CheckinRequest(BaseModel):
    timezone: Optional[str] = Field(None, max_length=64)  # IANA zone from the browser; "today" is that day


@router.get("/orchestrator/checkin")
async def get_checkins():
    from app.agents import checkin

    return checkin.latest()


@router.post("/orchestrator/checkin")
async def run_checkin(payload: CheckinRequest):
    """The orchestrator asks each agent what it finished today, then writes the stand-up."""
    from app.agents import checkin

    return await checkin.run(payload.timezone)


@router.get("/orchestrator/checkin/{checkin_id}")
async def get_checkin(checkin_id: str):
    from app.agents import checkin

    try:
        return checkin.get(checkin_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Check-in not found")


def _orchestrator_action(plan_id: str, action_id: str):
    try:
        return orchestrator.find_action(plan_id, action_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="No such plan or action")


@router.post("/orchestrator/plans/{plan_id}/actions/{action_id}/apply")
async def apply_orchestrator_action(plan_id: str, action_id: str, session: dict = Depends(require_admin)):
    _, action = _orchestrator_action(plan_id, action_id)
    try:
        return orchestrator.apply_action(action, by=session.get("sub") or "Operator")
    except AgentRuntimeError as exc:
        _raise(exc)


@router.post("/orchestrator/plans/{plan_id}/actions/{action_id}/dismiss")
async def dismiss_orchestrator_action(plan_id: str, action_id: str):
    _, action = _orchestrator_action(plan_id, action_id)
    try:
        return orchestrator.dismiss_action(action)
    except AgentRuntimeError as exc:
        _raise(exc)


# ════════════════════════════════════════════════════════════
# VAULT, TRAINING, SETTINGS
# ════════════════════════════════════════════════════════════

@router.get("/vault")
async def get_knowledge_vault():
    """Articles, unconfirmed questions first: only verified ones are used to answer customers."""
    order = {"needs_review": 0, "verified": 1}
    return sorted(store.VAULT, key=lambda a: order.get(a.get("status", "verified"), 1))


class VaultArticleIn(BaseModel):
    category: str = Field("support", pattern="^(support|social|leadgen|general)$")
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field("", max_length=20000)
    tags: List[str] = []
    question: Optional[str] = Field(None, max_length=1000)
    status: Optional[str] = Field(None, pattern="^(verified|needs_review)$")


class VaultArticlePatch(BaseModel):
    category: Optional[str] = Field(None, pattern="^(support|social|leadgen|general)$")
    title: Optional[str] = Field(None, min_length=1, max_length=200)
    content: Optional[str] = Field(None, max_length=20000)
    tags: Optional[List[str]] = None
    question: Optional[str] = Field(None, max_length=1000)
    status: Optional[str] = Field(None, pattern="^(verified|needs_review)$")


def _vault_article(article_id: str) -> Dict[str, Any]:
    art = next((a for a in store.VAULT if a["id"] == article_id), None)
    if art is None:
        raise HTTPException(status_code=404, detail="Article not found")
    return art


def _apply_vault_status(art: Dict[str, Any], status: Optional[str]) -> None:
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    if status == "verified":
        content = (art.get("content") or "").strip()
        if not content:
            raise HTTPException(status_code=422, detail="Write the answer before confirming it.")
        if content.upper().startswith("DRAFT, UNCONFIRMED"):
            raise HTTPException(status_code=422, detail="Remove the 'DRAFT, unconfirmed' text and check every fact before confirming.")
        if "[DECIDE" in content.upper():
            raise HTTPException(status_code=422, detail="Replace every [DECIDE: ...] placeholder with your answer before confirming.")
        if art.get("status") != "verified":
            art["verifiedAt"] = now
    elif status == "needs_review":
        art["verifiedAt"] = None
    if status:
        art["status"] = status
    art["updatedAt"] = now


@router.post("/vault")
async def add_vault_article(payload: VaultArticleIn):
    """A person wrote this, so it is confirmed unless it is only a question (no answer yet)."""
    art = {
        "id": f"kv-{uuid.uuid4().hex[:8]}",
        "category": payload.category,
        "title": payload.title.strip(),
        "content": payload.content.strip(),
        "tags": [t.strip().lower() for t in payload.tags if t.strip()],
        "question": payload.question,
        "status": "needs_review",
        "updatedAt": None,
        "verifiedAt": None,
    }
    _apply_vault_status(art, payload.status or ("verified" if art["content"] else "needs_review"))
    store.VAULT.append(art)
    vault_state.save()
    return art


@router.put("/vault/{article_id}")
async def update_vault_article(article_id: str, payload: VaultArticlePatch):
    art = _vault_article(article_id)
    changes = payload.model_dump(exclude_unset=True)
    status = changes.pop("status", None)
    if "tags" in changes:
        changes["tags"] = [t.strip().lower() for t in changes["tags"] or [] if t.strip()]
    for key in ("title", "content"):
        if key in changes and changes[key] is not None:
            changes[key] = changes[key].strip()
    candidate = {**art, **changes}
    _apply_vault_status(candidate, status)  # validates before anything is written
    art.update(candidate)
    art.pop("seedRev", None)  # a person touched it: later seed drafts must not overwrite it
    vault_state.save()
    return art


@router.delete("/vault/{article_id}")
async def delete_vault_article(article_id: str):
    art = _vault_article(article_id)
    store.VAULT.remove(art)
    if article_id not in vault_state.DELETED:
        vault_state.DELETED.append(article_id)
    vault_state.save()
    return {"deleted": article_id}


@router.post("/training/example")
async def add_training_example(payload: schemas.AgentTrainingBase):
    return {"status": "created", "training_id": store.new_id("tr")}


def _check_kind(agent_type: str) -> None:
    if agent_type not in AGENT_KINDS:
        raise HTTPException(status_code=404, detail=f"Unknown agent type. Must be one of {AGENT_KINDS}")


def _validation_detail(exc: ValidationError) -> str:
    return "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors())


def _settings_payload(kind: str, cfg=None) -> Dict[str, Any]:
    cfg = cfg or config_store.get(kind)
    return {**cfg.model_dump(), "effectiveSystemPrompt": BUILDERS[kind](cfg)}


@router.get("/settings")
async def get_all_settings():
    """Everything the Settings page needs in one call."""
    return {
        "configs": {k: _settings_payload(k) for k in AGENT_KINDS},
        "options": {
            "models": [{"id": mid, **{k: v for k, v in meta.items() if k != "server_fallback"}} for mid, meta in MODELS.items()],
            "efforts": EFFORTS,
        },
        "runtime": get_llm().status(),
        "persistent": config_store.persistent,
    }


@router.get("/settings/{agent_type}")
async def get_agent_settings(agent_type: str):
    _check_kind(agent_type)
    return _settings_payload(agent_type)


@router.put("/settings/{agent_type}")
async def update_agent_settings(agent_type: str, payload: Dict[str, Any]):
    """Partial update: send only the fields that changed. Validated before anything is saved."""
    _check_kind(agent_type)
    try:
        cfg = config_store.update(agent_type, payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_validation_detail(exc))
    runtime.sync_agent_status()
    changed = ", ".join(sorted(k for k in payload if k != "kind")) or "no fields"
    agent_id = next(a["id"] for a in store.AGENTS if a["type"] == agent_type)
    store.log_activity(agent_id, "Settings updated", changed)
    return _settings_payload(agent_type, cfg)


@router.post("/settings/{agent_type}/reset")
async def reset_agent_settings(agent_type: str):
    _check_kind(agent_type)
    cfg = config_store.reset(agent_type)
    runtime.sync_agent_status()
    return _settings_payload(agent_type, cfg)


class SettingsTestRequest(BaseModel):
    config: Dict[str, Any] = {}  # unsaved edits to try; merged onto the saved config
    input: Optional[str] = Field(None, max_length=4000)  # optional sample text for the job


SAMPLE_LEAD = {
    "id": "settings-test-lead", "name": "Jordan Reyes", "role": "Operations Manager",
    "company": "Reyes Builders", "industry": "General contracting", "companySize": "40",
    "source": "Reddit r/Construction", "handle": "@jreyes",
    "painPoint": "Our subs never see the latest drawings and change orders get lost in email threads",
}


SETTINGS_TEST_CONV = "settings-test"


@router.post("/settings/{agent_type}/test")
async def test_agent_settings(agent_type: str, payload: SettingsTestRequest):
    """Run the agent once with (possibly unsaved) settings. Writes nothing: no messages, leads, posts or activity."""
    _check_kind(agent_type)
    try:
        cfg = config_store.build(agent_type, {**payload.config, "enabled": True})
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=_validation_detail(exc))
    try:
        if agent_type == "support":
            text = payload.input or "Hi, how do I cancel my subscription? I upgraded by mistake."
            # A throwaway ticket: dry_run copies it, and it is removed again below.
            store.CONVERSATIONS[SETTINGS_TEST_CONV] = {
                "id": SETTINGS_TEST_CONV, "userName": "Test Customer", "email": "test@example.com",
                "plan": "Unknown", "status": "active", "priority": "medium", "tags": [], "unread": 1,
                "ticketNumber": "#TEST", "lastMessage": text[:80], "updatedAt": store.now(),
                "messages": [{"id": "t1", "type": "customer", "content": text}],
            }
            try:
                result = await runtime.support_reply(SETTINGS_TEST_CONV, cfg=cfg, dry_run=True)
            finally:
                store.CONVERSATIONS.pop(SETTINGS_TEST_CONV, None)
            output = result["reply"]
        elif agent_type == "leadgen":
            lead = {**SAMPLE_LEAD, **({"painPoint": payload.input} if payload.input else {})}
            result = await runtime.score_lead(lead, cfg=cfg, dry_run=True)
            output = f"Score {result['score']}/100 ({'qualifies' if result['qualifies'] else 'below threshold'}). {result['rationale']}"
        else:
            result = await runtime.generate_post(payload.input or "", ["twitter", "linkedin"], "educational", None,
                                                 cfg=cfg, dry_run=True)
            output = "\n\n".join(f"[{p}] {t}" for p, t in result["variants"].items())
    except AgentRuntimeError as exc:
        _raise(exc)
    return {"output": output, "result": result, "systemPrompt": BUILDERS[agent_type](cfg),
            "model": result.get("model"), "source": result.get("source")}


# ════════════════════════════════════════════════════════════
# CATCH-ALL ROUTES — keep these last
# ════════════════════════════════════════════════════════════

@router.get("/{agent_type}")
async def get_agents_by_type(agent_type: str):
    if agent_type not in AGENT_TYPES:
        raise HTTPException(status_code=404, detail=f"Unknown agent type. Must be one of {sorted(AGENT_TYPES)}")
    return [a for a in store.AGENTS if a["type"] == agent_type]


@router.post("/{agent_id}/configure")
async def configure_agent(agent_id: str, payload: schemas.AgentConfigBase):
    if not store.get_agent(agent_id):
        raise HTTPException(status_code=404, detail="Agent not found")
    return {"status": "updated", "agent_id": agent_id}


@router.get("/{agent_id}/activity")
async def get_agent_activity(agent_id: str):
    return [store.serialize_activity(a) for a in store.ACTIVITIES if a["agentId"] == agent_id]
