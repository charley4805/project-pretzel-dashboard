import os

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from app.api.routes import admin_analytics, marketing, sales, traffic, gmail_inbox, crm, social, agents, hooks
from app.auth import require_admin

app = FastAPI(
    title="Project Pretzel Analytics API",
    description=(
        "Internal dashboard API for the Pretzel ecosystem.\n\n"
        "Data sources:\n"
        "- **Pretzel.io** (FastAPI + Supabase/PostgreSQL): users, projects, contracts, analytics events\n"
        "- **PretzelKnot** (.NET + PostgreSQL): contractor profiles, billing, reviews\n"
        "- **Gmail** (Google Workspace `admin@projectpretzel.org`): support & sales inbox\n"
        "- **Twitter/X** API v2: posts from @projectpretzel\n"
        "- **LinkedIn** API: posts from Project Pretzel company page"
    ),
    version="3.0.0",
)

# The dashboard calls this API server-to-server through its /api/backend proxy, so
# browsers need no CORS access. Add origins only for tools that must call it directly.
_cors = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
if _cors:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "X-Admin-Email"],
    )

# Every admin router requires the service token (see app/auth.py).
_admin = [Depends(require_admin)]

app.include_router(admin_analytics.router, prefix="/api/admin/analytics", tags=["Analytics"], dependencies=_admin)
app.include_router(marketing.router,       prefix="/api/admin/marketing",  tags=["Marketing"], dependencies=_admin)
app.include_router(sales.router,           prefix="/api/admin/sales",       tags=["Sales"], dependencies=_admin)
app.include_router(traffic.router,         prefix="/api/admin/traffic",     tags=["Traffic"], dependencies=_admin)
app.include_router(gmail_inbox.router,     prefix="/api/admin/inbox",       tags=["Inbox"], dependencies=_admin)
app.include_router(crm.router,             prefix="/api/admin/crm",         tags=["CRM"], dependencies=_admin)
app.include_router(social.router,          prefix="/api/admin/social",      tags=["Social"], dependencies=_admin)
app.include_router(agents.router,           prefix="/api/admin/agents",      tags=["Agents"], dependencies=_admin)


app.include_router(hooks.router, prefix="/api/hooks", tags=["Webhooks"])


@app.on_event("startup")
async def _start_social_autopilot():
    from app.agents import social_ops
    social_ops.start_loop()


@app.on_event("shutdown")
async def _stop_social_autopilot():
    from app.agents import social_ops
    await social_ops.stop_loop()


@app.get("/health")
def health_check():
    return {"status": "ok", "version": "3.0.0"}
