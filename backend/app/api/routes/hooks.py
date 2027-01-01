"""
Inbound webhooks from third parties. Mounted OUTSIDE /api/admin, so the admin
token is not required; each hook authenticates with its own shared secret.
"""
import asyncio
import hmac
import json
import os
from urllib.parse import parse_qs

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from app.agents import slack_approvals, slack_engagement, social_ops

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


# ── Slack approval buttons ─────────────────────────────────────────────────────

_slack_tasks: set = set()  # keeps background work referenced until it finishes


def _later(coro) -> None:
    task = asyncio.create_task(coro)
    _slack_tasks.add(task)
    task.add_done_callback(_slack_tasks.discard)


@router.post("/slack/interactions")
async def slack_interactions(request: Request):
    """Slack app → Interactivity → Request URL: <api>/api/hooks/slack/interactions.
    Slack wants an answer within 3 seconds, so approving and rejecting run after the reply."""
    body = await request.body()
    if not slack_approvals.configured() or not slack_approvals.verify_signature(
            body, request.headers.get("x-slack-request-timestamp", ""),
            request.headers.get("x-slack-signature", "")):
        raise HTTPException(status_code=403, detail="Bad or missing Slack signature")
    try:
        payload = json.loads(parse_qs(body.decode())["payload"][0])
    except (KeyError, IndexError, ValueError):
        raise HTTPException(status_code=400, detail="Not a Slack interaction")

    person = payload.get("user") or {}
    allowed = person.get("id") in slack_approvals.approvers()
    user = f"Slack: {person.get('username') or person.get('id')}"
    refusal = "You're not on the approver list for Pretzel posts."

    if payload.get("type") == "view_submission":
        view = payload.get("view") or {}
        callback = view.get("callback_id")
        if callback not in ("post_edit_submit", *slack_engagement.EDITORS):
            return Response(status_code=200)
        if allowed and callback in slack_engagement.EDITORS:
            errors, work = slack_engagement.submit(view)
            if work:
                _later(work)
        elif allowed:
            errors = slack_approvals.save_edit(view, user)
        else:
            first = next(iter((view.get("state") or {}).get("values") or {}), None)
            errors = {first: refusal} if first else None
        if errors:
            return JSONResponse({"response_action": "errors", "errors": errors})
        if callback == "post_edit_submit":
            _later(slack_approvals.sync())
        return Response(status_code=200)  # empty 200 closes the editor

    action = next(iter(payload.get("actions") or []), {})
    name, value = action.get("action_id"), action.get("value", "")
    response_url = payload.get("response_url", "")
    if name in ("post_approve", "post_reject", "post_edit", "post_cancel"):
        if not allowed:
            _later(slack_approvals._respond(response_url, refusal))
        elif name == "post_edit":
            await slack_approvals.open_editor(value, payload.get("trigger_id", ""), response_url)
        else:
            _later(slack_approvals.decide(name, value, user, response_url))
    elif name in slack_engagement.ACTIONS:
        if not allowed:
            _later(slack_approvals._respond(response_url, refusal))
        elif name in slack_engagement.EDITORS:
            await slack_engagement.open_editor(name, value, payload.get("trigger_id", ""), response_url)
        else:
            _later(slack_engagement.decide(name, value, user, response_url))
    return Response(status_code=200)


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


# ── X account connect (OAuth 2.0 PKCE) ────────────────────────────────────────
# x.com sends the browser back here. The one-time `state` (made by the admin-only
# start endpoint, valid 10 minutes) is what ties this request to an admin.

import html as _html  # noqa: E402

from app.agents import x_oauth  # noqa: E402
from app.agents.llm import AgentRuntimeError  # noqa: E402


@router.get("/x/oauth/callback", response_class=HTMLResponse)  # = x_oauth.CALLBACK_PATH under /api/hooks
async def x_oauth_callback(code: str = "", state: str = "", error: str = "", error_description: str = ""):
    back = "<p>Close this tab and refresh Settings → Connections.</p>"
    if error:
        msg = _html.escape(error_description or error)
        return HTMLResponse(_PAGE.format(body=f"<h2>X wasn't connected</h2><p>{msg}</p>{back}"), status_code=400)
    if not code or not state:
        return HTMLResponse(_PAGE.format(body=f"<h2>Missing code</h2>{back}"), status_code=400)
    try:
        st = await x_oauth.callback(code, state)
    except AgentRuntimeError as exc:
        return HTMLResponse(_PAGE.format(body=f"<h2>X wasn't connected</h2><p>{_html.escape(str(exc))}</p>{back}"),
                            status_code=exc.status_code if exc.status_code < 500 else 502)
    who = f"@{_html.escape(st['username'])}" if st.get("username") else "your X account"
    return HTMLResponse(_PAGE.format(body=f"<h2>X connected</h2><p>The agents can now post and reply as {who}.</p>{back}"))
