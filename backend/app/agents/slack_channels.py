"""
The four Slack channels the agents talk to you in, created on first run.

    pretzel-social   draft cards (Approve / Edit / Reject), publish failures, X mentions and
                     LinkedIn comments with a drafted reply
    pretzel-sales    cold email: paused, blocked, drafts waiting
    pretzel-support  customer tickets waiting for a reply
    pretzel-daily    the orchestrator's daily check-in, and anything that concerns the whole system

Needs SLACK_BOT_TOKEN (scopes chat:write, groups:write, groups:read) and SLACK_APPROVER_IDS. The
channels are private, the people in SLACK_APPROVER_IDS are invited, and the channel IDs are kept
on the volume. To use a channel you already have, set SLACK_CHANNEL_SOCIAL / _SALES / _SUPPORT /
_DAILY to its ID (and invite the bot to it); nothing is created for that one.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any, Dict, Optional

from app.agents.jsonstate import JsonFile

logger = logging.getLogger(__name__)

# key -> (channel name, override variable)
CHANNELS = {
    "social": ("pretzel-social", "SLACK_CHANNEL_SOCIAL"),
    "sales": ("pretzel-sales", "SLACK_CHANNEL_SALES"),
    "support": ("pretzel-support", "SLACK_CHANNEL_SUPPORT"),
    "daily": ("pretzel-daily", "SLACK_CHANNEL_DAILY"),
}
# Alert key prefix -> channel. Anything else goes to the daily channel.
ROUTES = (
    (("breaker:", "sales-", "send-outcome-unknown", "learning-harm-"), "sales"),
    (("publish-failed:", "social-", "mentions-"), "social"),
    (("support-",), "support"),
)
RETRY_SECONDS = 600

_file = JsonFile("SLACK_STATE_PATH", "slack-channels.json")
_state: Dict[str, Any] = {"channels": {}, "loaded": False, "retryAt": 0.0}


def reset() -> None:
    _state.update(channels={}, loaded=False, retryAt=0.0)


def _load() -> None:
    if not _state["loaded"]:
        _state["channels"].update(_file.load().get("channels") or {})
        _state["loaded"] = True


def _override(key: str) -> str:
    value = os.getenv(CHANNELS[key][1], "").strip()
    if not value and key == "social":
        value = os.getenv("SLACK_APPROVAL_CHANNEL", "").strip()
    return value


def channel_id(key: str) -> str:
    _load()
    return _override(key) or (_state["channels"].get(key) or {}).get("id", "")


def ready() -> bool:
    """Can alerts go to Slack through the bot?"""
    return bool(os.getenv("SLACK_BOT_TOKEN", "").strip()) and any(channel_id(k) for k in CHANNELS)


def route(alert_key: str) -> str:
    return next((name for prefixes, name in ROUTES if alert_key.startswith(prefixes)), "daily")


async def post(alert_key: str, text: str) -> None:
    """Send an alert to its channel (the daily one if that doesn't exist yet). Raises if Slack refuses."""
    from app.agents import slack_approvals as slack

    channel = channel_id(route(alert_key)) or channel_id("daily")
    if not channel:
        raise RuntimeError("no Slack channel for this alert yet")
    result = await slack._api("chat.postMessage", {"channel": channel, "text": slack._esc(text),
                                                   "unfurl_links": False})
    if not result.get("ok"):
        raise RuntimeError(f"Slack: {result.get('error')}")


async def _find(name: str) -> Optional[str]:
    """The ID of an existing private channel the bot is in."""
    from app.agents import slack_approvals as slack

    cursor = ""
    while True:
        page = await slack._api("conversations.list", {"types": "private_channel", "limit": 200, "cursor": cursor,
                                                       "exclude_archived": "true"}, form=True)
        match = next((c["id"] for c in page.get("channels") or [] if c.get("name") == name), None)
        cursor = (page.get("response_metadata") or {}).get("next_cursor") or ""
        if match or not cursor or not page.get("ok"):
            return match


async def ensure() -> None:
    """Create any missing channel and invite the approvers. Does nothing once all of that is done."""
    from app.agents import slack_approvals as slack

    people = ",".join(sorted(slack.approvers()))
    if not os.getenv("SLACK_BOT_TOKEN", "").strip() or not people or time.time() < _state["retryAt"]:
        return
    _load()
    changed = False
    for key, (name, _) in CHANNELS.items():
        if _override(key):
            continue
        entry = _state["channels"].get(key)
        if not entry:
            result = await slack._api("conversations.create", {"name": name, "is_private": True})
            found = (result.get("channel") or {}).get("id") if result.get("ok") else None
            if result.get("error") == "name_taken":
                found = await _find(name)
            if not found:
                logger.warning("Could not create Slack channel #%s: %s. If it already exists, invite the bot to "
                               "it or set %s.", name, result.get("error"), CHANNELS[key][1])
                _state["retryAt"] = time.time() + RETRY_SECONDS
                continue
            entry = _state["channels"][key] = {"id": found, "invited": ""}
            changed = True
        if entry.get("invited") != people:  # new channel, or someone was added to the list
            result = await slack._api("conversations.invite", {"channel": entry["id"], "users": people})
            if result.get("ok") or result.get("error") == "already_in_channel":
                entry["invited"] = people
                changed = True
            else:
                logger.warning("Could not invite to #%s: %s", name, result.get("error"))
                _state["retryAt"] = time.time() + RETRY_SECONDS
    if changed:
        _file.save({"channels": _state["channels"]})
