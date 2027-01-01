"""
Agent runtime: the jobs each agent can perform.

Every job follows the same lifecycle:
    check the agent is enabled → mark busy → build prompt from Settings config
    → call Claude (or template fallback) → write results → log activity → mark online

Every job accepts `cfg` (defaults to the saved Settings) and `dry_run`. The
Settings page's "Test agent" uses both: it runs the job with *unsaved* config
and dry_run=True, so nothing is written to conversations, leads, posts or the
activity feed.

Template mode (no API key) keeps the dashboard usable for demos and local dev,
and every response says which mode produced it (`source`), so nobody mistakes
a canned draft for model output.
"""
from __future__ import annotations

import copy
import json
import logging
import re
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional, Tuple

from app.agents import capabilities, store
from app.agents.config import LeadgenConfig, SocialConfig, SupportConfig
from app.agents.config import store as config_store
from app.agents.llm import AgentRuntimeError, get_llm
from app.agents.prompts import leadgen_system, social_system, support_system

logger = logging.getLogger(__name__)

PLATFORM_LIMITS = {"twitter": 280, "linkedin": 3000, "instagram": 2200, "facebook": 2000}
KIND_LABEL = {"support": "Support", "social": "Social", "leadgen": "Lead Gen"}


def sync_agent_status() -> None:
    """Paused agent types show as offline on the fleet board."""
    from app.agents import orchestrator

    for agent in store.AGENTS:
        if agent["type"] == "orchestrator":  # no Settings entry: it's "on" while a goal is set
            enabled = orchestrator.STATE.get("goal") is not None
        else:
            enabled = config_store.get(agent["type"]).enabled
        if not enabled:
            agent["status"] = "offline"
        elif agent["status"] == "offline":
            agent["status"] = "online"


def _require_enabled(cfg, kind: str) -> None:
    if not cfg.enabled:
        raise AgentRuntimeError(f"The {KIND_LABEL[kind]} agent is paused in Settings", 409)


@asynccontextmanager
async def working(agent_id: str, dry_run: bool = False):
    agent = store.get_agent(agent_id)
    if dry_run or agent is None:
        yield agent
        return
    agent["status"] = "busy"
    try:
        yield agent
        agent["status"] = "online"
    except AgentRuntimeError:
        # Upstream/LLM trouble shows on the fleet board; the agent itself is fine.
        agent["status"] = "warning"
        raise
    except Exception:
        agent["status"] = "error"
        raise


def _meta(result) -> Dict[str, Any]:
    return {"source": result.source, "model": result.model, "usage": result.usage, "runId": result.run_id}


TEMPLATE_META = {"source": "template", "model": None, "usage": {}}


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
        "knowledge_gaps": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Questions about company policy or product facts you needed but the knowledge base "
                           "did not answer, phrased for the owner (e.g. 'What is the max upload size?'). Empty if none.",
        },
    },
    "required": ["reply", "needs_escalation", "escalation_reason", "sentiment", "suggested_status", "knowledge_gaps"],
    "additionalProperties": False,
}


def _transcript(messages: List[Dict[str, Any]]) -> str:
    role = {"customer": "Customer", "agent": "Support", "system": "System"}
    return "\n".join(f"{role.get(m.get('type'), 'Note')}: {m.get('content', '')}" for m in messages[-20:])


async def _support_knowledge(topic: str):
    """Grounding for a support reply: approved public knowledge, plus related drafts (shown, never used).

    Uses the knowledge base (kb schema) when it exists; until then, the legacy vault.
    """
    from app.knowledge import store as kb_store

    if await kb_store.ready():
        try:
            found = await kb_store.search(topic, audience="public", k=4)
            articles = [{"title": r["heading"],          # breadcrumb: "Doc title > Section"
                         "content": r["content"] + (" (Note: this document is past its review date.)" if r["stale"] else ""),
                         "path": r["path"]}
                        for r in found["results"]]
            drafts = await kb_store.matching_drafts(topic)
            return articles, [{"id": str(d["id"]), "title": d["title"], "source": "kb"} for d in drafts]
        except Exception as exc:
            logger.warning("knowledge base search failed, falling back to the vault: %s", exc)
    articles = store.search_vault(topic, "support")  # confirmed answers only
    unconfirmed = store.search_vault(topic, "support", status="needs_review")
    return articles, [{"id": a["id"], "title": a["title"], "source": "vault"} for a in unconfirmed]


async def support_reply(
    conv_id: str,
    *,
    instructions: Optional[str] = None,
    messages_override: Optional[List[Dict[str, Any]]] = None,
    send: bool = False,
    cfg: Optional[SupportConfig] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    cfg = cfg or config_store.get("support")
    _require_enabled(cfg, "support")
    conv = store.CONVERSATIONS.get(conv_id)
    if conv is None:
        raise KeyError(conv_id)
    if dry_run:
        conv = copy.deepcopy(conv)
        send = False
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
    topic = f"{conv.get('subject', '')} {last_customer}"
    articles, unconfirmed = await _support_knowledge(topic)  # approved answers only
    kb = "\n\n".join(f"[{a['title']}]\n{a['content']}" for a in articles) or (
        "(No confirmed article covers this. Do not state any policy, price, limit, timeline or product "
        "behaviour: say you are confirming with the team and will follow up.)"
    )
    system = support_system(cfg)

    llm = get_llm()
    async with working(agent_id, dry_run) as agent:
        if llm.available:
            prompt = (
            f"Customer: {conv['userName']} <{conv['email']}> — plan: {conv['plan']}, "
            f"priority: {conv['priority']}, ticket {conv['ticketNumber']}.\n\n"
            f"<knowledge_base>\n{kb}\n</knowledge_base>\n\n"
            f"<transcript>\n{_transcript(history)}\n</transcript>\n\n"
            + (f"Operator guidance for this reply: {instructions}\n\n" if instructions else "")
            + "Write the next support reply to the customer."
            )
            result = await llm.generate(system=system, prompt=prompt, max_tokens=4000,
                                        model=cfg.model, effort=cfg.effort, json_schema=SUPPORT_SCHEMA,
                                        purpose="support.reply", essential=True)
            data = result.data or {}
            meta = _meta(result)
        else:
            data = {
                "reply": (
                    f"Hi {conv['userName'].split()[0]}, thanks for reaching out about this. "
                    + (articles[0]["content"] if articles
                       else "I'm confirming the details with the team and will follow up shortly.")
                ),
                "needs_escalation": conv["priority"] == "critical",
                "escalation_reason": "Critical priority" if conv["priority"] == "critical" else "",
                "sentiment": "neutral",
                "suggested_status": "active",
                "knowledge_gaps": [],
            }
            meta = dict(TEMPLATE_META)

        agent_name = agent["name"] if agent else "Support Agent"
        needs_escalation = bool(data.get("needs_escalation"))
        auto_escalated = False
        sent_message = None
        verdict = None
        if not dry_run:
            from app.agents import review

            # Only what we retrieved can vouch for a figure; the customer's own messages cannot.
            verdict = await review.expert_verdict("support reply", data["reply"], context=_transcript(history),
                                                  trusted=[a["content"] for a in articles])
        held = bool(send and verdict and not verdict["passed"])
        send = send and not held
        if not dry_run:
            if held:
                store.log_activity(agent_id, f"Held reply for {conv['ticketNumber']}",
                                   verdict["summary"][:160], "Held", "amber")
            if send:
                sent_message = store.append_message(conv, "agent", data["reply"], agent_name)
                conv["unread"] = 0
                if data.get("suggested_status"):
                    conv["status"] = data["suggested_status"]
            if needs_escalation:
                reason = data.get("escalation_reason") or "Needs a human"
                if cfg.autoEscalation and conv["status"] != "escalated":
                    conv["status"] = "escalated"
                    store.append_message(conv, "system", f"Auto-escalated by {agent_name}: {reason}")
                    auto_escalated = True
                store.log_activity(agent_id,
                                   f"{'Auto-escalated' if auto_escalated else 'Flagged'} {conv['ticketNumber']}",
                                   reason, "Escalated", "amber")
            store.log_activity(agent_id, f"{'Replied to' if send else 'Drafted reply for'} {conv['ticketNumber']}",
                               f"{conv['userName']} — {conv['lastMessage'][:60]}")

    return {
        "conversationId": conv_id,
        "reply": data["reply"],
        "needsEscalation": needs_escalation,
        "autoEscalated": auto_escalated,
        "escalationReason": data.get("escalation_reason") or None,
        "sentiment": data.get("sentiment"),
        "suggestedStatus": data.get("suggested_status"),
        "sources": [a["title"] for a in articles],
        # Unapproved documents that match this ticket: approving them lets the agent use them.
        "unconfirmedTopics": unconfirmed,
        "knowledgeGaps": [g.strip() for g in (data.get("knowledge_gaps") or []) if isinstance(g, str) and g.strip()][:5],
        "sentMessage": sent_message,
        # The product expert's view (EXPERT_GATE). held: asked to send, but it did not pass.
        "expert": verdict,
        "held": held,
        "systemPrompt": system if dry_run else None,
        **meta,
    }


# ════════════════════════════════════════════════════════════
# LEADS
# ════════════════════════════════════════════════════════════

SUBSCORES = ("problemFit", "intentSignals", "profileFit", "accessibility")

# The model rates each dimension; the overall score is computed here from the
# weights in Settings, so changing weights changes scores deterministically.
SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "problemFit": {"type": "integer", "description": "0-100: how well their problem matches what we solve"},
        "intentSignals": {"type": "integer", "description": "0-100: evidence they are looking to act soon"},
        "profileFit": {"type": "integer", "description": "0-100: match against the ideal customer profile"},
        "accessibility": {"type": "integer", "description": "0-100: how reachable they are"},
        "rationale": {"type": "string", "description": "2-3 sentences"},
        "painPoints": {"type": "array", "items": {"type": "string"}},
        "intentEvidence": {"type": "array", "items": {"type": "string"}},
    },
    "required": [*SUBSCORES, "rationale", "painPoints", "intentEvidence"],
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


async def score_lead(lead_data: Dict[str, Any], *, cfg: Optional[LeadgenConfig] = None, dry_run: bool = False) -> Dict[str, Any]:
    cfg = cfg or config_store.get("leadgen")
    _require_enabled(cfg, "leadgen")
    if dry_run:
        lead = {**store.LEADS.get(lead_data["id"], {}), **lead_data}
    else:
        lead = store.upsert_lead(lead_data)
    agent_id = store.ROUTING["lead_score"]
    system = leadgen_system(cfg)
    llm = get_llm()
    async with working(agent_id, dry_run):
        if llm.available:
            result = await llm.generate(
                system=system,
                prompt=f"<lead>\n{_lead_brief(lead)}\n</lead>\n\nRate this lead on each dimension.",
                max_tokens=4000, model=cfg.model, effort=cfg.effort, json_schema=SCORE_SCHEMA, purpose="leadgen.score",
            )
            data = result.data or {}
            meta = _meta(result)
        else:
            # Offsets cancel out under the default weights, so re-scoring a lead is stable
            # (no drift), while custom weights still visibly move the result.
            base = min(max(_clamp(lead.get("score") or 60), 5), 95)
            data = {"problemFit": base + 5, "intentSignals": base - 5, "profileFit": base, "accessibility": base,
                    "rationale": "Template mode: sub-scores derived from the existing score.",
                    "painPoints": [lead.get("painPoint", "")] if lead.get("painPoint") else [], "intentEvidence": []}
            meta = dict(TEMPLATE_META)

        for k in SUBSCORES:
            data[k] = _clamp(data.get(k))
        data["score"] = cfg.scoringWeights.combine(data)
        data["qualifies"] = data["score"] >= cfg.qualifyThreshold
        data["recommendedStage"] = "qualified" if data["qualifies"] else "discovered"

        if not dry_run:
            for k in (*SUBSCORES, "score"):
                lead[k] = data[k]
            lead["scoredAt"] = store.now().isoformat()
            # Only auto-advance; never move a lead backwards in the pipeline.
            if lead.get("stage") == "discovered" and data["qualifies"]:
                lead["stage"] = "qualified"
            store.log_activity(agent_id, f"Scored lead {lead.get('name', lead['id'])}",
                               f"{data['score']}/100 — {lead.get('source', '')}",
                               "Qualified" if data["qualifies"] else None, "violet")
    return {"lead": lead, **data, "systemPrompt": system if dry_run else None, **meta}


OUTREACH_SCHEMA = {
    "type": "object",
    "properties": {
        "subject": {"type": "string", "description": "Email subject; empty string for DMs"},
        "message": {"type": "string"},
    },
    "required": ["subject", "message"],
    "additionalProperties": False,
}


async def draft_outreach(lead_data: Dict[str, Any], channel: str, instructions: Optional[str],
                         *, cfg: Optional[LeadgenConfig] = None, dry_run: bool = False) -> Dict[str, Any]:
    cfg = cfg or config_store.get("leadgen")
    _require_enabled(cfg, "leadgen")
    lead = {**store.LEADS.get(lead_data["id"], {}), **lead_data} if dry_run else store.upsert_lead(lead_data)
    agent_id = store.ROUTING["lead_outreach"]
    llm = get_llm()
    async with working(agent_id, dry_run):
        if llm.available:
            result = await llm.generate(
                system=leadgen_system(cfg),
                prompt=(
                    f"<lead>\n{_lead_brief(lead)}\n</lead>\n\nChannel: {channel}\n"
                    + (f"Operator guidance: {instructions}\n" if instructions else "")
                    + "Write the first-touch outreach message."
                ),
                max_tokens=2000, model=cfg.model, effort=cfg.effort, json_schema=OUTREACH_SCHEMA, purpose="leadgen.outreach",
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
            meta = dict(TEMPLATE_META)

        draft = {"id": store.new_id("draft"), "leadId": lead["id"], "channel": channel,
                 "subject": data.get("subject") or None, "message": data["message"], "status": "draft", **meta}
        from app.agents import review

        verdict = await review.expert_verdict(
            "outreach message", f"{draft['subject'] or ''}\n\n{draft['message']}".strip(),
            context=_lead_brief(lead), trusted=[_lead_brief(lead), instructions or ""])
        if verdict:
            draft["expert"] = verdict
        if not dry_run:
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
            **capabilities.FIELDS,
        },
        "required": ["variants", "hashtags", *capabilities.FIELDS],
        "additionalProperties": False,
    }


def find_prohibited(text: str, words: List[str]) -> List[str]:
    lowered = text.lower()
    hits = []
    for w in words:
        pattern = r"(?<!\w)" + re.escape(w.lower()) + r"(?!\w)"
        if re.search(pattern, lowered):
            hits.append(w)
    return hits


# Opening styles the autopilot rotates through, so the feed doesn't open every post the same way.
# Each post records its hook, so the orchestrator can later compare which ones earn visits.
HOOKS: Dict[str, str] = {
    "situation": "Open with a specific job-site or office situation the reader will recognise.",
    "opinion": "Open with a clear, defensible opinion that cuts against how most crews do it.",
    "question": "Open with one pointed, specific question (not a rhetorical 'ever wondered').",
    "how-to": "Open by promising one concrete how-to, then deliver it in a few short steps.",
    "mistake": "Open with a common, costly mistake, then the fix.",
}


async def _post_grounding(brief: str) -> Tuple[str, List[str]]:
    """Approved product documentation relevant to the brief (knowledge base), if there is any."""
    if not brief.strip():
        return "", []
    try:
        from app.knowledge import store as kb_store

        if not await kb_store.ready():
            return "", []
        found = await kb_store.search(brief, audience="public", k=3)
    except Exception as exc:  # noqa: BLE001 - grounding is a bonus; a missing KB must not stop a post
        logger.info("no knowledge grounding for post: %s", exc)
        return "", []
    rows = [r for r in found.get("results") or [] if not r.get("stale")]
    text = "\n\n".join(f"[{r['heading']}]\n{r['content']}" for r in rows)[:3000]
    return text, [r["path"] for r in rows]


async def generate_post(brief: str, platforms: List[str], post_type: str, campaign_id: Optional[str],
                        *, cfg: Optional[SocialConfig] = None, dry_run: bool = False,
                        origin: str = "operator", hook: Optional[str] = None) -> Dict[str, Any]:
    from app.agents import exemplars, facts

    cfg = cfg or config_store.get("social")
    _require_enabled(cfg, "social")
    platforms = [p for p in platforms if p in PLATFORM_LIMITS] or ["twitter"]
    agent_id = store.ROUTING["social_post"]
    campaign = next((c for c in store.CAMPAIGNS if c["id"] == campaign_id), None)
    system = social_system(cfg)
    llm = get_llm()
    grounding, grounding_paths = ("", [])
    feature_idea: Optional[str] = None  # what the topic needed that Pretzel lacks, when the post had to avoid it
    async with working(agent_id, dry_run):
        if llm.available:
            grounding, grounding_paths = await _post_grounding(brief)
            limits = ", ".join(f"{p}: max {PLATFORM_LIMITS[p]} characters" for p in platforms)
            prompt = (
                    exemplars.social(platforms) + exemplars.recent_posts()
                    + (f"<product_docs>\nApproved product documentation on this topic. Facts here are confirmed "
                       f"and you may use them.\n\n{grounding}\n</product_docs>\n\n" if grounding else "")
                    + f"Post type: {post_type}\nPlatforms and hard limits: {limits}\n"
                    + (f"Opening: {HOOKS[hook]}\n" if hook in HOOKS else "")
                    + (f"Campaign: {campaign['name']} — {campaign['description']}\n" if campaign else "")
                    + f"Brief from the operator:\n{brief or '(none — pick a useful topic for our audience)'}\n\n"
                    "Write one variant per platform."
                    + (f"\n\n{capabilities.FEATURE_RULES}" if post_type == capabilities.FEATURE_QUESTION else "")
            )
            ask = dict(system=system, max_tokens=3000, model=cfg.model, effort=cfg.effort,
                       json_schema=_social_schema(platforms), purpose="social.post")
            result = await llm.generate(prompt=prompt, **ask)
            data = result.data or {}
            meta = _meta(result)
            broken = capabilities.issues({"type": post_type, "variants": data.get("variants"),
                                          **capabilities.read(data)})
            if broken:  # one rewrite; if it still breaks the rule, approve_post refuses it
                if post_type != capabilities.FEATURE_QUESTION:
                    feature_idea = capabilities.read(data)["productGap"]
                try:
                    result = await llm.generate(prompt=(
                        f"{prompt}\n\nYour first draft can't be used:\n"
                        + "\n".join(f"- {b}" for b in broken)
                        + f"\n\n<first_draft>\n{json.dumps(data.get('variants'), ensure_ascii=False)}\n</first_draft>\n\n"
                        + ("Write it again and fix that." if post_type == capabilities.FEATURE_QUESTION else
                           "Write a new post about the closest thing Pretzel does today. Nothing in it may need or "
                           "recommend a step Pretzel can't do. productGap is then empty.")), **ask)
                    data, meta = result.data or data, _meta(result)
                except AgentRuntimeError as exc:
                    logger.warning("could not rewrite an off-product post: %s", exc)
        else:
            text = brief.strip() or ("Change order agreed on site? In Project Pretzel it gets "
                                     "submitted, then approved or rejected, with the photos attached.")
            data = {"variants": {p: text for p in platforms}, "hashtags": []}
            meta = dict(TEMPLATE_META)

        variants = {p: str((data.get("variants") or {}).get(p) or "") for p in platforms}
        hashtags = list(dict.fromkeys([*cfg.brandedHashtags, *data.get("hashtags", [])]))
        post = {"id": store.new_id("post"), "platforms": platforms, "type": post_type, "variants": variants,
                "hashtags": hashtags, "campaignId": campaign_id, "systemPrompt": system if dry_run else None,
                "brief": brief, "origin": origin, "createdAt": store.now().isoformat(),
                # credited to the hook only if Claude was told to use it: the template ignores it
                "hook": hook if hook in HOOKS and meta.get("source") == "claude" else None,
                "factsVersion": facts.version(), **capabilities.read(data),
                "featureIdea": feature_idea,
                "grounding": grounding or None, "groundingPaths": grounding_paths or None, **meta}
        from app.agents.social_ops import persist, track_post  # local: social_ops imports this module
        track_post(post, cfg)  # the human approves the exact text that goes out, UTM links included

        # Platform limits are checked on the final text (links tagged, X links removed). An
        # over-long variant is rewritten shorter, never cut off: a sliced post reads as a broken
        # sentence, and in auto mode nobody would see it before it went out.
        over = over_limit(post["variants"])
        if over and llm.available:
            try:
                post["variants"].update(await _shorten(system, post["variants"], over, cfg))
                post["shortened"] = over
                track_post(post, cfg)
            except AgentRuntimeError as exc:
                logger.warning("could not shorten over-long post %s: %s", post["id"], exc)
            over = over_limit(post["variants"])
        flagged = sorted({w for v in post["variants"].values() for w in find_prohibited(v, cfg.prohibitedWords)})
        post.update(flaggedWords=flagged, overLimit=over,
                    status="needs_review" if flagged or over or capabilities.issues(post) else "draft",
                    originalVariants=dict(post["variants"]))  # what the agent wrote, to measure human edits
        from app.agents import review  # rules always; the Claude reviewer here only in shadow mode
        await review.review_post(post, cfg, critic_on=review.shadow_mode() and llm.available and not dry_run)
        if not dry_run:
            store.POSTS.insert(0, post)
            persist()
            store.log_activity(agent_id, f"Drafted {post_type} post", f"{', '.join(platforms)} — {brief[:60] or 'auto topic'}",
                               "Too long" if over else "Flagged" if flagged else None, "red")
    return post


def over_limit(variants: Dict[str, str]) -> List[str]:
    """Platforms whose variant is longer than the platform allows (X counts each link as 23)."""
    from app.agents.social_ops import counted_length

    return [p for p, v in variants.items() if counted_length(p, v) > PLATFORM_LIMITS.get(p, 10**6)]


SHORTEN_MARGIN = 0.9  # aim under the limit, so the rewrite doesn't land on the edge again


async def _shorten(system: str, variants: Dict[str, str], platforms: List[str], cfg: SocialConfig) -> Dict[str, str]:
    """One rewrite pass that brings over-long variants under their platform limit."""
    targets = {p: int(PLATFORM_LIMITS[p] * SHORTEN_MARGIN) for p in platforms}
    drafts = "\n\n".join(f"<{p} limit=\"{targets[p]}\">\n{variants[p]}\n</{p}>" for p in platforms)
    result = await get_llm().generate(
        system=system,
        prompt=("These post variants are too long for their platform. Rewrite each one to at most the given "
                "number of characters (on twitter every link counts as 23). Keep the point, the voice and the "
                "call to action; cut words, not meaning. Copy any link exactly as written.\n\n" + drafts),
        max_tokens=3000, model=cfg.model, effort=cfg.effort, purpose="social.shorten",
        json_schema={"type": "object",
                     "properties": {"variants": {"type": "object",
                                                 "properties": {p: {"type": "string"} for p in platforms},
                                                 "required": platforms, "additionalProperties": False}},
                     "required": ["variants"], "additionalProperties": False},
    )
    out = (result.data or {}).get("variants") or {}
    return {p: str(out[p]).strip() for p in platforms if str(out.get(p) or "").strip()}
