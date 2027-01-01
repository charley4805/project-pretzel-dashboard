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

# The real roster: one entry per job the backend actually runs. (The fleet used
# to list Alpha/Beta/Gamma support personas and Reddit scouts that did nothing.)
AGENTS: List[Dict[str, Any]] = [
    {"id": "sa-3", "name": "Support Agent", "type": "support", "status": "online", "description": "Drafts replies to Gmail support tickets from confirmed vault answers", "handle": "@support"},
    {"id": "ma-1", "name": "Social Agent", "type": "social", "status": "online", "description": "Writes and publishes posts and campaigns (LinkedIn, X)", "handle": "@social"},
    {"id": "ma-2", "name": "Engagement Agent", "type": "social", "status": "online", "description": "Watches X mentions and LinkedIn comments and drafts replies for approval", "handle": "@engagement"},
    {"id": "lg-2", "name": "Lead Scorer", "type": "leadgen", "status": "online", "description": "Scores imported prospects against the ideal customer profile", "handle": "@lead-scorer"},
    {"id": "lg-3", "name": "Sales Outreach Agent", "type": "leadgen", "status": "online", "description": "Writes and sends cold email sequences, with follow-ups and opt-outs", "handle": "@outreach"},
    {"id": "or-1", "name": "Growth Orchestrator", "type": "orchestrator", "status": "online", "description": "Owns the monthly number and pushes every lever to hit it", "handle": "@orchestrator"},
]

# Which agent picks up which job type.
ROUTING = {
    "support_reply": "sa-3",
    "lead_score": "lg-2",
    "lead_outreach": "lg-3",
    "social_post": "ma-1",
    "engagement": "ma-2",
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


# Support tickets come from Gmail (gmail_tickets.sync). Nothing is seeded: an
# empty console means an empty inbox, not a demo.
CONVERSATIONS: Dict[str, Dict[str, Any]] = {}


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

# Prospects are imported (CSV, Pretzel.io users) and persisted by sales_ops.
LEADS: Dict[str, Dict[str, Any]] = {}

STAGES = ["discovered", "qualified", "contacted", "responded", "meeting_scheduled", "converted", "lost"]

LEAD_FIELDS = {
    "id", "name", "handle", "company", "role", "source", "sourcePlatform", "painPoint", "score",
    "stage", "agentId", "agentName", "dateDiscovered", "industry", "companySize", "location",
    "problemFit", "intentSignals", "profileFit", "accessibility", "notes", "outreachHistory",
    "email", "website", "linkedinUrl", "tags", "createdAt", "updatedAt", "sequence", "unsubscribed",
    "lastContactedAt", "repliedAt",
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

# Campaigns, posts and engagement are created by people and agents, then
# persisted (campaigns_ops, social_state, engagement). Nothing is seeded.
CAMPAIGNS: List[Dict[str, Any]] = []

POSTS: List[Dict[str, Any]] = []

ENGAGEMENT: List[Dict[str, Any]] = []

# ════════════════════════════════════════════════════════════
# KNOWLEDGE VAULT (grounding for the support agent)
# ════════════════════════════════════════════════════════════

# Every seeded article is a QUESTION for the owner, not a fact. The text that
# shipped here before was invented (refund window, SSO, status page...) and the
# agent quoted it to customers. Only articles a person has confirmed
# (status "verified") are used to ground replies; see search_vault.
#   status: "verified" | "needs_review"
#   question: what the owner must answer before the article can be confirmed
# Edits persist via vault_state (vault.json next to the agent settings).

def _q(aid: str, category: str, title: str, question: str, tags: List[str], draft: str = "",
       notes: str = "", sources: Optional[List[str]] = None) -> Dict[str, Any]:
    return {"id": aid, "category": category, "title": title, "content": draft, "tags": tags,
            "status": "needs_review", "question": question, "updatedAt": None, "verifiedAt": None,
            "reviewNotes": notes, "sources": sources or [], "seedRev": SEED_REV}


# Bump when the seed drafts change: vault_state.load() then refreshes any seed
# article nobody has edited yet (an edited article is never overwritten).
SEED_REV = 3

# The drafts below were written from what Pretzel.io's code and the PretzelKnot
# site actually do (see each article's sources), not invented. They are still
# unconfirmed: the agent ignores them until a person confirms each one, and a
# draft that still holds a "[DECIDE: ...]" placeholder cannot be confirmed.
_PLAN_LIMITS_NOTE = (
    "The plan limits in this answer were settled on Dec 17, 2026: the app now enforces what the pricing page sells "
    "(project-pretzel#267, PretzelKnot#171). Confirm only once both are deployed, or a customer will be told a "
    "limit the live app still blocks."
)

VAULT: List[Dict[str, Any]] = [
    _q("kv-1", "support", "Refund policy",
       "Do you give refunds? Within how many days of a charge, who approves them, and how long until the money is back?",
       ["billing", "refund"],
       "Annual plans can be refunded within 30 days of the initial purchase.\n"
       "Monthly plans and 3- or 6-month passes: [DECIDE: refundable or not, and within how many days?]\n"
       "Refunds are approved by [DECIDE: who] and reach the card within [DECIDE: how long]. "
       "Support never promises a refund in a reply; it passes the request on.",
       "The Terms of Service (last updated Jan 15, 2026) only say: \"Refunds are available within 30 days of initial "
       "purchase for annual plans.\" But the pricing page sells no annual plan: only monthly plans, 3- and 6-month passes "
       "and a one-time extension. As written, nothing you sell today is refundable. Decide the policy for what you "
       "actually sell, then update the Terms to match.",
       ["pretzelknot: frontend/src/components/LegalDialog.tsx (TermsContent)",
        "pretzelknot: frontend/src/app/pricing/page.tsx"]),
    _q("kv-8", "support", "Plans, billing cycle & upgrades",
       "Which plans exist and what do they cost? When does the billing cycle reset, and how is an upgrade mid-cycle charged?",
       ["billing", "plan", "pricing", "upgrade", "invoice"],
       "• Lite Renovation: free, no card needed. 1 project, 2 team members. No AI assistant.\n"
       "• Base Pass: $4.99 for 3 months. 1 project, unlimited team members, no AI assistant.\n"
       "• Power Pass: $9.99 for 6 months. Unlimited projects and team members, AI assistant (500 messages a month).\n"
       "  A Project Extension ($3.99, one-time) adds 1 month to a pass.\n"
       "• Base Pro: $14.99/month. 5 active projects, unlimited team members, AI assistant (100 messages a month).\n"
       "• Power Pro: $20.99/month. Unlimited projects and team members, AI assistant (500 messages a month).\n"
       "• Group Base: $49.99/month. 5 managers, 15 active projects. Group Power: $64.99/month. 15 managers, unlimited projects. Both include the AI assistant (500 messages a month).\n"
       "• Extra AI usage: AI Credit Packs, custom pricing.\n"
       "• Pro and Group plans start with a 14-day free trial (one per email address). Projects stay after the trial ends.\n"
       "Monthly plans renew automatically until cancelled. Plans are bought and changed on PretzelKnot under "
       "Account Settings → Billing. Changing plan mid-cycle: [DECIDE: prorated or charged from the next cycle?]",
       _PLAN_LIMITS_NOTE + "\n\nProration is not decided in code: plan changes go through the Stripe billing portal, so it "
       "follows the portal settings in your Stripe dashboard. Also check that the Stripe price IDs in production match "
       "these prices (appsettings.json only has placeholders).",
       ["pretzelknot: frontend/src/app/pricing/page.tsx",
        "project-pretzel: app/subscription/tier_config.py (FEATURE_MATRIX, PLAN_TO_TIER)",
        "pretzelknot: backend/Controllers/BillingController.cs (portal, checkout)"]),
    _q("kv-9", "support", "Cancelling a subscription",
       "How does a customer cancel (self-serve or via support)? When does access end, and what happens to their project data?",
       ["cancel", "cancellation", "subscription", "billing"],
       "To cancel: on PretzelKnot, Account Settings → Billing → Manage Subscription → Cancel Plan. "
       "The plan stays active until the end of the period already paid for, then stops renewing.\n"
       "If cancelling fails (for example during a free trial or with a pending payment), email "
       "support@projectpretzel.org from the account's email address and support cancels it by hand within one business day.\n"
       "After the plan ends the account drops to the free Lite limits (1 project, 2 team members). Projects are not deleted. "
       "[DECIDE: what happens to projects above the Lite limit: read-only, archived, or kept?]\n"
       "To delete the account and its data, email support@projectpretzel.org.",
       "Cancelling is cancel-at-period-end in code. When a subscription is no longer active the app treats the user "
       "as Base (Lite); nothing in code deletes projects, but no rule says what happens to the ones over the limit.",
       ["pretzelknot: backend/Services/Stripe/StripeBillingService.cs (CancelSubscriptionAtPeriodEndAsync)",
        "pretzelknot: frontend/src/app/support/page.tsx (FAQ: cancelling)",
        "project-pretzel: app/subscription/dependencies.py (inactive → Base)",
        "pretzelknot: frontend/src/components/LegalDialog.tsx (account deletion)"]),
    _q("kv-2", "support", "Account access & SSO",
       "Do you offer SSO? With which providers and on which plans? What should a workspace do if users are locked out?",
       ["sso", "login", "account", "access", "locked"],
       "Ways to sign in: email and password, Continue with Google, or a passkey. Two-factor authentication with an "
       "authenticator app can be turned on in account settings.\n"
       "There is no company single sign-on (SAML, Okta, Azure AD) today.\n"
       "Locked out: if you signed up with Google, use Continue with Google (there is no password to reset). Otherwise use "
       "Forgot password on the login page. Lost your authenticator app: [DECIDE: how support verifies identity and resets 2FA]",
       "No recovery codes exist for two-factor, so a lost phone can only be fixed by hand. Decide how support proves it's "
       "really the account owner before switching 2FA off.",
       ["project-pretzel: frontend/app/auth/login/page.tsx (Continue with Google)",
        "project-pretzel: app/webauthn_routes.py, app/mfa_routes.py"]),
    _q("kv-3", "support", "Password reset",
       "Which address sends password-reset emails, how long do they take, and what should support do if one never arrives?",
       ["password", "reset", "login", "account", "email"],
       "Use Forgot password on the Pretzel.io login page. The reset email comes from [DECIDE: sender address] and its link "
       "works for 60 minutes.\n"
       "If it doesn't arrive within a few minutes: check spam and promotions, then request a new one. The page says an "
       "email was sent even when no account uses that address (so nobody can probe which emails have accounts), so "
       "confirm the customer typed the address they signed up with.\n"
       "Accounts created with Google have no password: use Continue with Google.",
       "Emails go out through Resend; the code's default sender is onboarding@resend.dev, which is Resend's test "
       "address and often lands in spam. Check EMAIL_FROM_ADDRESS in production and put that address here.",
       ["project-pretzel: app/auth_routes.py (password reset, PASSWORD_RESET_EXPIRE_HOURS = 1)",
        "project-pretzel: app/config.py (EMAIL_FROM_ADDRESS)"]),
    _q("kv-10", "support", "File uploads (documents & drawings)",
       "What is the maximum upload size, which file types are supported, and what is the workaround for larger files?",
       ["upload", "file", "pdf", "drawing", "document", "attachment"],
       "• Chat attachments: up to 10 MB each. Images (JPG, PNG, GIF, WebP), video (MP4, MOV), PDF, Word and Excel.\n"
       "• Budget receipts: JPG, PNG or HEIC, up to 10 MB.\n"
       "• Profile pictures: JPG, PNG, GIF or WebP, up to 5 MB.\n"
       "• Project documents: [DECIDE: maximum size; the app sets none]\n"
       "Uploading a contract, scope of work or proposal (PDF, Word or text) also builds a suggested task plan you can "
       "import into the project.\n"
       "Larger files: [DECIDE: workaround, e.g. a shared link in a message]",
       "Project file and document uploads have no size limit in code, so in practice the limit is whatever the server "
       "or storage rejects, with an unhelpful error. Worth setting a real limit and stating it here.",
       ["project-pretzel: app/project_messaging_routes.py (10 MB, allowed types)",
        "project-pretzel: app/budgeting_routes.py, frontend/app/budgeting/budgeting-content.tsx (receipts)",
        "project-pretzel: app/iam_routes.py (avatars, 5 MB)",
        "project-pretzel: app/project_files_routes.py, app/project_documents_routes.py"]),
    _q("kv-4", "support", "Exporting data",
       "Can customers export their project data? From where, and in which formats?",
       ["export", "data", "csv", "download"],
       "A project's budget can be downloaded as a CSV file with the Export button on the Budgeting page.\n"
       "A full project export: [DECIDE: not built yet; say it isn't available, or offer a manual export by support?]",
       "The project export endpoint is a stub: it checks the plan (Trial/Power and above) and returns \"Export allowed\" "
       "without exporting anything. The feature matrix still lists data export as a perk of Power and Group plans, so "
       "paying customers may ask for it.",
       ["project-pretzel: app/subscription_routes.py (GET /subscription/export/projects/{id}, stub)",
        "project-pretzel: frontend/app/budgeting/budgeting-content.tsx (exportCsv)"]),
    _q("kv-13", "support", "Project roles & permissions",
       "Which roles exist on a project, and what can each role see and do?",
       ["role", "permission", "access", "invite", "admin"],
       "• Owner: created the project and controls everything. Only the Owner can hand ownership to someone else, "
       "name a Co-Owner, or name an Owner Assistant.\n"
       "• Co-Owner (one per project): edits the project, budget and documents, invites and removes members and changes "
       "their roles. Cannot create or archive projects or approve bids.\n"
       "• Team Member: views the project, reads and posts messages, views documents and uses the AI assistant. Cannot "
       "upload documents, see budgets or bids, or manage members.\n"
       "• Owner Assistant: a free (Observer) member the Owner allows to make changes to the project.\n"
       "• Homeowner: view-only, added by the Owner. When the project is completed the Owner can ask the homeowner for a review.\n"
       "Invite links for a project expire after 1 hour; group invites after 7 days.",
       "The Co-Owner and Team Member permissions come from role_permissions.csv, assuming role ids 2 and 3 are Co-Owner "
       "and Team Member: check the project_roles table. A 1-hour invite link is short for a customer to act on; "
       "consider lengthening it.",
       ["project-pretzel: app/projects_routes.py (role rules)",
        "project-pretzel: app/seed_data/permissions.csv, role_permissions.csv",
        "project-pretzel: migrations/versions/20260224_add_owner_assistant_role.py, 20260331_add_homeowner_role.py"]),
    _q("kv-11", "support", "Integrations",
       "Which integrations exist today (Slack, Zapier, Salesforce, calendar, accounting...)? Which are planned but not promised?",
       ["integration", "zapier", "slack", "salesforce", "api", "webhook"],
       "• PretzelKnot: one login across Pretzel.io and the Knot. Plans bought on PretzelKnot apply in Pretzel.io; "
       "to force an update use Account Settings → Connected Apps → Pretzel.io → Sync Now.\n"
       "• Stripe: contractors can connect a Stripe account to get paid for contract payments in the app.\n"
       "• Built in: weather and zoning lookups for the project address.\n"
       "There is no Slack, Zapier, Salesforce, QuickBooks or Google Calendar integration and no public API today; the "
       "calendar lives inside the app. Planned: [DECIDE: anything you're willing to mention, or say nothing about plans]",
       "",
       ["project-pretzel: app/integrations/knot_beta_routes.py",
        "project-pretzel: app/stripe_connect_routes.py, app/contract_payment_routes.py",
        "project-pretzel: app/weather_routes.py, app/zoning_routes.py, app/calendar_routes.py",
        "pretzelknot: frontend/src/app/support/page.tsx (FAQ: Sync Now)"]),
    _q("kv-12", "support", "Migrating from another tool",
       "Do you help customers move from Procore or other tools? What can be imported, and who does the work?",
       ["migration", "migrate", "import", "procore"],
       "There is no automatic import from Procore or other tools.\n"
       "The fastest way to bring a project over: upload its contract, scope of work or proposal (PDF or Word). Pretzel "
       "reads it and suggests a task plan you can review and import.\n"
       "Hands-on help moving data: [DECIDE: offered or not, for which plans]",
       "",
       ["project-pretzel: app/project_files_routes.py (analysis_notice)",
        "project-pretzel: app/project_documents_routes.py (_analyze_document)"]),
    _q("kv-5", "support", "Outages & errors",
       "Is there a status page? What should support collect from the customer, and who is contacted during an outage?",
       ["outage", "error", "down", "incident", "api", "500"],
       "There is no public status page.\n"
       "Ask the customer for: the account email, the project name, what they clicked or uploaded, roughly when (with "
       "time zone), the exact error message or a screenshot, and their browser or device.\n"
       "Escalate to [DECIDE: who, and how] with those details. Never tell the customer it's fixed until engineering says so.",
       "The backend has a health check at /api/health you could point an uptime monitor at, and later a status page.",
       ["project-pretzel: main.py (/api/health)"]),
    _q("kv-14", "support", "Feature requests",
       "How are feature requests recorded, and what may support say about the roadmap?",
       ["feature", "request", "roadmap", "suggestion"],
       "Thank the customer, repeat the request back in one line so they know it was understood, and say it will be shared "
       "with the product team. Never promise a feature or a date.\n"
       "Requests are recorded in [DECIDE: where]",
       "Neither app has a feedback or feature-request form, so the support inbox is the only channel today.",
       []),
    _q("kv-15", "support", "Support hours & response times",
       "When is support staffed, and what first-response time, if any, do you commit to?",
       ["hours", "response", "sla", "contact", "phone"],
       "Support is staffed Monday to Friday, 9am to 6pm Eastern, and usually replies within 24 hours.\n"
       "Contact: support@projectpretzel.org. [DECIDE: is live chat or phone support offered?]",
       "Urgent: the contact forms on PretzelKnot's Support and Contact pages are not connected to anything. They show "
       "\"Message Sent!\" and throw the message away, so customers who use them are waiting for an answer that will "
       "never come. Wire them to the support inbox (or replace them with a mailto link) before promising 24 hours. "
       "The Contact page also mentions live chat; confirm it exists.",
       ["pretzelknot: frontend/src/app/support/page.tsx (hours, handleSubmit)",
        "pretzelknot: frontend/src/app/contact/page.tsx (handleSubmit, Live Chat)"]),
    _q("kv-6", "social", "Brand voice", "How should Project Pretzel sound on social? Words to use and to avoid?",
       ["brand", "voice"],
       "Clear, practical and confident. Speak to people running a renovation or a build: homeowners and the GCs, subs "
       "and trades they hire. Lead with outcomes: run projects with clarity, hire with confidence, reputation built from "
       "real completed work. [DECIDE: words to avoid, and how much humour]",
       "Taken from PretzelKnot's own headlines: \"Run Projects with Clarity, Hire with Confidence\", \"Obsessed with "
       "workflows, accountability, outcomes\", verified reviews from real completed projects.",
       ["pretzelknot: frontend/src/app/layout.tsx, page.tsx, about/"]),
    _q("kv-7", "leadgen", "Ideal customer profile", "Who is the ideal customer: industry, company size, role, pain?",
       ["icp", "targeting"],
       "Residential renovation. Two sides: homeowners running a renovation (the free Lite Renovation plan and passes), "
       "and contractors (GCs, subcontractors, trades) who run several projects at once and want verified reviews on the "
       "Knot (Pro and Group plans). Pain: scattered communication, documents and budgets, and hiring without trustworthy "
       "reviews. [DECIDE: which side to prospect first, and company size]",
       "Inferred from the plans (Lite Renovation, passes for one project, Group plans with managers) and the Knot's "
       "contractor directory. Lead generation should target one side at a time.",
       ["pretzelknot: frontend/src/app/pricing/page.tsx", "pretzelknot: frontend/src/app/page.tsx"]),
]

VAULT_STATUSES = ("verified", "needs_review")
VAULT_CATEGORIES = ("support", "social", "leadgen", "general")


_STOP = {"this", "that", "with", "have", "been", "from", "your", "what", "when", "they", "there", "about",
         "would", "could", "please", "thanks", "thank", "hello", "very", "just", "into", "after", "before",
         "need", "help", "team", "the", "and", "for", "our", "can", "you", "are", "not", "but", "any", "how",
         "work", "working", "issue", "problem", "question", "hey", "regard", "best", "fine",
         "project"}  # Pretzel is project software: "project" alone says nothing about the topic


def _tokens(text: str) -> set:
    import re

    out = set()
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if len(w) < 3 or w in _STOP:
            continue
        out.add(w[:-1] if w.endswith("s") and len(w) > 4 else w)  # crude plural folding
    return out


def search_vault(query: str, category: str = "support", limit: int = 3,
                 status: str = "verified") -> List[Dict[str, Any]]:
    """Keyword-overlap relevance — enough to ground replies until a vector index exists.

    Only `status` articles are considered: by default the ones a person confirmed,
    so an unconfirmed draft can never reach a customer. A hit needs a title/tag
    match or two body matches; one shared common word is not relevance.
    """
    q = _tokens(query)
    scored = []
    for art in VAULT:
        if art["category"] not in (category, "general") or art.get("status", "verified") != status:
            continue
        if status == "verified" and not (art.get("content") or "").strip():
            continue
        title_tags = _tokens(art["title"] + " " + " ".join(art["tags"]))
        body = _tokens(art.get("content") or "")
        score = 2 * len(q & title_tags) + len(q & body)  # title/tag hits weigh double
        scored.append((score, art))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [a for s, a in scored[:limit] if s >= 2]
