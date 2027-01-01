"""
Approve, edit and reject social drafts from Slack.

    draft in store.POSTS ──sync()──▶ card in #channel (chat.postMessage)
    button click ──▶ POST /api/hooks/slack/interactions ──▶ social_ops ──▶ sync() redraws the card

All three must be set, otherwise this module does nothing:

    SLACK_BOT_TOKEN         xoxb-… (see slack_channels for the scopes)
    SLACK_SIGNING_SECRET    proves a click really came from Slack
    SLACK_APPROVER_IDS      comma-separated member IDs (U…) allowed to press the buttons

Cards go to the social channel from slack_channels, which creates it on first run.

Cards follow the post, not the other way round: a loop compares each open draft with what Slack
last showed, so a draft made by any path gets a card, and approving in the dashboard removes the
buttons in Slack. A button carries a fingerprint of the text on the card: if the post changed
since, the click is refused and the card is redrawn, so nobody approves words they didn't see.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

import httpx

from app.agents import capabilities, runtime, slack_channels, social_ops, store
from app.agents.llm import AgentRuntimeError
from app.agents.publisher import check_tokens, get_publisher, linkedin_rail

logger = logging.getLogger(__name__)

API = "https://slack.com/api"
ENV = ("SLACK_BOT_TOKEN", "SLACK_SIGNING_SECRET", "SLACK_APPROVER_IDS")
MAX_NEW_CARDS = 5        # per sync, so a backlog doesn't flood the channel or hit Slack's rate limit
TEXT_CHUNK = 3000        # Slack's limit for a section and for a modal text input
SIGNATURE_MAX_AGE = 300  # seconds
NAMES = {"linkedin": "LinkedIn", "twitter": "X", "instagram": "Instagram", "facebook": "Facebook"}

_locks: Dict[str, asyncio.Lock] = {}


def _lock(name: str) -> asyncio.Lock:
    return _locks.setdefault(name, asyncio.Lock())


def reset() -> None:
    _locks.clear()
    slack_channels.reset()


def _env(name: str) -> str:
    return os.getenv(name, "").strip()


def configured() -> bool:
    return all(_env(k) for k in ENV)


def approvers() -> set:
    return {u.strip() for u in _env("SLACK_APPROVER_IDS").split(",") if u.strip()}


def verify_signature(body: bytes, timestamp: str, signature: str) -> bool:
    secret = _env("SLACK_SIGNING_SECRET")
    if not secret or not timestamp.isdigit() or abs(time.time() - int(timestamp)) > SIGNATURE_MAX_AGE:
        return False
    expected = "v0=" + hmac.new(secret.encode(), b"v0:" + timestamp.encode() + b":" + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


# ── Slack I/O (tests replace these two) ──────────────────────

async def _api(method: str, payload: Dict[str, Any], form: bool = False) -> Dict[str, Any]:
    """`form` for Slack's read methods, which ignore a JSON body."""
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.post(f"{API}/{method}", headers={"Authorization": f"Bearer {_env('SLACK_BOT_TOKEN')}"},
                              **({"data": payload} if form else {"json": payload}))
        r.raise_for_status()
        return r.json()  # Slack reports failures as 200 {"ok": false, "error": …}


async def _respond(response_url: str, text: str) -> None:
    """A note only the person who clicked can see."""
    if not response_url.startswith("https://hooks.slack.com/"):
        return
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.post(response_url, json={"response_type": "ephemeral", "replace_original": False,
                                                  "text": _esc(text)})
    except httpx.HTTPError as exc:
        logger.warning("Slack reply failed: %s", exc)


# ── Cards ────────────────────────────────────────────────────

def _esc(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def text_fp(post: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(post.get("variants") or {}, sort_keys=True).encode()).hexdigest()[:12]


def _when(value: Any) -> str:
    ts = social_ops._parse_ts(value)
    if ts is None:
        return "the next slot"
    return f"<!date^{int(ts.timestamp())}^{{date_short_pretty}} at {{time}}|{ts:%a %d %b %H:%M} UTC>"


def _dead_linkedin(post: Dict[str, Any]) -> Optional[str]:
    """"blocked" when the only place this post could go is a LinkedIn that rejects our token,
    "partial" when other networks would still get it, None when LinkedIn is fine."""
    publisher = get_publisher()
    rail = linkedin_rail(publisher)
    variants = post.get("variants") or {}
    if not (rail and rail.token_rejected and "linkedin" in variants):
        return None
    others = set(variants) - set(publisher.skipped_for(variants)) - {"linkedin"}
    return "partial" if others else "blocked"


TOKEN_HELP = "LinkedIn rejected the access token. Replace LINKEDIN_ACCESS_TOKEN on the backend"


def _delivery_note(post: Dict[str, Any]) -> str:
    """What pressing Approve will really do, so a dry run can't pass for a publish."""
    publisher = get_publisher()
    if publisher.name == "dry-run":
        return ":warning: *Dry run:* approving records the post but sends nothing."
    note = f"Approve sends it through *{_esc(getattr(publisher, 'label', publisher.name))}*."
    skipped = publisher.skipped_for(post.get("variants") or {}) if hasattr(publisher, "skipped_for") else {}
    if _dead_linkedin(post) == "partial":
        note = f":rotating_light: {TOKEN_HELP}; approving now would post to the other networks only."
    if skipped:
        note += " Will skip " + "; ".join(f"{NAMES.get(p, p)} ({_esc(why)})" for p, why in skipped.items()) + "."
    return note


def _outcome(post: Dict[str, Any]) -> str:
    status, by = post.get("status"), _esc(post.get("approvedBy") or "")
    who = f" by {by}" if by else ""
    if status == "scheduled":
        if post.get("dryRun"):
            return f":test_tube: Approved{who} as a *dry run*. Nothing will be posted."
        return f":calendar: Approved{who}. Posts {_when(post.get('scheduledFor'))}."
    if status == "publishing":
        return f":hourglass_flowing_sand: Publishing now{who}."
    if status == "published":
        links = " · ".join(f"<{u}|{NAMES.get(p, p)}>" for p, u in (post.get("releaseUrls") or {}).items())
        return f":white_check_mark: Published{who}. {links}".strip()
    if status == "rejected":
        return ":x: Rejected."
    if status == "cancelled":
        by = _esc(post.get("cancelledBy") or "")
        return f":no_entry_sign: Cancelled{f' by {by}' if by else ''}. It won't be posted."
    return f"Status: {_esc(status)}"


def _button(label: str, action: str, value: str, *, style: str = "", confirm: str = "") -> Dict[str, Any]:
    button: Dict[str, Any] = {"type": "button", "action_id": action, "value": value,
                              "text": {"type": "plain_text", "text": label}}
    if style:
        button["style"] = style
    if confirm:
        button["confirm"] = {"title": {"type": "plain_text", "text": f"{label}?"},
                             "text": {"type": "plain_text", "text": confirm},
                             "confirm": {"type": "plain_text", "text": label},
                             "deny": {"type": "plain_text", "text": "Back"}}
    return button


def _md(text: str) -> Dict[str, Any]:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text[:TEXT_CHUNK]}}


def card(post: Dict[str, Any]) -> Dict[str, Any]:
    status = post.get("status")
    open_ = status in social_ops.OPEN_STATES
    question = post.get("type") == capabilities.FEATURE_QUESTION
    title = {"draft": "Feature question ready" if question else "Post draft ready", "needs_review": "Post draft needs a look",
             "failed": "Post failed to publish"}.get(status, "Social post")
    blocks: List[Dict[str, Any]] = [{"type": "header", "text": {"type": "plain_text", "text": title}}]

    for platform, text in (post.get("variants") or {}).items():
        count = social_ops.counted_length(platform, text)
        limit = runtime.PLATFORM_LIMITS.get(platform)
        blocks.append(_md(f"*{NAMES.get(platform, platform)}* · {count}{f'/{limit}' if limit else ''} characters"))
        # plain_text: show exactly what will be posted, with no Slack formatting applied to it.
        for i in range(0, len(text), TEXT_CHUNK):
            blocks.append({"type": "section", "text": {"type": "plain_text", "text": text[i:i + TEXT_CHUNK]}})

    if open_:
        warnings = []
        if post.get("flaggedWords"):
            warnings.append("Prohibited words: " + ", ".join(post["flaggedWords"]))
        if post.get("overLimit"):
            warnings.append("Too long for " + ", ".join(post["overLimit"]) + ". Edit before approving.")
        review = post.get("review") or {}
        if review.get("passed") is False and not post.get("editedAt"):
            warnings.append("Quality review: " + "; ".join(review.get("issues", [])[:3]))
        if status == "failed":
            warnings.append(str(post.get("error") or "Publishing failed"))
        if warnings:
            blocks.append(_md("\n".join(f":warning: {_esc(w)}" for w in warnings)))

        if post.get("featureIdea") and not capabilities.issues(post):
            blocks.append(_md(f":bulb: Feature idea: the topic needed {_esc(post['featureIdea'])}, which Pretzel "
                              "doesn't do yet."))

        value = f"{post['id']}|{text_fp(post)}"
        buttons = []
        if post.get("outcomeUnknown"):
            blocks.append(_md(":rotating_light: It may already be live. Check the network, then retry from the "
                              "dashboard."))
        elif _dead_linkedin(post) == "blocked":
            blocks.append(_md(f":rotating_light: {TOKEN_HELP}. Approve comes back once it works."))
        elif capabilities.issues(post):
            blocks.append(_md(":no_entry: Posts must be about what Pretzel does. Approve comes back once you edit it."))
        else:
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text": _delivery_note(post)}]})
            buttons.append(_button("Approve", "post_approve", value, style="primary",
                                   confirm="It goes into the next free posting slot."))
        buttons.append(_button("Edit", "post_edit", value))
        buttons.append(_button("Reject", "post_reject", value, style="danger", confirm="Discard this draft."))
        dashboard = _env("PUBLIC_DASHBOARD_URL").rstrip("/")
        if dashboard:
            link = _button("Open dashboard", "post_open", value)
            link["url"] = f"{dashboard}/admin/agents/social"
            buttons.append(link)
        blocks.append({"type": "actions", "elements": buttons})
    else:
        blocks.append(_md(_outcome(post)))
        if status == "scheduled":
            blocks.append({"type": "actions", "elements": [
                _button("Cancel post", "post_cancel", f"{post['id']}|{text_fp(post)}", style="danger",
                        confirm="It won't be posted.")]})

    preview = next(iter((post.get("variants") or {}).values()), "")[:150]
    return {"text": _esc(f"{title}: {preview}"), "blocks": blocks, "unfurl_links": False, "unfurl_media": False}


def edit_view(post: Dict[str, Any]) -> Dict[str, Any]:
    blocks = []
    for platform, text in (post.get("variants") or {}).items():
        blocks.append({"type": "input", "block_id": f"v_{platform}",
                       "label": {"type": "plain_text", "text": NAMES.get(platform, platform)},
                       "element": {"type": "plain_text_input", "action_id": "text", "multiline": True,
                                   "max_length": TEXT_CHUNK, "initial_value": text[:TEXT_CHUNK]}})
    return {"type": "modal", "callback_id": "post_edit_submit",
            "private_metadata": json.dumps({"id": post["id"], "fp": text_fp(post)}),
            "title": {"type": "plain_text", "text": "Edit post"},
            "submit": {"type": "plain_text", "text": "Save"},
            "close": {"type": "plain_text", "text": "Cancel"},
            "blocks": blocks}


async def show_card(item: Dict[str, Any], message: Dict[str, Any]) -> str:
    """Post or redraw an item's card in the social channel. Returns "same", "written", "gone" (the message was
    deleted by hand; an open item gets a fresh card next time), "refused", or "stop" when Slack would refuse
    every other card too."""
    shown = item.get("slack")
    fp = hashlib.sha256(json.dumps(message, sort_keys=True).encode()).hexdigest()[:16]
    if shown and shown.get("fp") == fp:
        return "same"
    if shown:
        result = await _api("chat.update", {**message, "channel": shown["channel"], "ts": shown["ts"]})
    else:
        result = await _api("chat.postMessage", {**message, "channel": slack_channels.channel_id("social")})
    if result.get("ok"):
        item["slack"] = {"channel": result["channel"], "ts": result["ts"], "fp": fp}
        return "written"
    if result.get("error") == "message_not_found":
        item.pop("slack", None)
        return "gone"
    logger.warning("Slack refused the card for %s: %s", item.get("id"), result.get("error"))
    return "stop" if result.get("error") in ("ratelimited", "invalid_auth", "token_revoked", "not_in_channel",
                                             "channel_not_found", "account_inactive", "missing_scope") else "refused"


# ── Keeping Slack in step ────────────────────────────────────

async def sync() -> int:
    """Post cards for new drafts and redraw cards whose post changed. Returns # of Slack writes."""
    if not configured() or not slack_channels.channel_id("social"):
        return 0
    async with _lock("sync"):
        await check_tokens()  # so a card never offers to publish through a dead token
        written = new = 0
        try:
            for post in list(reversed(store.POSTS)):  # oldest first, so the channel reads in order
                shown = post.get("slack")
                if not shown and (post.get("status") not in social_ops.OPEN_STATES or new >= MAX_NEW_CARDS):
                    continue
                outcome = await show_card(post, card(post))
                written += outcome in ("written", "gone")
                new += outcome == "written" and not shown
                if outcome == "stop":
                    break
        finally:
            if written:
                social_ops.persist()
        return written


# ── Button clicks ────────────────────────────────────────────

def _current(post_id: str, fp: str) -> Dict[str, Any]:
    """The post, if it is still open and still reads as it did on the card."""
    try:
        post = social_ops.get_post(post_id)
    except KeyError:
        raise AgentRuntimeError("That post no longer exists.", 404)
    if post.get("status") not in social_ops.OPEN_STATES:
        raise AgentRuntimeError(f"Nothing to do: the post is already {post.get('status')}.", 409)
    if fp != text_fp(post):
        raise AgentRuntimeError("The text changed since this card was drawn. Check the new version first.", 409)
    return post


async def decide(action: str, value: str, user: str, response_url: str) -> None:
    """Approve, reject or cancel. Runs after Slack has been acknowledged, so problems go back as a private note."""
    post_id, _, fp = value.partition("|")
    try:
        async with _lock("decide"):  # two quick clicks must not send one post twice
            if action == "post_cancel":
                await _cancel(post_id, user)
                return
            post = _current(post_id, fp)
            if action == "post_reject":
                social_ops.reject_post(post_id, by=user)
            elif post.get("outcomeUnknown"):
                raise AgentRuntimeError("It may already be live. Check the network and retry from the dashboard.", 409)
            else:
                await check_tokens(max_age=60)
                if _dead_linkedin(post) == "blocked":
                    raise AgentRuntimeError(f"{TOKEN_HELP}, then approve.", 503)
                await social_ops.approve_post(post_id, approved_by=user)
    except AgentRuntimeError as exc:
        await _respond(response_url, str(exc))
    except Exception:  # noqa: BLE001 - the click must get an answer
        logger.exception("Slack %s of %s failed", action, post_id)
        await _respond(response_url, "That didn't work. Check the dashboard for the post's state.")
    finally:
        await sync()


async def _cancel(post_id: str, user: str) -> None:
    """Pull a scheduled post back. No text check: stopping a post is safe whatever it says now."""
    try:
        post = social_ops.get_post(post_id)
    except KeyError:
        raise AgentRuntimeError("That post no longer exists.", 404)
    if post.get("status") != "scheduled":
        raise AgentRuntimeError(f"Too late or already done: the post is {post.get('status')}.", 409)
    await social_ops.cancel_post(post_id)
    post["cancelledBy"] = user
    social_ops.persist()


async def open_editor(value: str, trigger_id: str, response_url: str) -> None:
    """Slack's trigger_id expires after 3 seconds, so this runs before the click is acknowledged."""
    post_id, _, fp = value.partition("|")
    try:
        post = _current(post_id, fp)
    except AgentRuntimeError as exc:
        await _respond(response_url, str(exc))  # the loop redraws the card; no time to do it here
        return
    try:
        result = await _api("views.open", {"trigger_id": trigger_id, "view": edit_view(post)})
    except httpx.HTTPError as exc:
        result = {"ok": False, "error": str(exc)[:100]}
    if not result.get("ok"):
        await _respond(response_url, f"Slack would not open the editor: {result.get('error')}")


def save_edit(view: Dict[str, Any], user: str) -> Optional[Dict[str, str]]:
    """Apply a submitted editor. Returns Slack field errors (block_id → message), or None when saved."""
    values = (view.get("state") or {}).get("values") or {}
    variants = {block[2:]: (fields.get("text") or {}).get("value") or ""
                for block, fields in values.items() if block.startswith("v_")}
    first = next(iter(values), None)
    try:
        meta = json.loads(view.get("private_metadata") or "{}")
        _current(meta.get("id", ""), meta.get("fp", ""))
        social_ops.edit_post(meta["id"], variants, by=user)
    except AgentRuntimeError as exc:
        field = next((f"v_{p}" for p in variants if str(exc).startswith(f"{NAMES.get(p, p)}:")), first)
        return {field: str(exc)} if field else None
    return None


# ── Loop ─────────────────────────────────────────────────────

_task: Optional[asyncio.Task] = None


async def _loop(interval: float) -> None:
    while True:
        try:
            from app.agents import slack_engagement

            await slack_channels.ensure()
            await sync()
            await slack_engagement.sync()
        except Exception:  # noqa: BLE001 - a Slack outage must not end the loop
            logger.exception("Slack approval sync failed")
        await asyncio.sleep(interval)


def start_loop() -> None:
    global _task
    if not configured():
        missing = [k for k in ENV if not _env(k)]
        if len(missing) < len(ENV):
            logger.warning("Slack approvals are off; still missing %s", ", ".join(missing))
        return
    if os.getenv("SLACK_SYNC_LOOP", "true").lower() == "false" or _task is not None:
        return
    _task = asyncio.get_event_loop().create_task(_loop(max(10.0, float(os.getenv("SLACK_SYNC_INTERVAL", "30")))))


async def stop_loop() -> None:
    global _task
    if _task:
        _task.cancel()
        _task = None
