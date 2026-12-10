"""
Agent runtime: the jobs each agent can perform.

Every job follows the same lifecycle:
    mark agent busy → build grounded prompt → call Claude (or template fallback)
    → write results to the store → log activity → mark agent online/error

Template mode (no API key) keeps the dashboard usable for demos and local dev,
and every response says which mode produced it (`source`), so nobody mistakes
a canned draft for model output.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from app.agents import store
from app.agents.llm import AgentRuntimeError, get_llm
from app.agents.prompts import LEADGEN_SYSTEM, SOCIAL_SYSTEM, SUPPORT_SYSTEM

logger = logging.getLogger(__name__)

PLATFORM_LIMITS = {"twitter": 280, "linkedin": 3000, "instagram": 2200, "facebook": 2000}


@asynccontextmanager
async def working(agent_id: str):
    agent = store.get_agent(agent_id)
    if agent:
        agent["status"] = "busy"
    try:
        yield agent
        if agent:
            agent["status"] = "online"
    except AgentRuntimeError:
        # Upstream/LLM trouble shows on the fleet board; the agent itself is fine.
        if agent:
            agent["status"] = "warning"
        raise
    except Exception:
        if agent:
            agent["status"] = "error"
        raise


def _meta(result) -> Dict[str, Any]:
    return {"source": result.source, "model": result.model, "usage": result.usage}


# ════════════════════════════════════════════════════════════
# SUPPORT
# ════════════════════════════════════════════════════════════

SUPPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "reply": {"type": "string", "description": "The message to send to the customer"},
        "needs_escalation": {"type": "boolean"},
        "escalation_reason": {"type": "string"},
        "sentiment": {"type": "string", "enum": ["positive", "neutral", "negative", "very_negative"]},
        "suggested_status": {"type": "string", "enum": ["active", "waiting", "resolved", "escalated"]},
    },
    "required": ["reply", "needs_escalation", "escalation_reason", "sentiment", "suggested_status"],
    "additionalProperties": False,
}


def _transcript(messages: List[Dict[str, Any]]) -> str:
    role = {"customer": "Customer", "agent": "Support", "system": "System"}
    return "\n".join(f"{role.get(m.get('type'), 'Note')}: {m.get('content', '')}" for m in messages[-20:])


async def support_reply(
    conv_id: str,
    *,
    instructions: Optional[str] = None,
    messages_override: Optional[List[Dict[str, Any]]] = None,
    send: bool = False,
) -> Dict[str, Any]:
    conv = store.CONVERSATIONS.get(conv_id)
    if conv is None:
        raise KeyError(conv_id)
    if messages_override:
        # The console may hold newer messages than the server (e.g. typed by a human).
        conv["messages"] = [
            {k: m.get(k) for k in ("id", "type", "content", "timestamp", "agentName") if m.get(k) is not None}
            for m in messages_override
            if m.get("type") in ("customer", "agent", "system") and m.get("content")
        ]

    agent_id = store.ROUTING["support_reply"]
    history = conv["messages"]
    last_customer = next((m["content"] for m in reversed(history) if m["type"] == "customer"), conv["lastMessage"])
    articles = store.search_vault(last_customer, "support")
    kb = "\n\n".join(f"[{a['title']}]\n{a['content']}" for a in articles)

    llm = get_llm()
    async with working(agent_id) as agent:
        if llm.available:
            prompt = (
                f"Customer: {conv['userName']} <{conv['email']}> — plan: {conv['plan']}, "
                f"priority: {conv['priority']}, ticket {conv['ticketNumber']}.\n\n"
                f"<knowledge_base>\n{kb}\n</knowledge_base>\n\n"
                f"<transcript>\n{_transcript(history)}\n</transcript>\n\n"
                + (f"Operator guidance for this reply: {instructions}\n\n" if instructions else "")
                + "Write the next support reply to the customer."
            )
            result = await llm.generate(system=SUPPORT_SYSTEM, prompt=prompt, max_tokens=4000, json_schema=SUPPORT_SCHEMA)
            data = result.data or {}
            meta = _meta(result)
        else:
            data = {
                "reply": (
                    f"Hi {conv['userName'].split()[0]}, thanks for reaching out about this. "
                    f"I'm looking into it now. {articles[0]['content'] if articles else ''}".strip()
                ),
                "needs_escalation": conv["priority"] == "critical",
                "escalation_reason": "Critical priority" if conv["priority"] == "critical" else "",
                "sentiment": "neutral",
                "suggested_status": "active",
            }
            meta = {"source": "template", "model": None, "usage": {}}

        agent_name = agent["name"] if agent else "Support Agent"
        sent_message = None
        if send:
            sent_message = store.append_message(conv, "agent", data["reply"], agent_name)
            conv["unread"] = 0
            if data.get("suggested_status"):
                conv["status"] = data["suggested_status"]

        if data.get("needs_escalation"):
            store.log_activity(agent_id, f"Flagged {conv['ticketNumber']} for escalation",
                               data.get("escalation_reason") or "Needs a human", "Escalated", "amber")
        store.log_activity(agent_id, f"{'Replied to' if send else 'Drafted reply for'} {conv['ticketNumber']}",
                           f"{conv['userName']} — {conv['lastMessage'][:60]}")

    return {
        "conversationId": conv_id,
        "reply": data["reply"],
        "needsEscalation": data.get("needs_escalation", False),
        "escalationReason": data.get("escalation_reason") or None,
        "sentiment": data.get("sentiment"),
        "suggestedStatus": data.get("suggested_status"),
        "sources": [a["title"] for a in articles],
        "sentMessage": sent_message,
        **meta,
    }


# ════════════════════════════════════════════════════════════
# LEADS
# ════════════════════════════════════════════════════════════

SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "problemFit": {"type": "integer", "description": "0-100"},
        "intentSignals": {"type": "integer", "description": "0-100"},
        "profileFit": {"type": "integer", "description": "0-100"},
        "accessibility": {"type": "integer", "description": "0-100: how reachable they are"},
        "score": {"type": "integer", "description": "0-100 overall qualification"},
        "recommendedStage": {"type": "string", "enum": ["discovered", "qualified"]},
        "rationale": {"type": "string", "description": "2-3 sentences"},
        "painPoints": {"type": "array", "items": {"type": "string"}},
        "intentEvidence": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["problemFit", "intentSignals", "profileFit", "accessibility", "score",
                 "recommendedStage", "rationale", "painPoints", "intentEvidence"],
    "additionalProperties": False,
}


def _lead_brief(lead: Dict[str, Any]) -> str:
    keys = ["name", "role", "company", "industry", "companySize", "location", "source", "handle", "painPoint", "notes"]
    return "\n".join(f"{k}: {lead[k]}" for k in keys if lead.get(k))


def _clamp(v: Any) -> int:
    try:
        return max(0, min(100, int(v)))
    except (TypeError, ValueError):
        return 0


async def score_lead(lead_data: Dict[str, Any]) -> Dict[str, Any]:
    lead = store.upsert_lead(lead_data)
    agent_id = store.ROUTING["lead_score"]
    llm = get_llm()
    async with working(agent_id):
        if llm.available:
            result = await llm.generate(
                system=LEADGEN_SYSTEM,
                prompt=f"<lead>\n{_lead_brief(lead)}\n</lead>\n\nScore this lead against our ideal customer profile.",
                max_tokens=4000,
                effort="medium",
                json_schema=SCORE_SCHEMA,
            )
            data = result.data or {}
            meta = _meta(result)
        else:
            base = _clamp(lead.get("score") or 60)
            data = {"problemFit": base, "intentSignals": base - 5, "profileFit": base, "accessibility": base - 10,
                    "score": base, "recommendedStage": "qualified" if base >= 80 else "discovered",
                    "rationale": "Template mode: score carried over from the existing value.",
                    "painPoints": [lead.get("painPoint", "")] if lead.get("painPoint") else [], "intentEvidence": []}
            meta = {"source": "template", "model": None, "usage": {}}

        for k in ("problemFit", "intentSignals", "profileFit", "accessibility", "score"):
            data[k] = _clamp(data.get(k))
            lead[k] = data[k]
        # Only auto-advance; never move a lead backwards in the pipeline.
        if lead.get("stage") == "discovered" and data.get("recommendedStage") == "qualified":
            lead["stage"] = "qualified"

        store.log_activity(agent_id, f"Scored lead {lead.get('name', lead['id'])}",
                           f"{data['score']}/100 — {lead.get('source', '')}",
                           "Qualified" if data["score"] >= 80 else None, "violet")
    return {"lead": lead, **data, **meta}


OUTREACH_SCHEMA = {
    "type": "object",
    "properties": {
        "subject": {"type": "string", "description": "Email subject; empty string for DMs"},
        "message": {"type": "string"},
    },
    "required": ["subject", "message"],
    "additionalProperties": False,
}


async def draft_outreach(lead_data: Dict[str, Any], channel: str, instructions: Optional[str]) -> Dict[str, Any]:
    lead = store.upsert_lead(lead_data)
    agent_id = store.ROUTING["lead_outreach"]
    llm = get_llm()
    async with working(agent_id):
        if llm.available:
            result = await llm.generate(
                system=LEADGEN_SYSTEM,
                prompt=(
                    f"<lead>\n{_lead_brief(lead)}\n</lead>\n\nChannel: {channel}\n"
                    + (f"Operator guidance: {instructions}\n" if instructions else "")
                    + "Write the first-touch outreach message."
                ),
                max_tokens=2000,
                json_schema=OUTREACH_SCHEMA,
            )
            data = result.data or {}
            meta = _meta(result)
        else:
            first = (lead.get("name") or "there").split()[0]
            data = {
                "subject": "" if channel != "email" else f"Re: {lead.get('painPoint', 'your project workflow')[:50]}",
                "message": f"Hi {first} — saw your post about {lead.get('painPoint', 'your workflow').lower()}. "
                           "We built Pretzel for exactly that. Open to a 15-minute call this week?",
            }
            meta = {"source": "template", "model": None, "usage": {}}

        draft = {"id": store.new_id("draft"), "leadId": lead["id"], "channel": channel,
                 "subject": data.get("subject") or None, "message": data["message"], "status": "draft", **meta}
        store.OUTREACH_DRAFTS.insert(0, draft)
        store.log_activity(agent_id, f"Drafted {channel} outreach", f"{lead.get('name', lead['id'])} — {lead.get('company', '')}")
    return draft


# ════════════════════════════════════════════════════════════
# SOCIAL
# ════════════════════════════════════════════════════════════

def _social_schema(platforms: List[str]) -> Dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "variants": {
                "type": "object",
                "properties": {p: {"type": "string"} for p in platforms},
                "required": platforms,
                "additionalProperties": False,
            },
            "hashtags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["variants", "hashtags"],
        "additionalProperties": False,
    }


async def generate_post(brief: str, platforms: List[str], post_type: str, campaign_id: Optional[str]) -> Dict[str, Any]:
    platforms = [p for p in platforms if p in PLATFORM_LIMITS] or ["twitter"]
    agent_id = store.ROUTING["social_post"]
    campaign = next((c for c in store.CAMPAIGNS if c["id"] == campaign_id), None)
    llm = get_llm()
    async with working(agent_id):
        if llm.available:
            limits = ", ".join(f"{p}: max {PLATFORM_LIMITS[p]} characters" for p in platforms)
            result = await llm.generate(
                system=SOCIAL_SYSTEM,
                prompt=(
                    f"Post type: {post_type}\nPlatforms and hard limits: {limits}\n"
                    + (f"Campaign: {campaign['name']} — {campaign['description']}\n" if campaign else "")
                    + f"Brief from the operator:\n{brief or '(none — pick a useful topic for our audience)'}\n\n"
                    "Write one variant per platform."
                ),
                max_tokens=3000,
                json_schema=_social_schema(platforms),
            )
            data = result.data or {}
            meta = _meta(result)
        else:
            text = brief.strip() or "Construction projects don't fail on the job site — they fail in the inbox."
            data = {"variants": {p: text[: PLATFORM_LIMITS[p]] for p in platforms}, "hashtags": ["#construction"]}
            meta = {"source": "template", "model": None, "usage": {}}

        # Enforce platform limits server-side; models occasionally overshoot.
        variants = {p: (data.get("variants") or {}).get(p, "")[: PLATFORM_LIMITS[p]] for p in platforms}
        post = {"id": store.new_id("post"), "platforms": platforms, "type": post_type, "variants": variants,
                "hashtags": data.get("hashtags", []), "status": "draft", "campaignId": campaign_id, **meta}
        store.POSTS.insert(0, post)
        store.log_activity(agent_id, f"Drafted {post_type} post", f"{', '.join(platforms)} — {brief[:60] or 'auto topic'}")
    return post
