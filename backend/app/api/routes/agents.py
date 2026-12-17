"""
Agent fleet API.

Route order matters: FastAPI matches in declaration order, so every static path
(/overview, /runtime, /vault, /support/..., /leads/..., /social/..., /settings/...)
is declared BEFORE the catch-all /{agent_type} and /{agent_id}/... routes.
(Previously /{agent_type} sat above /vault and swallowed it with a 400.)
"""
from typing import Any, Dict, List, Optional

import datetime as dt
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from pydantic import ValidationError

from app.agents import orchestrator, runtime, social_ops, store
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
    agents = store.AGENTS
    counts = {s: sum(1 for a in agents if a["status"] == s) for s in ("online", "busy", "warning", "error")}
    return {
        "agents": agents,
        "summary": {"total": len(agents), **counts},
        "recent_activity": [store.serialize_activity(a) for a in store.ACTIVITIES[:20]],
        "runtime": get_llm().status(),
    }


@router.get("/activity")
async def get_activity(limit: int = 50, agent_type: Optional[str] = None):
    items = [a for a in store.ACTIVITIES if not agent_type or a["agentType"] == agent_type]
    return [store.serialize_activity(a) for a in items[: max(1, min(limit, 200))]]


# ════════════════════════════════════════════════════════════
# SUPPORT
# ════════════════════════════════════════════════════════════

@router.get("/support/conversations")
async def get_support_conversations():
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
    try:
        return await runtime.support_reply(
            conv_id, instructions=payload.instructions, messages_override=payload.messages, send=payload.send
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Conversation not found")
    except AgentRuntimeError as exc:
        _raise(exc)


@router.post("/support/conversations/{conv_id}/messages")
async def post_message(conv_id: str, payload: SendMessageRequest):
    """A human (or approved draft) reply sent from the console."""
    conv = store.CONVERSATIONS.get(conv_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    msg = store.append_message(conv, "agent", payload.content, payload.agentName or "Operator")
    conv["unread"] = 0
    return msg


@router.post("/support/escalate")
async def escalate_conversation(payload: schemas.EscalationRequest):
    conv = store.CONVERSATIONS.get(payload.conversation_id)
    if not conv:
        raise HTTPException(status_code=404, detail="Conversation not found")
    conv["status"] = "escalated"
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
    return list(store.LEADS.values())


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
        return await runtime.score_lead(payload.lead.model_dump())
    except AgentRuntimeError as exc:
        _raise(exc)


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
    return lead


# ════════════════════════════════════════════════════════════
# SOCIAL
# ════════════════════════════════════════════════════════════

@router.get("/social/campaigns")
async def get_social_campaigns():
    return store.CAMPAIGNS


@router.get("/social/engagement")
async def get_social_engagement():
    return store.ENGAGEMENT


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
async def reject_post(post_id: str):
    try:
        post = social_ops.get_post(post_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Post not found")
    if post.get("status") not in social_ops.OPEN_STATES:
        raise HTTPException(status_code=409, detail=f"Post is {post.get('status')}")
    post["status"] = "rejected"
    store.log_activity(store.ROUTING["social_post"], "Draft rejected", post_id)
    social_ops.persist()
    return post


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
    return store.VAULT


@router.post("/vault")
async def add_vault_article(payload: schemas.KnowledgeArticleCreate):
    article = {"id": store.new_id("kv"), **payload.model_dump(), "tags": payload.tags or []}
    store.VAULT.append(article)
    return article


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
            messages = None
            if payload.input:
                messages = [{"id": "t1", "type": "customer", "content": payload.input}]
            result = await runtime.support_reply("1", messages_override=messages, cfg=cfg, dry_run=True)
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
