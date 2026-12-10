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
