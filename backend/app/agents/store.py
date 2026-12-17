"""
In-memory state for the agent fleet.

This is the single source of truth the API reads from and the runtime writes to.
It is process-local and resets on restart — fine for one Railway replica and
for development. The SQLAlchemy models in app/models/agents.py are the target
schema when this moves to Postgres (see the PR notes).

All records use the camelCase shapes the Next.js pages already render, so the
frontend can consume them without per-page mapping.
"""
from __future__ import annotations

import datetime as dt
import itertools
from typing import Any, Dict, List, Optional

_ids = itertools.count(1)


def new_id(prefix: str) -> str:
    return f"{prefix}-{next(_ids)}"


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def time_ago(ts: dt.datetime) -> str:
    secs = int((now() - ts).total_seconds())
    if secs < 60:
        return "just now"
    if secs < 3600:
        return f"{secs // 60}m ago"
    if secs < 86400:
        return f"{secs // 3600}h ago"
    return f"{secs // 86400}d ago"


def clock(ts: dt.datetime) -> str:
    return ts.strftime("%I:%M %p").lstrip("0")  # portable (no %-I on Windows)


# ════════════════════════════════════════════════════════════
# AGENTS
# ════════════════════════════════════════════════════════════

AGENTS: List[Dict[str, Any]] = [
    {"id": "sa-1", "name": "Support Agent Alpha", "type": "support", "status": "online", "description": "Handles billing & account inquiries", "handle": "@support-alpha"},
    {"id": "sa-2", "name": "Support Agent Beta", "type": "support", "status": "online", "description": "Technical support & troubleshooting", "handle": "@support-beta"},
    {"id": "sa-3", "name": "Support Agent Gamma", "type": "support", "status": "online", "description": "General inquiries & onboarding", "handle": "@support-gamma"},
    {"id": "ma-1", "name": "Social Agent Prime", "type": "social", "status": "online", "description": "LinkedIn content & engagement", "handle": "@social-prime"},
    {"id": "ma-2", "name": "Social Agent Duo", "type": "social", "status": "online", "description": "Twitter monitoring & replies", "handle": "@social-duo"},
    {"id": "lg-1", "name": "Lead Gen Scout", "type": "leadgen", "status": "online", "description": "Reddit & forum prospecting", "handle": "@lead-scout"},
    {"id": "lg-2", "name": "Lead Gen Hunter", "type": "leadgen", "status": "online", "description": "Lead scoring & qualification", "handle": "@lead-hunter"},
    {"id": "lg-3", "name": "Lead Gen Tracker", "type": "leadgen", "status": "online", "description": "Outreach drafting", "handle": "@lead-tracker"},
    {"id": "or-1", "name": "Growth Orchestrator", "type": "orchestrator", "status": "online", "description": "Paces the monthly goal and steers the other agents", "handle": "@orchestrator"},
]

# Which agent picks up which job type.
ROUTING = {
    "support_reply": "sa-3",
    "lead_score": "lg-2",
    "lead_outreach": "lg-3",
    "social_post": "ma-1",
}


def get_agent(agent_id: str) -> Optional[Dict[str, Any]]:
    return next((a for a in AGENTS if a["id"] == agent_id), None)


# ════════════════════════════════════════════════════════════
# ACTIVITY FEED
# ════════════════════════════════════════════════════════════

ACTIVITIES: List[Dict[str, Any]] = []


def log_activity(
    agent_id: str,
    action: str,
    detail: str,
    badge: Optional[str] = None,
    badge_color: Optional[str] = None,
) -> Dict[str, Any]:
    agent = get_agent(agent_id) or {"name": agent_id, "type": "support"}
    entry = {
        "id": new_id("act"),
        "agentId": agent_id,
        "agentType": agent["type"],
        "agentName": agent["name"],
        "action": action,
        "detail": detail,
        "createdAt": now(),
        "badge": badge,
        "badgeColor": badge_color,
    }
    ACTIVITIES.insert(0, entry)
    del ACTIVITIES[200:]
    return entry


def serialize_activity(a: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in a.items() if k != "createdAt" and v is not None}
    out["timestamp"] = time_ago(a["createdAt"])
    out["createdAt"] = a["createdAt"].isoformat()
    return out


# ════════════════════════════════════════════════════════════
# SUPPORT CONVERSATIONS
# ════════════════════════════════════════════════════════════

def _msg(kind: str, content: str, agent_name: Optional[str] = None) -> Dict[str, Any]:
    m = {"id": new_id("m"), "type": kind, "content": content, "timestamp": clock(now())}
    if agent_name:
        m["agentName"] = agent_name
    return m


_CONV_SEED = [
    ("1", "Sarah Mitchell", "sarah@acme.com", "Enterprise", "active", "critical", ["Enterprise", "Technical"],
     "Hi, our team has been getting 500 Internal Server Errors on the API for the past hour. This is blocking our checkout flow. Very urgent."),
    ("2", "Mike Rodriguez", "mike@techcorp.io", "Pro", "active", "medium", ["Billing"], "Can I get a refund for last month? We barely used the project seats."),
    ("3", "Jessica Taylor", "jessica@startup.co", "Starter", "waiting", "low", ["Integration"], "How do I connect Zapier so new projects create a Slack channel?"),
    ("4", "David Kim", "david@enterprise.com", "Enterprise", "escalated", "critical", ["Enterprise", "Urgent"], "Urgent: our whole team lost dashboard access after this morning's SSO change."),
    ("5", "Emily Chen", "emily@design.studio", "Pro", "waiting", "low", ["Feature"], "Feature request: dark mode for the mobile app please!"),
    ("6", "James Wilson", "james@smallbiz.com", "Starter", "active", "medium", ["Billing"], "When does my billing cycle reset? I upgraded mid-month."),
    ("7", "Anna Lopez", "anna@saas.co", "Pro", "active", "high", ["Technical"], "Our webhook isn't firing on payment success from PretzelKnot invoices."),
    ("8", "Robert Brown", "robert@bigco.org", "Enterprise", "waiting", "high", ["Enterprise", "Security"], "Need help with SSO configuration for our Okta tenant."),
    ("9", "Lisa Wang", "lisa@freelance.net", "Starter", "resolved", "low", ["Data"], "Can I export my project data to CSV?"),
    ("10", "Tom Martinez", "tom@mobile.app", "Pro", "active", "medium", ["Integration"], "Is there an integration with Salesforce for syncing contractors?"),
    ("11", "Karen Lee", "karen@consulting.com", "Enterprise", "escalated", "high", ["Enterprise", "Feature"], "We need custom reporting permissions per project role."),
    ("12", "Chris Evans", "chris@ecommerce.io", "Starter", "waiting", "medium", ["Account"], "Password reset email never arrives."),
    ("13", "Amanda White", "amanda@techcorp.io", "Pro", "active", "medium", ["Technical"], "Can we get an API rate limit increase? We're syncing a lot of documents."),
    ("14", "Daniel Park", "daniel@bigco.org", "Enterprise", "active", "high", ["Enterprise", "Migration"], "We're migrating from Procore — can you help move our project data?"),
    ("15", "Rachel Green", "rachel@startup.co", "Starter", "waiting", "medium", ["Billing"], "Please cancel my subscription."),
]

CONVERSATIONS: Dict[str, Dict[str, Any]] = {}
for cid, name, email, plan, status, prio, tags, first in _CONV_SEED:
    CONVERSATIONS[cid] = {
        "id": cid,
        "userName": name,
        "email": email,
        "plan": plan,
        "status": status,
        "priority": prio,
        "tags": tags,
        "unread": 1 if status != "resolved" else 0,
        "ticketNumber": f"#{4820 + int(cid)}",
        "lastMessage": first[:80],
        "updatedAt": now(),
        "messages": [_msg("customer", first)],
        # Seeded example, not a real ticket: no ticket source is wired in yet.
        # The dashboard shows a "sample data" notice while any of these remain.
        "sample": True,
    }


def serialize_conversation(c: Dict[str, Any], with_messages: bool = True) -> Dict[str, Any]:
    out = {k: v for k, v in c.items() if k not in ("updatedAt", "messages")}
    out["timestamp"] = time_ago(c["updatedAt"]).replace(" ago", "")
    if with_messages:
        out["messages"] = c["messages"]
    return out


def append_message(conv: Dict[str, Any], kind: str, content: str, agent_name: Optional[str] = None) -> Dict[str, Any]:
    msg = _msg(kind, content, agent_name)
    conv["messages"].append(msg)
    conv["lastMessage"] = content[:80]
    conv["updatedAt"] = now()
    return msg


# ════════════════════════════════════════════════════════════
# LEADS
# ════════════════════════════════════════════════════════════

LEADS: Dict[str, Dict[str, Any]] = {
    l["id"]: l
    for l in [
        {"id": "l1", "name": "Alex Thornton", "handle": "@alex_t", "company": "TechStart Inc", "role": "Founder", "source": "Reddit r/SaaS", "sourcePlatform": "reddit", "painPoint": "Support team overwhelmed, looking for automation", "score": 85, "stage": "discovered", "dateDiscovered": "2h ago"},
        {"id": "l2", "name": "Priya Sharma", "handle": "priya@startup.io", "company": "StartupIO", "role": "CTO", "source": "IndieHackers", "sourcePlatform": "indiehackers", "painPoint": "Need better lead tracking from community", "score": 72, "stage": "discovered", "dateDiscovered": "3h ago"},
        {"id": "l3", "name": "Marcus Chen", "handle": "@marcuschen", "company": "ScaleUp Co", "role": "Head of Support", "source": "Twitter", "sourcePlatform": "twitter", "painPoint": "Customer churn at 15%, need retention help", "score": 91, "stage": "discovered", "dateDiscovered": "4h ago"},
    ]
}
for _lead in LEADS.values():
    _lead["sample"] = True  # seeded example; see CONVERSATIONS

STAGES = ["discovered", "qualified", "contacted", "responded", "meeting_scheduled", "converted"]

LEAD_FIELDS = {
    "id", "name", "handle", "company", "role", "source", "sourcePlatform", "painPoint", "score",
    "stage", "agentId", "agentName", "dateDiscovered", "industry", "companySize", "location",
    "problemFit", "intentSignals", "profileFit", "accessibility", "notes", "outreachHistory",
}


def upsert_lead(data: Dict[str, Any]) -> Dict[str, Any]:
    """Merge client-supplied lead context into the store (whitelisted fields only)."""
    clean = {k: v for k, v in data.items() if k in LEAD_FIELDS and v is not None}
    lead = LEADS.setdefault(clean["id"], {"id": clean["id"], "stage": "discovered", "score": 0})
    lead.update(clean)
    return lead


OUTREACH_DRAFTS: List[Dict[str, Any]] = []

# ════════════════════════════════════════════════════════════
# SOCIAL
# ════════════════════════════════════════════════════════════

CAMPAIGNS: List[Dict[str, Any]] = [
    {"id": "camp1", "name": "Q1 Product Launch", "status": "active", "description": "Multi-platform campaign announcing our new AI agent features and enterprise capabilities", "platforms": ["twitter", "linkedin", "instagram"], "reach": 45200, "engagementRate": 8.3, "clicks": 3240, "startDate": "Feb 1", "endDate": "Mar 31", "progress": 65},
    {"id": "camp2", "name": "Developer Relations", "status": "active", "description": "Technical content for builders integrating with the Pretzel API", "platforms": ["linkedin", "twitter"], "reach": 18700, "engagementRate": 12.1, "clicks": 1890, "startDate": "Jan 15", "endDate": "Jun 30", "progress": 40},
    {"id": "camp3", "name": "Customer Success Stories", "status": "draft", "description": "Contractor and GC stories from PretzelKnot", "platforms": ["linkedin"], "reach": 0, "engagementRate": 0, "clicks": 0, "startDate": "Apr 1", "endDate": "May 31", "progress": 0},
    {"id": "camp4", "name": "#BuildInPublic March", "status": "completed", "description": "Weekly build-in-public updates", "platforms": ["twitter"], "reach": 62100, "engagementRate": 15.4, "clicks": 4850, "startDate": "Mar 1", "endDate": "Mar 31", "progress": 100},
]

POSTS: List[Dict[str, Any]] = []

ENGAGEMENT: List[Dict[str, Any]] = [
    {"id": "e1", "platform": "twitter", "userName": "Sarah Chen", "actionType": "comment", "content": "This is exactly what our site supers needed!", "sentiment": "positive", "timeAgo": "2m ago"},
    {"id": "e2", "platform": "linkedin", "userName": "Michael Rodriguez", "actionType": "share", "content": "Great insights on coordinating subs.", "sentiment": "positive", "timeAgo": "5m ago"},
]

# ════════════════════════════════════════════════════════════
# KNOWLEDGE VAULT (grounding for the support agent)
# ════════════════════════════════════════════════════════════

VAULT: List[Dict[str, Any]] = [
    {"id": "kv-1", "category": "support", "title": "Refund Policy", "content": "Refunds can be requested within 30 days of a charge. Support cannot issue refunds directly; billing reviews every request within 2 business days.", "tags": ["billing", "refund"]},
    {"id": "kv-2", "category": "support", "title": "Account Access & SSO", "content": "SSO (Okta, Azure AD, Google) is configured by workspace admins under Settings → Security. If an SSO change locks users out, admins can sign in with the break-glass owner account; otherwise escalate to the security team.", "tags": ["sso", "login", "account"]},
    {"id": "kv-3", "category": "support", "title": "Password Reset", "content": "Reset emails come from no-reply@projectpretzel.org and can take 5 minutes. Ask the user to check spam and allowlist the sender. If still missing after 15 minutes, escalate to account support.", "tags": ["password", "account"]},
    {"id": "kv-4", "category": "support", "title": "Data Export", "content": "Project data can be exported to CSV from Project → Settings → Export. Documents export as a ZIP.", "tags": ["export", "data"]},
    {"id": "kv-5", "category": "support", "title": "Incidents & API Errors", "content": "For 5xx API errors, check status.projectpretzel.org first. Collect request IDs and timestamps from the customer and escalate to engineering for anything lasting over 15 minutes.", "tags": ["api", "errors", "incident"]},
    {"id": "kv-6", "category": "social", "title": "Brand Voice Guidelines", "content": "Practical, confident, a little dry-witted. Written for builders and operators.", "tags": ["brand", "voice"]},
    {"id": "kv-7", "category": "leadgen", "title": "Ideal Customer Profile", "content": "Construction and trades businesses, 5–500 people, with pain around contractor coordination, project communication and documents.", "tags": ["icp", "targeting"]},
]


_STOP = {"this", "that", "with", "have", "been", "from", "your", "what", "when", "they", "there", "about",
         "would", "could", "please", "thanks", "hello", "very", "just", "into", "after", "before", "need", "help"}


def _tokens(text: str) -> set:
    import re

    out = set()
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if len(w) < 3 or w in _STOP:
            continue
        out.add(w[:-1] if w.endswith("s") and len(w) > 4 else w)  # crude plural folding
    return out


def search_vault(query: str, category: str = "support", limit: int = 3) -> List[Dict[str, Any]]:
    """Keyword-overlap relevance — enough to ground replies until a vector index exists."""
    q = _tokens(query)
    scored = []
    for art in VAULT:
        if art["category"] not in (category, "general"):
            continue
        title_tags = _tokens(art["title"] + " " + " ".join(art["tags"]))
        body = _tokens(art["content"])
        score = 2 * len(q & title_tags) + len(q & body)  # title/tag hits weigh double
        scored.append((score, art))
    scored.sort(key=lambda x: x[0], reverse=True)
    hits = [a for s, a in scored[:limit] if s > 0]
    return hits
