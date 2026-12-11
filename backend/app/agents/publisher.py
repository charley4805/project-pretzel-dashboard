"""
Publishing rails for the social agent.

The agent writes posts; a publisher gets them onto the networks. Three rails,
picked by SOCIAL_PUBLISHER (see get_publisher):

    dryrun    default. Posts move through every state; nothing is sent.
    linkedin  LinkedInPublisher: posts straight to the LinkedIn REST Posts API with
              our own token. No third-party service to host or pay for. LinkedIn
              has no scheduling API, so scheduled posts wait here and the autopilot
              loop publishes them when due (social_ops.publish_due).
    postiz    PostizPublisher: X / LinkedIn / Instagram / Facebook through Postiz
              (github.com/gitroomhq/postiz-app), which schedules and posts itself.

The Postiz rail:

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
    """`outcome_unknown`: the request may have reached the network (timeout after
    sending). Never retried automatically, so a post can't go out twice."""

    def __init__(self, message: str, status_code: int = 502, outcome_unknown: bool = False):
        super().__init__(message, status_code)
        self.outcome_unknown = outcome_unknown


class DryRunPublisher:
    """No Postiz key: posts move through the same states, nothing leaves the building."""

    name = "dry-run"
    label = "Dry run"
    live = False
    remote_scheduling = True  # "scheduled" is just a recorded state; nothing to wait for

    async def status(self) -> Dict[str, Any]:
        return {"provider": self.name, "label": self.label, "live": False, "canSync": False,
                "reason": "No publisher configured (SOCIAL_PUBLISHER); approved posts are recorded but not sent"}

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
    label = "Postiz"
    live = True
    remote_scheduling = True  # Postiz holds the schedule and posts on time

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
            return {"provider": self.name, "label": self.label, "live": True, "canSync": True, "ok": False,
                    "reason": str(exc), "baseUrl": self._base}
        connected = sorted({c["platform"] for c in channels if c["platform"] and not c["disabled"]})
        return {"provider": self.name, "label": self.label, "live": True, "canSync": True, "ok": True,
                "reason": None, "baseUrl": self._base, "connectedPlatforms": connected}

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


# ════════════════════════════════════════════════════════════
# DIRECT LINKEDIN
# ════════════════════════════════════════════════════════════

LINKEDIN_API = "https://api.linkedin.com/rest"
# LinkedIn versions its REST API monthly and retires each version after about a
# year; a retired version gets 426. Postiz's production provider pins 202611.
LINKEDIN_DEFAULT_VERSION = "202611"
# Little-text reserved characters; unescaped, LinkedIn treats them as markup
# (mentions, hashtags, formatting) or rejects the post. Same set Postiz escapes.
_LITTLE_TEXT_RESERVED = set("\\<>#~_|[]*(){}@")


def escape_little_text(text: str) -> str:
    """Plain text → LinkedIn `commentary`. Hashtags come out as literal #words."""
    return "".join("\\" + ch if ch in _LITTLE_TEXT_RESERVED else ch for ch in text)


def _author_urn(raw: str) -> str:
    raw = raw.strip()
    if raw.startswith("urn:li:"):
        return raw
    return f"urn:li:person:{raw}" if raw else ""


class LinkedInPublisher:
    """Posts straight to LinkedIn (REST Posts API). LinkedIn only; other platforms are skipped.

    Token: a member access token with `w_member_social` (post as yourself) or
    `w_organization_social` with an organization author (post as a company page;
    needs LinkedIn's Community Management API product). Member tokens last 60
    days and self-serve apps get no refresh token, so expiry shows up as a 401:
    the post is marked failed with a "reconnect" message and can be retried after
    LINKEDIN_ACCESS_TOKEN is replaced. Set LINKEDIN_TOKEN_EXPIRES_AT to get a
    warning on the Publishing tab a week before.
    """

    name = "linkedin"
    label = "LinkedIn (direct)"
    live = True
    remote_scheduling = False  # LinkedIn has no scheduling API; social_ops.publish_due posts on time
    platforms = {"linkedin"}

    def __init__(self, token: str, author: str, version: str = LINKEDIN_DEFAULT_VERSION,
                 expires_at: Optional[dt.datetime] = None,
                 transport: Optional[httpx.AsyncBaseTransport] = None) -> None:
        self._token = token
        self.author = _author_urn(author)
        self._version = version
        self._expires_at = expires_at
        self._transport = transport

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "LinkedIn-Version": self._version,
            "X-Restli-Protocol-Version": "2.0.0",
            "Content-Type": "application/json",
        }

    def skipped_for(self, variants: Dict[str, str]) -> Dict[str, str]:
        skipped = {}
        for platform, text in variants.items():
            if platform not in self.platforms:
                skipped[platform] = f"the direct publisher only posts to LinkedIn"
            elif not text.strip():
                skipped[platform] = "empty variant"
        return skipped

    async def status(self) -> Dict[str, Any]:
        reason, ok = None, True
        if not self.author:
            ok, reason = False, "Set LINKEDIN_AUTHOR_URN (or LINKEDIN_PERSON_URN) to the person or organization URN to post as"
        elif self._expires_at:
            left = self._expires_at - dt.datetime.now(dt.timezone.utc)
            if left.total_seconds() <= 0:
                ok, reason = False, "LinkedIn token has expired; generate a new one and update LINKEDIN_ACCESS_TOKEN"
            elif left < dt.timedelta(days=7):
                reason = f"LinkedIn token expires in {max(1, left.days)} day(s); renew LINKEDIN_ACCESS_TOKEN"
        return {"provider": self.name, "label": self.label, "live": True, "canSync": False, "ok": ok,
                "reason": reason, "author": self.author, "connectedPlatforms": ["linkedin"],
                "apiVersion": self._version,
                "tokenExpiresAt": self._expires_at.isoformat() if self._expires_at else None}

    async def channels(self, refresh: bool = False) -> List[Dict[str, Any]]:
        kind = "organization" if ":organization:" in self.author else "person"
        return [{"id": self.author, "name": f"LinkedIn {kind}", "provider": f"linkedin-{kind}",
                 "platform": "linkedin", "disabled": not self.author}]

    async def publish(self, variants: Dict[str, str], when: Optional[dt.datetime], now: bool,
                      media: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
        """Posts immediately; social_ops only calls this when the post is due."""
        skipped = self.skipped_for(variants)
        text = variants.get("linkedin", "")
        if "linkedin" in skipped or "linkedin" not in variants:
            raise PublishError("Nothing to publish: " + ("; ".join(f"{k}: {v}" for k, v in skipped.items())
                                                         or "no LinkedIn variant"), 422)
        if not self.author:
            raise PublishError("LinkedIn author URN is not configured", 503)
        body = {
            "author": self.author,
            "commentary": escape_little_text(text),
            "visibility": "PUBLIC",
            "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [],
                             "thirdPartyDistributionChannels": []},
            "lifecycleState": "PUBLISHED",
            "isReshareDisabledByAuthor": False,
        }
        try:
            async with httpx.AsyncClient(timeout=30, transport=self._transport) as client:
                resp = await client.post(f"{LINKEDIN_API}/posts", headers=self._headers(), json=body)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise PublishError(f"Could not reach LinkedIn: {exc}", 502) from exc  # never sent: safe to retry
        except httpx.HTTPError as exc:
            raise PublishError("LinkedIn did not answer after the post was sent; check the page before "
                               f"retrying so it isn't posted twice ({exc.__class__.__name__})", 504,
                               outcome_unknown=True) from exc

        if resp.status_code == 401:
            raise PublishError("LinkedIn rejected the token (expired or revoked); generate a new one and "
                               "update LINKEDIN_ACCESS_TOKEN, then retry", 502)
        if resp.status_code == 403:
            raise PublishError("LinkedIn refused: the token lacks w_member_social (or w_organization_social "
                               f"for a company page) for {self.author}: {resp.text[:200]}", 502)
        if resp.status_code == 426:
            raise PublishError(f"LinkedIn API version {self._version} is retired; set LINKEDIN_API_VERSION "
                               "to a current YYYYMM version", 502)
        if resp.status_code == 429:
            raise PublishError("LinkedIn rate limit reached; try again later", 429)
        if resp.status_code >= 400:
            raise PublishError(f"LinkedIn {resp.status_code}: {resp.text[:400]}", 502)

        urn = resp.headers.get("x-restli-id") or resp.headers.get("x-linkedin-id") or ""
        if not urn:
            raise PublishError("LinkedIn accepted the post but returned no id; check the page", 502,
                               outcome_unknown=True)
        return {
            "externalIds": {"linkedin": urn},
            "skipped": skipped,
            "dryRun": False,
            "published": True,
            "releaseUrls": {"linkedin": f"https://www.linkedin.com/feed/update/{urn}"},
        }

    async def cancel(self, external_ids: Dict[str, str]) -> None:
        # Only unsent posts can be cancelled (social_ops refuses published ones),
        # and unsent posts never reached LinkedIn.
        return None

    async def fetch_states(self, start: dt.datetime, end: dt.datetime) -> List[Dict[str, Any]]:
        return []


def _parse_expiry(raw: str) -> Optional[dt.datetime]:
    raw = raw.strip()
    if not raw:
        return None
    try:
        ts = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        logger.warning(f"Ignoring LINKEDIN_TOKEN_EXPIRES_AT={raw!r}: not an ISO date")
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)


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
    """SOCIAL_PUBLISHER = linkedin | postiz | dryrun.

    Unset: Postiz if POSTIZ_API_KEY is set, else dry run. LinkedIn is opt-in on
    purpose: LINKEDIN_ACCESS_TOKEN may already exist for the read-only feed, and
    approving a post must not start publishing for real without a deliberate switch.
    """
    global _publisher
    if _publisher is None:
        choice = os.getenv("SOCIAL_PUBLISHER", "").strip().lower()
        key = os.getenv("POSTIZ_API_KEY", "").strip()
        if choice == "linkedin":
            token = os.getenv("LINKEDIN_ACCESS_TOKEN", "").strip()
            if token:
                _publisher = LinkedInPublisher(
                    token=token,
                    author=os.getenv("LINKEDIN_AUTHOR_URN", "") or os.getenv("LINKEDIN_PERSON_URN", ""),
                    version=os.getenv("LINKEDIN_API_VERSION", "").strip() or LINKEDIN_DEFAULT_VERSION,
                    expires_at=_parse_expiry(os.getenv("LINKEDIN_TOKEN_EXPIRES_AT", "")),
                )
            else:
                logger.warning("SOCIAL_PUBLISHER=linkedin but LINKEDIN_ACCESS_TOKEN is empty; using dry run")
                _publisher = DryRunPublisher()
        elif key and choice in ("", "postiz"):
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
