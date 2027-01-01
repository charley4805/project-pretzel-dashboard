"""
Reply requests in #pretzel-social: one card per X mention or LinkedIn comment that needs an answer.

    store.ENGAGEMENT ──sync()──▶ card: what they said + the drafted reply
        X         Send reply · Edit · Dismiss          (Send posts it on X)
        LinkedIn  Open on LinkedIn · Mark replied · Edit · Dismiss
                  (LinkedIn gives us no way to read or answer comments by API, so the person pastes it)
        no text   Add comment: paste what they said, and the agent drafts from it

Same rules as the post cards in slack_approvals: only SLACK_APPROVER_IDS may click, and a button
carries a fingerprint, so a reply that changed since the card was drawn is never sent unseen.
"""
from __future__ import annotations

import hashlib
import json
import logging
from typing import Any, Coroutine, Dict, Optional, Tuple

import httpx

from app.agents import engagement, slack_approvals as slack, slack_channels, store
from app.agents.llm import AgentRuntimeError

logger = logging.getLogger(__name__)

EDITORS = ("eng_edit", "eng_comment")  # action id of the button = callback id of the editor it opens
ACTIONS = ("eng_send", "eng_done", "eng_dismiss", *EDITORS)


def fingerprint(item: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps([item.get("content"), item.get("draft")]).encode()).hexdigest()[:12]


def _plain(text: str) -> Dict[str, Any]:
    return {"type": "section", "text": {"type": "plain_text", "text": text[:slack.TEXT_CHUNK]}}


def card(item: Dict[str, Any]) -> Dict[str, Any]:
    linkedin, draft = item["platform"] == "linkedin", item.get("draft")
    network = slack.NAMES[item["platform"]]
    kind = "comment" if item.get("actionType") == "comment" else "mention"
    title = f"{network} {kind}" + (": reply needed" if engagement.is_open(item) else "")
    who = slack._esc(item.get("userName") or item.get("userHandle"))
    blocks = [{"type": "header", "text": {"type": "plain_text", "text": title}},
              slack._md(f"*{who}* · <{item['url']}|open on {network}>")]
    if item.get("content"):
        blocks.append(_plain(item["content"]))

    if not engagement.is_open(item):
        by = slack._esc((item.get("reply") or {}).get("by") or "")
        blocks.append(slack._md({"replied": f":white_check_mark: Replied{f' by {by}' if by else ''}.",
                                 "dismissed": ":x: Dismissed.",
                                 "skipped": ":no_bell: Judged spam; no reply needed."}.get(item["status"], "Closed.")))
    else:
        value = f"{item['id']}|{fingerprint(item)}"
        buttons, warnings = [], []
        if draft:
            blocks.append(slack._md("*Suggested reply*"))
            # Preformatted: shown exactly as written, and Slack offers to copy it.
            blocks.append({"type": "rich_text", "elements": [
                {"type": "rich_text_preformatted", "elements": [{"type": "text", "text": draft}]}]})
        elif item.get("content"):
            blocks.append(slack._md("_No draft yet. Press Edit to write the reply yourself._"))
        else:
            blocks.append(slack._md("_The notification didn't include the comment. Open it, then paste it with "
                                    "*Add comment* to get a drafted reply._"))
        if item.get("worthReplying") is False:
            warnings.append("The agent thinks this doesn't need a reply.")
        if item.get("productGap"):  # a compliment needs no capability, so only the gap is worth raising
            warnings.append(f"Pretzel doesn't do this yet: {item['productGap']}")
        if item.get("flaggedWords"):
            warnings.append("Prohibited words: " + ", ".join(item["flaggedWords"]))
        expert = item.get("expert") or {}
        if expert and not expert.get("passed"):
            warnings.append("Product expert: " + "; ".join(expert.get("issues") or ["did not pass it"]))
        if item.get("error"):
            warnings.append(item["error"])
        if item.get("outcomeUnknown"):
            warnings.append("The reply may already be live. Check X before doing anything else.")
        if warnings:
            blocks.append(slack._md("\n".join(f":warning: {slack._esc(w)}" for w in warnings)))

        if linkedin:
            link = slack._button("Open on LinkedIn", "eng_open", value, style="primary")
            link["url"] = item["url"]
            buttons.append(link)
            if not item.get("content"):
                buttons.append(slack._button("Add comment", "eng_comment", value))
            buttons.append(slack._button("Mark replied", "eng_done", value))
        elif draft and not item.get("outcomeUnknown"):
            buttons.append(slack._button("Send reply", "eng_send", value, style="primary",
                                         confirm="It is posted on X right away."))
        buttons.append(slack._button("Edit", "eng_edit", value))
        buttons.append(slack._button("Dismiss", "eng_dismiss", value, style="danger", confirm="No reply will be sent."))
        if linkedin and draft:
            blocks.append({"type": "context", "elements": [{"type": "mrkdwn", "text":
                           "Copy the reply, paste it on LinkedIn, then press *Mark replied*."}]})
        blocks.append({"type": "actions", "elements": buttons})

    return {"text": slack._esc(f"{title}: {item.get('userName')}: {(item.get('content') or '')[:150]}"),
            "blocks": blocks, "unfurl_links": False, "unfurl_media": False}


async def sync() -> int:
    """Post cards for items that need an answer and redraw the ones that changed. Returns # of Slack writes."""
    if not slack.configured() or not slack_channels.channel_id("social"):
        return 0
    async with slack._lock("engagement-sync"):
        written = new = 0
        try:
            for item in list(reversed(store.ENGAGEMENT)):  # oldest first
                shown = item.get("slack")
                if not shown and (not engagement.is_open(item) or not engagement.is_fresh(item)
                                  or new >= slack.MAX_NEW_CARDS):
                    continue
                outcome = await slack.show_card(item, card(item))
                written += outcome in ("written", "gone")
                new += outcome == "written" and not shown
                if outcome == "stop":
                    break
        finally:
            if written:
                engagement.persist()
        return written


def _current(value: str) -> Dict[str, Any]:
    """The item, if it is still open and still reads as it did on the card."""
    item_id, _, fp = value.partition("|")
    try:
        item = engagement.get_item(item_id)
    except KeyError:
        raise AgentRuntimeError("That one is no longer in the list.", 404)
    if not engagement.is_open(item):
        raise AgentRuntimeError(f"Nothing to do: it is already {item.get('status')}.", 409)
    if fp != fingerprint(item):
        raise AgentRuntimeError("The text changed since this card was drawn. Check the new version first.", 409)
    return item


async def decide(action: str, value: str, user: str, response_url: str) -> None:
    """Send, mark replied or dismiss. Runs after Slack has been acknowledged."""
    try:
        async with slack._lock("engagement-decide"):  # two quick clicks must not send one reply twice
            item = _current(value)
            if action == "eng_dismiss":
                engagement.dismiss(item["id"], by=user)
            elif (action == "eng_done") != (item["platform"] == "linkedin"):
                raise AgentRuntimeError("That button doesn't fit this network.", 422)
            elif item.get("outcomeUnknown"):
                raise AgentRuntimeError("The reply may already be live. Check X first.", 409)
            else:
                await engagement.send_reply(item["id"], item.get("draft") or "", user)
    except AgentRuntimeError as exc:
        await slack._respond(response_url, str(exc))
    except Exception:  # noqa: BLE001 - the click must get an answer
        logger.exception("Slack %s failed", action)
        await slack._respond(response_url, "That didn't work. Check Social → Engagement in the dashboard.")
    finally:
        await sync()


# ── Editors ──────────────────────────────────────────────────

def _view(action: str, item: Dict[str, Any], value: str) -> Dict[str, Any]:
    comment = action == "eng_comment"
    field = {"type": "plain_text_input", "action_id": "text", "multiline": True,
             "max_length": slack.TEXT_CHUNK if comment else engagement.reply_limit(item)}
    if not comment and item.get("draft"):
        field["initial_value"] = item["draft"]
    return {"type": "modal", "callback_id": action, "private_metadata": value,
            "title": {"type": "plain_text", "text": "Add comment" if comment else "Edit reply"},
            "submit": {"type": "plain_text", "text": "Draft reply" if comment else "Save"},
            "close": {"type": "plain_text", "text": "Cancel"},
            "blocks": [{"type": "input", "block_id": "reply", "element": field,
                        "label": {"type": "plain_text", "text": "What they wrote" if comment else "Our reply"}}]}


async def open_editor(action: str, value: str, trigger_id: str, response_url: str) -> None:
    """Runs before the click is acknowledged: Slack's trigger_id lasts 3 seconds."""
    try:
        view = _view(action, _current(value), value)
        result = await slack._api("views.open", {"trigger_id": trigger_id, "view": view})
        if not result.get("ok"):
            raise AgentRuntimeError(f"Slack would not open the editor: {result.get('error')}")
    except (AgentRuntimeError, httpx.HTTPError) as exc:
        await slack._respond(response_url, str(exc)[:200])


def submit(view: Dict[str, Any]) -> Tuple[Optional[Dict[str, str]], Optional[Coroutine]]:
    """Apply a submitted editor: (field errors, work to finish after Slack has its answer)."""
    text = ((((view.get("state") or {}).get("values") or {}).get("reply") or {}).get("text") or {}).get("value") or ""
    try:
        item = _current(view.get("private_metadata") or "")
        if not text.strip():
            raise AgentRuntimeError("This can't be empty.", 422)
        if view.get("callback_id") == "eng_edit":
            engagement.edit_draft(item["id"], text)
            return None, sync()
        return None, _add_comment(item["id"], text)
    except AgentRuntimeError as exc:
        return {"reply": str(exc)}, None


async def _add_comment(item_id: str, text: str) -> None:
    try:
        await engagement.set_comment(item_id, text)
    except AgentRuntimeError as exc:
        logger.warning("No draft for %s: %s", item_id, exc)  # the card shows the comment without a draft
    finally:
        await sync()
