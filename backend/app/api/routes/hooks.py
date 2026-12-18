"""
Inbound webhooks from third parties. Mounted OUTSIDE /api/admin, so the admin
token is not required; each hook authenticates with its own shared secret.
"""
import hmac
import os

from fastapi import APIRouter, HTTPException, Request

from app.agents import social_ops

router = APIRouter()


@router.post("/postiz")
async def postiz_webhook(request: Request, token: str = ""):
    """Register in Postiz → Settings → Webhooks as <api>/api/hooks/postiz?token=<POSTIZ_WEBHOOK_SECRET>.
    Postiz webhooks are unsigned, so the shared secret in the URL is the only check."""
    secret = os.getenv("POSTIZ_WEBHOOK_SECRET", "")
    if not secret or not hmac.compare_digest(token.encode(), secret.encode()):
        raise HTTPException(status_code=403, detail="Bad or missing webhook token")
    body = await request.json()
    records = body if isinstance(body, list) else [body]
    return {"changed": social_ops.apply_external_states(records)}


# ── Cold email opt-out (CAN-SPAM + RFC 8058 one-click) ─────────────────────────
# Links in every outreach email: <PUBLIC_API_URL>/api/hooks/unsubscribe?e=<b64 email>&t=<hmac>.
# GET only shows a confirm button: corporate link scanners open every URL in an
# email, and a GET that unsubscribed would opt people out who never clicked.
# POST unsubscribes: the button, and mail clients' one-click (List-Unsubscribe-Post).

from fastapi.responses import HTMLResponse  # noqa: E402

from app.agents import sales_ops  # noqa: E402

_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Project Pretzel · Email preferences</title>
<style>body{{font-family:system-ui,sans-serif;background:#14110e;color:#f3efe8;display:grid;place-items:center;min-height:100vh;margin:0}}
main{{max-width:420px;padding:32px;text-align:center}}button{{background:#ffc94d;color:#1c1406;border:0;border-radius:8px;padding:12px 20px;font-weight:600;font-size:15px;cursor:pointer}}
p{{color:#bfb6a8;line-height:1.5}}</style></head><body><main>{body}</main></body></html>"""


@router.get("/unsubscribe", response_class=HTMLResponse)
async def unsubscribe_page(e: str = "", t: str = ""):
    email = sales_ops.verify_unsubscribe(e, t)
    if not email:
        return HTMLResponse(_PAGE.format(body="<h2>Link not valid</h2><p>Reply to the email with "
                                              "\"unsubscribe\" and we'll remove you by hand.</p>"), status_code=400)
    if sales_ops.is_suppressed(email):
        return HTMLResponse(_PAGE.format(body=f"<h2>You're unsubscribed</h2><p>{email} won't get sales email from us again.</p>"))
    return HTMLResponse(_PAGE.format(body=(
        f"<h2>Unsubscribe {email}?</h2><p>You won't get sales email from Project Pretzel again.</p>"
        f"<form method='post' action='/api/hooks/unsubscribe?e={e}&t={t}'><button type='submit'>Unsubscribe</button></form>")))


@router.post("/unsubscribe", response_class=HTMLResponse)
async def unsubscribe(e: str = "", t: str = ""):
    email = sales_ops.verify_unsubscribe(e, t)
    if not email:
        raise HTTPException(status_code=400, detail="Invalid unsubscribe link")
    sales_ops.suppress(email, "unsubscribe link")
    from app.agents import store
    store.log_activity(store.ROUTING["lead_outreach"], "Prospect unsubscribed", email, "Opt-out", "slate")
    return HTMLResponse(_PAGE.format(body=f"<h2>Done</h2><p>{email} is unsubscribed. Sorry for the noise.</p>"))
