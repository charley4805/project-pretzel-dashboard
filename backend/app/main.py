import os

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app import auth
from app.api.routes import admin_analytics, marketing, sales, traffic, gmail_inbox, crm, social, agents, hooks, knowledge, expert, verifications

app = FastAPI(
    title="Project Pretzel Analytics API",
    description=(
        "Internal dashboard API for the Pretzel ecosystem.\n\n"
        "Data sources:\n"
        "- **Pretzel.io** (FastAPI + Supabase/PostgreSQL): users, projects, contracts, analytics events\n"
        "- **PretzelKnot** (.NET + PostgreSQL): contractor profiles, billing, reviews\n"
        "- **Gmail** (Google Workspace `admin@projectpretzel.org`): support & sales inbox\n"
        "- **Twitter/X** API v2: mentions (bearer token) and publishing (user keys)\n"
        "- **LinkedIn** API: posts from Project Pretzel company page"
    ),
    version="3.0.0",
)

# The dashboard calls this API through a same-origin Next.js rewrite, so browsers never
# need credentialed cross-origin access. Credentials stay off; the session cookie lives
# on the dashboard's domain, and Bearer tokens are for scripts.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Everything under /api/admin requires a signed-in admin.
_admin = [Depends(auth.require_admin)]
app.include_router(auth.router, prefix="/api/auth", tags=["Auth"])
app.include_router(admin_analytics.router, prefix="/api/admin/analytics", tags=["Analytics"], dependencies=_admin)
app.include_router(marketing.router,       prefix="/api/admin/marketing",  tags=["Marketing"], dependencies=_admin)
app.include_router(sales.router,           prefix="/api/admin/sales",       tags=["Sales"], dependencies=_admin)
app.include_router(traffic.router,         prefix="/api/admin/traffic",     tags=["Traffic"], dependencies=_admin)
app.include_router(gmail_inbox.router,     prefix="/api/admin/inbox",       tags=["Inbox"], dependencies=_admin)
app.include_router(crm.router,             prefix="/api/admin/crm",         tags=["CRM"], dependencies=_admin)
app.include_router(social.router,          prefix="/api/admin/social",      tags=["Social"], dependencies=_admin)
app.include_router(agents.router,           prefix="/api/admin/agents",      tags=["Agents"], dependencies=_admin)
app.include_router(knowledge.router,        prefix="/api/admin/knowledge",   tags=["Knowledge"], dependencies=_admin)
app.include_router(verifications.router,    prefix="/api/admin/verifications", tags=["Verifications"], dependencies=_admin)


# The product expert: outside /api/admin so other agents can call it with their own key.
app.include_router(expert.router, prefix="/api/expert", tags=["Product expert"])

# Third-party webhooks: outside /api/admin (no session); each checks its own shared secret.
app.include_router(hooks.router, prefix="/api/hooks", tags=["Webhooks"])


@app.on_event("startup")
async def _start_social_autopilot():
    from app.agents import campaigns, engagement, social_ops, vault_state, x_oauth
    x_oauth.restore()  # connected X account (OAuth 2.0 tokens rotate, so they live on the volume)
    from app.agents.publisher import restore_channels
    restore_channels()  # publishing channels switched on from Settings
    vault_state.load()  # confirmed knowledge-vault answers survive redeploys
    social_ops.restore()  # drafts and scheduled posts survive redeploys (Railway volume)
    campaigns.restore()
    engagement.restore()
    social_ops.start_loop()
    from app.agents import slack_approvals
    slack_approvals.start_loop()  # draft cards with Approve / Edit / Reject (off until SLACK_* is set)


@app.on_event("startup")
async def _start_sales_outreach():
    from app.agents import sales_ops
    sales_ops.restore()  # leads, sequences, opt-outs (Railway volume)
    sales_ops.start_loop()


@app.on_event("shutdown")
async def _stop_sales_outreach():
    from app.agents import sales_ops
    await sales_ops.stop_loop()


@app.on_event("startup")
async def _start_orchestrator():
    from app.agents import notify, orchestrator
    orchestrator.restore()  # goal, plans and month history (Railway volume)
    notify.restore()  # alert history + cooldowns
    from app.agents import facts
    facts.restore()  # the company fact sheet every writing agent is grounded in
    from app.agents import learning
    learning.restore()  # experiment settings, suspensions, decision log
    orchestrator.start_loop()


@app.on_event("shutdown")
async def _stop_social_autopilot():
    from app.agents import slack_approvals, social_ops
    await slack_approvals.stop_loop()
    await social_ops.stop_loop()


@app.on_event("shutdown")
async def _stop_orchestrator():
    from app.agents import orchestrator
    await orchestrator.stop_loop()


@app.get("/health")
def health_check():
    return {"status": "ok", "version": "3.0.0"}
