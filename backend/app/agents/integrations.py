"""
Connections: every outside account the agents use, whether it is hooked up, what
it unlocks, and exactly what is missing. Settings → Connections renders this.

Values never leave the server: each env var is reported as set / not set only.
Status comes from what the code can actually observe:
    connected   credentials present and the last live check succeeded (or none is needed)
    partial     works, but a capability is missing (e.g. Gmail can read but not send)
    error       credentials present but the service rejected them / is unreachable
    missing     not configured
"""
from __future__ import annotations

import os
from typing import Any, Dict, List

from app.agents import engagement, gmail_tickets, x_oauth
from app.agents.llm import get_llm
from app.agents.publisher import X_ENV, get_publisher, publisher_choice, x_configured


def _choice_label() -> str | None:
    from app.agents.publisher import channel_override

    if channel_override() is not None:
        return (",".join("x" if p == "twitter" else p for p in channel_override()) or "dryrun") + " (set in Settings)"
    return os.getenv("SOCIAL_PUBLISHER", "") or None


def _vars(*names: str) -> List[Dict[str, Any]]:
    return [{"name": n, "set": bool(os.getenv(n, "").strip())} for n in names]


def _all_set(*names: str) -> bool:
    return all(os.getenv(n, "").strip() for n in names)


def _entry(id_: str, name: str, category: str, status: str, detail: str, unlocks: List[str],
           env: List[Dict[str, Any]], setup: List[str], docs: str = "", **extra: Any) -> Dict[str, Any]:
    return {"id": id_, "name": name, "category": category, "status": status, "detail": detail,
            "unlocks": unlocks, "env": env, "setup": setup, "docs": docs, **extra}


async def connections() -> List[Dict[str, Any]]:
    await gmail_tickets.sync()
    await engagement.sync()
    choice = publisher_choice()
    pub = await get_publisher().status()
    publishing_to = set(pub.get("connectedPlatforms") or []) if pub.get("live") else set()
    out: List[Dict[str, Any]] = []

    # ── AI ────────────────────────────────────────────────
    llm = get_llm().status()
    out.append(_entry(
        "anthropic", "Claude (Anthropic API)", "ai",
        "connected" if llm.get("mode") == "live" else "missing",
        f"Agents run on {llm.get('model')}" if llm.get("mode") == "live"
        else (llm.get("reason") or "Agents write canned template text"),
        ["Every agent: support replies, posts, lead scoring, cold email, orchestrator briefs"],
        _vars("ANTHROPIC_API_KEY"),
        ["Create a key at platform.claude.com → API keys", "Set ANTHROPIC_API_KEY on the dashboard backend"],
        "https://platform.claude.com"))

    # ── Email ─────────────────────────────────────────────
    gs = gmail_tickets.STATUS
    if not gmail_tickets.configured():
        g_status, g_detail = "missing", "Support tickets and cold email both need Gmail"
    elif gs.get("lastError") and not gs.get("connected"):
        g_status, g_detail = "error", gs["lastError"]
    elif gs.get("canSend") is False:
        g_status, g_detail = "partial", (f"Reading {gs.get('account')}, but the token can't send: replies and "
                                         "cold email are blocked until it is re-minted with gmail.send")
    else:
        g_status = "connected" if gs.get("connected") else "partial"
        g_detail = (f"{gs.get('account')} · {gs.get('threadCount', 0)} ticket thread(s)"
                    if gs.get("connected") else "Configured; waiting for the first sync")
    out.append(_entry(
        "gmail", "Gmail (Google Workspace)", "email", g_status, g_detail,
        ["Support console tickets + sending replies", "Cold email sequences, follow-ups, reply detection"],
        _vars("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN", "GMAIL_SUPPORT_FROM",
              "OUTREACH_FROM"),
        ["Google Cloud console → OAuth client (Web) for the Workspace project",
         "Mint a refresh token for the mailbox with scopes gmail.readonly + gmail.send "
         "(OAuth Playground with your own client works)",
         "Optional: OUTREACH_FROM = a verified send-as alias for sales mail (e.g. a separate sales@ "
         "address or, better, a separate sending domain so cold email can't hurt support deliverability)"],
        "https://developers.google.com/gmail/api/quickstart/python",
        account=gs.get("account"), canSend=gs.get("canSend")))

    from app.agents import sales_ops
    blockers = sales_ops.send_blockers()
    out.append(_entry(
        "outreach", "Cold email compliance", "email",
        "connected" if not blockers else ("partial" if gmail_tickets.configured() else "missing"),
        "Ready to send" if not blockers else "; ".join(blockers),
        ["Unsubscribe links + one-click List-Unsubscribe headers", "Postal address footer (CAN-SPAM)"],
        _vars("PUBLIC_API_URL", "OUTREACH_UNSUBSCRIBE_SECRET", "OUTREACH_UNSUBSCRIBE_MAILTO"),
        ["Agents → Sales settings: postal address, daily cap, send window",
         f"Unsubscribe links point at {sales_ops.public_base_url() or 'PUBLIC_API_URL (not set)'}/api/hooks/unsubscribe",
         "OUTREACH_UNSUBSCRIBE_SECRET is optional (defaults to AUTH_SECRET)"]))

    # ── Social ────────────────────────────────────────────
    li_token = bool(os.getenv("LINKEDIN_ACCESS_TOKEN", "").strip())
    li_author = os.getenv("LINKEDIN_AUTHOR_URN", "").strip() or os.getenv("LINKEDIN_PERSON_URN", "").strip()
    li_live = "linkedin" in publishing_to and pub.get("provider") in ("linkedin", "direct")
    if not li_token:
        li_status, li_detail = "missing", "No token: posts can't go to LinkedIn"
    elif not li_author:
        li_status, li_detail = "partial", "Token set, but no author URN to post as"
    elif not li_live:
        li_status, li_detail = "partial", ("Token and author are set, but publishing to LinkedIn is off: "
                                           "Settings → Social Agent → Publishing channels")
    else:
        li_status, li_detail = ("error" if pub.get("ok") is False else "connected"), (pub.get("reason") or f"Posting as {li_author}")
    out.append(_entry(
        "linkedin", "LinkedIn", "social", li_status, li_detail,
        ["Publishing approved posts and campaign posts", "Read recent posts on the Social page"],
        _vars("LINKEDIN_ACCESS_TOKEN", "LINKEDIN_AUTHOR_URN", "LINKEDIN_PERSON_URN", "LINKEDIN_TOKEN_EXPIRES_AT",
              "SOCIAL_PUBLISHER"),
        ["LinkedIn developer portal → your app → add the 'Share on LinkedIn' product (w_member_social)",
         "For the company page: also 'Community Management API' (w_organization_social) and "
         "LINKEDIN_AUTHOR_URN=urn:li:organization:<id>",
         "Generate a token (lasts 60 days) and set LINKEDIN_TOKEN_EXPIRES_AT so the dashboard warns you",
         "Turn LinkedIn on in Settings → Social Agent → Publishing channels"],
        "https://learn.microsoft.com/en-us/linkedin/consumer/integrations/self-serve/share-on-linkedin",
        publishing=li_live, tokenExpiresAt=os.getenv("LINKEDIN_TOKEN_EXPIRES_AT") or None))

    x_live = "twitter" in publishing_to and pub.get("provider") in ("x", "direct")
    es = engagement.STATUS
    x_read = engagement.configured()
    xo = x_oauth.status()
    handle = xo.get("username") or os.getenv("TWITTER_USERNAME", "").lstrip("@")
    if not x_configured() and not x_read and not xo["configured"]:
        x_status, x_detail = "missing", "Neither reading mentions nor posting is set up"
    elif not x_configured():
        x_status = "error" if (xo.get("lastError") or es.get("lastError")) else "partial"
        if xo["configured"]:
            x_detail = xo.get("lastError") or "App keys set: press Connect X account and approve as the posting account"
        else:
            x_detail = (es.get("lastError") or "Reading mentions works") + \
                ". Posting needs the account connected (OAuth 2.0 Client ID/Secret, then Connect X account)"
    elif not x_live:
        x_status, x_detail = "partial", (f"@{handle} connected, but publishing to X is off: "
                                         "Settings → Social Agent → Publishing channels")
    else:
        x_status = "error" if (xo.get("lastError") or es.get("lastError")) else "connected"
        x_detail = xo.get("lastError") or es.get("lastError") or f"Posting as @{handle}"
    out.append(_entry(
        "x", "X (Twitter)", "social", x_status, x_detail,
        ["Mentions inbox + agent-drafted replies (Engagement)", "Publishing posts and campaigns"],
        _vars("X_CLIENT_ID", "X_CLIENT_SECRET", "TWITTER_BEARER_TOKEN", "TWITTER_USERNAME", "SOCIAL_PUBLISHER"),
        ["console.x.com → your app → User authentication settings → Set up: App permissions 'Read and write', "
         "Type of App 'Web App, Automated App or Bot'",
         f"Callback URI: {xo.get('callbackUrl') or '<PUBLIC_API_URL>' + x_oauth.CALLBACK_PATH}; Website URL: your site",
         "Save, then copy the OAuth 2.0 Client ID and Client Secret → X_CLIENT_ID / X_CLIENT_SECRET on the backend",
         "Back here: Connect X account, signed in to x.com as the account that should post",
         "Turn X on in Settings → Social Agent → Publishing channels. X bills per request: set a spending limit in the console",
         "Apps from before Dec 2026 can instead use the four OAuth 1.0a keys: " + " / ".join(X_ENV)],
        "https://docs.x.com/fundamentals/authentication/oauth-2-0/authorization-code",
        publishing=x_live, canRead=x_read, oauth=xo))

    pk = bool(os.getenv("POSTIZ_API_KEY", "").strip())
    out.append(_entry(
        "postiz", "Postiz (Instagram, Facebook, TikTok…)", "social",
        ("connected" if pub.get("ok", True) else "error") if pub.get("provider") == "postiz"
        else ("partial" if pk else "missing"),
        (pub.get("reason") or "Publishing through Postiz") if pub.get("provider") == "postiz"
        else ("Key set, but SOCIAL_PUBLISHER points at the direct rails" if pk
              else "Only needed for networks without a direct rail here (Instagram, Facebook, TikTok, Threads)"),
        ["Instagram / Facebook / TikTok publishing (one OAuth hub for ~30 networks)"],
        _vars("POSTIZ_API_KEY", "POSTIZ_API_URL", "POSTIZ_WEBHOOK_SECRET"),
        ["Postiz Cloud or self-host; connect the channels there", "Settings → Public API → POSTIZ_API_KEY",
         "Note: Postiz and the direct rails are either/or today (SOCIAL_PUBLISHER picks one)"],
        "https://docs.postiz.com/public-api"))

    # ── Data ──────────────────────────────────────────────
    out.append(_entry(
        "pretzel_db", "Pretzel.io database", "data",
        "connected" if os.getenv("DATABASE_URL", "").strip() else "missing",
        "Signups, subscriptions, MRR, UTM attribution, free-plan users for upgrade outreach"
        if os.getenv("DATABASE_URL", "").strip() else "Goals, attribution and user imports can't be measured",
        ["Orchestrator goals", "Post/campaign attribution", "Import free-plan users as warm leads"],
        _vars("DATABASE_URL"), ["Read-only Postgres URL for the Pretzel.io database"]))
    out.append(_entry(
        "knot", "PretzelKnot API", "data",
        "connected" if _all_set("KNOT_API_URL", "KNOT_ANALYTICS_SECRET") else
        ("partial" if os.getenv("KNOT_API_URL") else "missing"),
        "Directory metrics for contractor goals" if os.getenv("KNOT_API_URL") else "Not connected",
        ["Contractor / listing goals"], _vars("KNOT_API_URL", "KNOT_ANALYTICS_SECRET"),
        ["KNOT_API_URL = PretzelKnot backend URL", "KNOT_ANALYTICS_SECRET = its Analytics__DashboardSecret"]))

    for e in out:
        e["publisherChoice"] = choice if e["category"] == "social" else None
    return out


async def summary() -> Dict[str, Any]:
    items = await connections()
    counts: Dict[str, int] = {}
    for i in items:
        counts[i["status"]] = counts.get(i["status"], 0) + 1
    return {"connections": items, "counts": counts,
            "publisher": {"choice": _choice_label(), **await get_publisher().status()}}
