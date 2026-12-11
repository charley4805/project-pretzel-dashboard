"""
Publishing rail for the social agent.

The agent writes posts; this module gets them onto the networks. We don't talk
to X / LinkedIn / Instagram / Facebook directly: OAuth, token refresh, media
rules and per-network quirks are delegated to Postiz (open-source, self-hostable
social scheduler, github.com/gitroomhq/postiz-app) through its public API.

    dashboard (agent drafts) ──approve──▶ Publisher.publish() ──▶ Postiz /public/v1/posts
                                                                       │ schedules + posts
    dashboard ◀── POST /social/webhooks/postiz (releaseURL, state) ◀───┘
              ◀── Publisher.sync() polling GET /posts (fallback if webhooks can't reach us)

Configuration (env vars):
    POSTIZ_API_KEY        Settings → Public API in Postiz. Unset = dry-run publisher.
    POSTIZ_API_URL        default https://api.postiz.com/public/v1 (Postiz Cloud).
                          Self-hosted: <your postiz backend URL>/public/v1
    POSTIZ_CHANNELS       optional pin, e.g. "twitter:clx..,linkedin:clz..". Otherwise
                          the first enabled channel of each network is used.
    POSTIZ_SHORTLINK      "true" to let Postiz shorten links (off: our UTM links stay readable)

API shape verified against postiz-app source (public.integrations.controller.ts,
create.post.dto.ts): auth header is the raw key (a "Bearer " prefix is tolerated),
POST /posts takes {type, date, shortLink, tags, posts:[{integration:{id}, value:[{content, image}], settings:{__type}}]}
and returns [{postId, integration}]. Content is HTML (p/br/a/strong...).
"""
from __future__ import annotations

import datetime as dt
import html
import logging
import os
import time
from typing import Any, Dict, List, Optional

import httpx

from app.agents.llm import AgentRuntimeError

logger = logging.getLogger(__name__)

# Postiz provider identifier → our platform key.
PROVIDER_TO_PLATFORM = {
    "x": "twitter",
    "linkedin": "linkedin",
    "linkedin-page": "linkedin",
    "instagram": "instagram",
    "instagram-standalone": "instagram",
    "facebook": "facebook",
}
# Prefer company pages over personal profiles when both are connected.
_PROVIDER_PREFERENCE = {"linkedin-page": 0, "linkedin": 1, "instagram": 0, "instagram-standalone": 1}

# Platforms that refuse text-only posts.
NEEDS_MEDIA = {"instagram"}


def _settings_for(provider: str) -> Dict[str, Any]:
    """Minimum valid provider settings (Postiz validates these with class-validator)."""
    if provider == "x":
        return {"__type": "x", "who_can_reply_post": "everyone"}
    if provider in ("instagram", "instagram-standalone"):
        return {"__type": provider, "post_type": "post"}
    return {"__type": provider}


def text_to_html(text: str) -> str:
    """Plain text → the HTML Postiz's editor stores; each line becomes a paragraph."""
    lines = text.split("\n")
    return "".join(f"<p>{html.escape(line, quote=False)}</p>" if line.strip() else "<p></p>" for line in lines)


def _iso(ts: dt.datetime) -> str:
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.timezone.utc)
    return ts.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


class PublishError(AgentRuntimeError):
    pass


class DryRunPublisher:
    """No Postiz key: posts move through the same states, nothing leaves the building."""

    name = "dry-run"
    live = False

    async def status(self) -> Dict[str, Any]:
        return {"provider": self.name, "live": False,
                "reason": "POSTIZ_API_KEY is not set; approved posts are recorded but not sent"}

    async def channels(self, refresh: bool = False) -> List[Dict[str, Any]]:
        return []

    async def publish(self, variants: Dict[str, str], when: Optional[dt.datetime], now: bool,
                      media: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
        return {"externalIds": {}, "skipped": {}, "dryRun": True}

    async def cancel(self, external_ids: Dict[str, str]) -> None:
        return None

    async def fetch_states(self, start: dt.datetime, end: dt.datetime) -> List[Dict[str, Any]]:
        return []


class PostizPublisher:
    name = "postiz"
    live = True

    def __init__(self, api_key: str, base_url: str, pinned: Dict[str, str], shortlink: bool,
                 transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self._key = api_key
        self._base = base_url.rstrip("/")
        self._pinned = pinned
        self._shortlink = shortlink
        self._transport = transport
        self._channels: List[Dict[str, Any]] = []
        self._channels_at = 0.0

    # Postiz's public API is rate limited per org (env API_LIMIT, 30/h by default
    # on self-hosted). Channels are cached so a publish costs exactly one call.
    _CHANNEL_TTL = 600

    async def _call(self, method: str, path: str, **kw) -> Any:
        try:
            async with httpx.AsyncClient(timeout=30, transport=self._transport) as client:
                resp = await client.request(method, f"{self._base}{path}",
                                            headers={"Authorization": self._key}, **kw)
        except httpx.HTTPError as exc:
            raise PublishError(f"Postiz unreachable at {self._base}: {exc}", 502) from exc
        if resp.status_code == 429:
            raise PublishError("Postiz rate limit reached; try again later (raise API_LIMIT on self-hosted)", 429)
        if resp.status_code in (401, 403):
            raise PublishError(f"Postiz rejected the API key: {resp.text[:200]}", 502)
        if resp.status_code >= 400:
            # PostValidationException bodies name the provider and the rule that failed.
            raise PublishError(f"Postiz {resp.status_code}: {resp.text[:400]}", 502)
        return resp.json() if resp.content else None

    async def status(self) -> Dict[str, Any]:
        try:
            channels = await self.channels(refresh=True)
        except PublishError as exc:
            return {"provider": self.name, "live": True, "ok": False, "reason": str(exc), "baseUrl": self._base}
        connected = sorted({c["platform"] for c in channels if c["platform"] and not c["disabled"]})
        return {"provider": self.name, "live": True, "ok": True, "reason": None,
                "baseUrl": self._base, "connectedPlatforms": connected}

    async def channels(self, refresh: bool = False) -> List[Dict[str, Any]]:
        if refresh or not self._channels or time.monotonic() - self._channels_at > self._CHANNEL_TTL:
            raw = await self._call("GET", "/integrations") or []
            self._channels = [
                {
                    "id": c.get("id"),
                    "name": c.get("name"),
                    "provider": c.get("identifier"),
                    "platform": PROVIDER_TO_PLATFORM.get(c.get("identifier", "")),
                    "picture": c.get("picture"),
                    "profile": c.get("profile"),
                    "disabled": bool(c.get("disabled")),
                }
                for c in raw if isinstance(c, dict)
            ]
            self._channels_at = time.monotonic()
        return self._channels

    async def _resolve(self, platform: str) -> Optional[Dict[str, Any]]:
        channels = await self.channels()
        if platform in self._pinned:
            return next((c for c in channels if c["id"] == self._pinned[platform]), None)
        candidates = [c for c in channels if c["platform"] == platform and not c["disabled"]]
        candidates.sort(key=lambda c: _PROVIDER_PREFERENCE.get(c["provider"], 0))
        return candidates[0] if candidates else None

    async def publish(self, variants: Dict[str, str], when: Optional[dt.datetime], now: bool,
                      media: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
        posts, by_channel, skipped = [], {}, {}
        for platform, text in variants.items():
            if not text.strip():
                skipped[platform] = "empty variant"
                continue
            if platform in NEEDS_MEDIA and not media:
                skipped[platform] = f"{platform} needs an image or video"
                continue
            channel = await self._resolve(platform)
            if channel is None:
                skipped[platform] = f"no {platform} channel connected in Postiz"
                continue
            by_channel[channel["id"]] = platform
            posts.append({
                "integration": {"id": channel["id"]},
                "value": [{"content": text_to_html(text), "image": media or []}],
                "settings": _settings_for(channel["provider"]),
            })
        if not posts:
            raise PublishError("Nothing to publish: " + "; ".join(f"{k}: {v}" for k, v in skipped.items()), 422)

        body = {
            "type": "now" if now else "schedule",
            "date": _iso(when or dt.datetime.now(dt.timezone.utc)),
            "shortLink": self._shortlink,
            "tags": [],
            "posts": posts,
        }
        created = await self._call("POST", "/posts", json=body) or []
        external = {by_channel[c["integration"]]: c["postId"] for c in created
                    if isinstance(c, dict) and c.get("integration") in by_channel}
        return {"externalIds": external, "skipped": skipped, "dryRun": False}

    async def cancel(self, external_ids: Dict[str, str]) -> None:
        # One publish = one Postiz group; deleting any member deletes the group.
        first = next(iter(external_ids.values()), None)
        if first:
            await self._call("DELETE", f"/posts/{first}")

    async def fetch_states(self, start: dt.datetime, end: dt.datetime) -> List[Dict[str, Any]]:
        data = await self._call("GET", "/posts", params={"startDate": _iso(start), "endDate": _iso(end)}) or {}
        return data.get("posts", []) if isinstance(data, dict) else []


def _parse_pins(raw: str) -> Dict[str, str]:
    pins = {}
    for part in raw.split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            if k.strip() and v.strip():
                pins[k.strip().lower()] = v.strip()
    return pins


_publisher = None


def get_publisher():
    global _publisher
    if _publisher is None:
        key = os.getenv("POSTIZ_API_KEY", "").strip()
        if key:
            _publisher = PostizPublisher(
                api_key=key,
                base_url=os.getenv("POSTIZ_API_URL", "https://api.postiz.com/public/v1"),
                pinned=_parse_pins(os.getenv("POSTIZ_CHANNELS", "")),
                shortlink=os.getenv("POSTIZ_SHORTLINK", "false").lower() == "true",
            )
        else:
            _publisher = DryRunPublisher()
    return _publisher


def set_publisher(publisher) -> None:
    """Tests swap in a PostizPublisher with a mock transport."""
    global _publisher
    _publisher = publisher
