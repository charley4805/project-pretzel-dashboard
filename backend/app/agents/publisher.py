"""
Publishing rails for the social agent.

The agent writes posts; a publisher gets them onto the networks. Three rails,
picked by SOCIAL_PUBLISHER (see get_publisher):

    linkedin / x  one direct rail; "linkedin,x" or "direct" = DirectPublisher (both)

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
from typing import Any, Awaitable, Callable, Dict, List, Optional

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
LINKEDIN_USERINFO = "https://api.linkedin.com/v2/userinfo"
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
        self.token_rejected = False  # a new token arrives with a redeploy, which builds a new publisher
        self._checked_at = 0.0

    @property
    def expires_at(self) -> Optional[dt.datetime]:
        return self._expires_at

    async def check_token(self, max_age: float = 3600) -> None:
        """Ask LinkedIn whether the token still works, without posting anything. 401 means it doesn't;
        403 only means it can't read the profile, which posting doesn't need."""
        if time.time() - self._checked_at < max_age:
            return
        try:
            async with httpx.AsyncClient(timeout=10, transport=self._transport) as client:
                resp = await client.get(LINKEDIN_USERINFO, headers={"Authorization": f"Bearer {self._token}"})
        except httpx.HTTPError as exc:
            logger.warning("Could not check the LinkedIn token: %s", exc)
            return
        if resp.status_code < 500 and resp.status_code != 429:
            self.token_rejected, self._checked_at = resp.status_code == 401, time.time()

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
        if self.token_rejected:
            ok, reason = False, "LinkedIn rejected the token; generate a new one and update LINKEDIN_ACCESS_TOKEN"
        elif not self.author:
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
            self.token_rejected, self._checked_at = True, time.time()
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

        self.token_rejected = False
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


def linkedin_rail(publisher) -> Optional[LinkedInPublisher]:
    """The direct LinkedIn publisher inside whatever is configured, if there is one."""
    rail = getattr(publisher, "rails", {}).get("linkedin", publisher)
    return rail if isinstance(rail, LinkedInPublisher) else None


async def check_tokens(max_age: float = 3600) -> None:
    rail = linkedin_rail(get_publisher())
    if rail:
        await rail.check_token(max_age)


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


# ════════════════════════════════════════════════════════════
# DIRECT X (TWITTER)
# ════════════════════════════════════════════════════════════

X_API = "https://api.x.com/2"
X_ENV = ("TWITTER_API_KEY", "TWITTER_API_SECRET", "TWITTER_ACCESS_TOKEN", "TWITTER_ACCESS_TOKEN_SECRET")


def oauth1_header(method: str, url: str, *, consumer_key: str, consumer_secret: str, token: str,
                  token_secret: str, params: Optional[Dict[str, str]] = None,
                  nonce: Optional[str] = None, timestamp: Optional[str] = None) -> str:
    """OAuth 1.0a HMAC-SHA1 Authorization header (RFC 5849).

    A JSON body is not part of the signature; only query params are. The read-only
    TWITTER_BEARER_TOKEN can't post: writing needs this user context.
    """
    import base64
    import hashlib
    import hmac
    import secrets
    from urllib.parse import quote

    def enc(v: str) -> str:
        return quote(str(v), safe="~-._")

    oauth = {
        "oauth_consumer_key": consumer_key,
        "oauth_nonce": nonce or secrets.token_hex(16),
        "oauth_signature_method": "HMAC-SHA1",
        "oauth_timestamp": timestamp or str(int(time.time())),
        "oauth_token": token,
        "oauth_version": "1.0",
    }
    pairs = sorted((enc(k), enc(v)) for k, v in {**(params or {}), **oauth}.items())
    base = "&".join([method.upper(), enc(url), enc("&".join(f"{k}={v}" for k, v in pairs))])
    key = f"{enc(consumer_secret)}&{enc(token_secret)}"
    oauth["oauth_signature"] = base64.b64encode(hmac.new(key.encode(), base.encode(), hashlib.sha1).digest()).decode()
    return "OAuth " + ", ".join(f'{enc(k)}="{enc(v)}"' for k, v in sorted(oauth.items()))


class XPublisher:
    """Posts straight to X (API v2 POST /2/tweets) as the account the access token belongs to.

    Two ways to authenticate as the account:
      - OAuth 2.0 user context (apps created from Dec 2026 only have this): connect the
        account once from Settings → Connections; tokens refresh themselves (x_oauth).
      - OAuth 1.0a: the four TWITTER_API_KEY / _SECRET / ACCESS_TOKEN / _SECRET values,
        generated *after* switching the app to Read and Write (older apps).
    Posting is billed per request by X (pay-per-use). Also sends approved replies (reply()).
    """

    name = "x"
    label = "X (direct)"
    live = True
    remote_scheduling = False
    platforms = {"twitter"}

    def __init__(self, consumer_key: str = "", consumer_secret: str = "", token: str = "", token_secret: str = "",
                 username: str = "", transport: Optional[httpx.AsyncBaseTransport] = None,
                 bearer: Optional[Callable[[], Awaitable[str]]] = None) -> None:
        self._ck, self._cs, self._t, self._ts = consumer_key, consumer_secret, token, token_secret
        self._bearer = bearer  # OAuth 2.0: returns a fresh user access token
        self.username = username.lstrip("@")
        self._transport = transport

    async def _auth_header(self, url: str) -> str:
        if self._bearer is not None:
            try:
                return f"Bearer {await self._bearer()}"
            except Exception as exc:  # token refresh failed: surface it as a publish error
                raise PublishError(str(exc), getattr(exc, "status_code", 502)) from exc
        return oauth1_header("POST", url, consumer_key=self._ck, consumer_secret=self._cs,
                             token=self._t, token_secret=self._ts)

    def skipped_for(self, variants: Dict[str, str]) -> Dict[str, str]:
        skipped = {}
        for platform, text in variants.items():
            if platform not in self.platforms:
                skipped[platform] = "the X publisher only posts to X"
            elif not text.strip():
                skipped[platform] = "empty variant"
        return skipped

    async def status(self) -> Dict[str, Any]:
        return {"provider": self.name, "label": self.label, "live": True, "canSync": False, "ok": True,
                "reason": None, "author": f"@{self.username}" if self.username else None,
                "connectedPlatforms": ["twitter"]}

    async def channels(self, refresh: bool = False) -> List[Dict[str, Any]]:
        return [{"id": self.username or "x", "name": f"X @{self.username}" if self.username else "X account",
                 "provider": "x", "platform": "twitter", "disabled": False}]

    async def _post_tweet(self, body: Dict[str, Any]) -> Dict[str, Any]:
        url = f"{X_API}/tweets"
        headers = {"Authorization": await self._auth_header(url), "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=30, transport=self._transport) as client:
                resp = await client.post(url, headers=headers, json=body)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise PublishError(f"Could not reach X: {exc}", 502) from exc
        except httpx.HTTPError as exc:
            raise PublishError("X did not answer after the post was sent; check the account before retrying "
                               f"so it isn't posted twice ({exc.__class__.__name__})", 504, outcome_unknown=True) from exc
        if resp.status_code == 401:
            raise PublishError("X rejected the credentials; " + (
                "reconnect the X account in Settings → Connections" if self._bearer is not None else
                "regenerate the access token and secret and update TWITTER_ACCESS_TOKEN / TWITTER_ACCESS_TOKEN_SECRET"), 502)
        if resp.status_code == 402:
            raise PublishError("X refused the post for billing: the developer account is out of API credits "
                               "(console.x.com → Billing → Credits)", 402)
        if resp.status_code == 403:
            raise PublishError("X refused the post (app lacks Read and Write permission, the plan doesn't include "
                               f"posting, or the text is a duplicate): {resp.text[:300]}", 502)
        if resp.status_code == 429:
            raise PublishError("X rate limit or monthly post cap reached; try again later", 429)
        if resp.status_code >= 400:
            raise PublishError(f"X {resp.status_code}: {resp.text[:400]}", 502)
        tweet_id = str(((resp.json() or {}).get("data") or {}).get("id") or "")
        if not tweet_id:
            raise PublishError("X accepted the post but returned no id; check the account", 502, outcome_unknown=True)
        return {"id": tweet_id, "url": f"https://x.com/{self.username or 'i/web'}/status/{tweet_id}"}

    async def publish(self, variants: Dict[str, str], when: Optional[dt.datetime], now: bool,
                      media: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
        skipped = self.skipped_for(variants)
        if "twitter" in skipped or "twitter" not in variants:
            raise PublishError("Nothing to publish: " + ("; ".join(f"{k}: {v}" for k, v in skipped.items())
                                                         or "no X variant"), 422)
        tweet = await self._post_tweet({"text": variants["twitter"]})
        return {"externalIds": {"twitter": tweet["id"]}, "skipped": skipped, "dryRun": False,
                "published": True, "releaseUrls": {"twitter": tweet["url"]}}

    async def reply(self, text: str, in_reply_to: str) -> Dict[str, Any]:
        return await self._post_tweet({"text": text, "reply": {"in_reply_to_tweet_id": in_reply_to}})

    async def cancel(self, external_ids: Dict[str, str]) -> None:
        return None

    async def fetch_states(self, start: dt.datetime, end: dt.datetime) -> List[Dict[str, Any]]:
        return []


def x_oauth1_configured() -> bool:
    return all(os.getenv(k, "").strip() for k in X_ENV)


def x_configured() -> bool:
    """Can post as the account: a connected OAuth 2.0 account, or the four OAuth 1.0a keys."""
    from app.agents import x_oauth

    return x_oauth.connected() or x_oauth1_configured()


def build_x_publisher() -> Optional[XPublisher]:
    from app.agents import x_oauth

    if x_oauth.connected():
        return XPublisher(username=x_oauth.TOKENS.get("username") or os.getenv("TWITTER_USERNAME", ""),
                          bearer=x_oauth.access_token)
    if x_oauth1_configured():
        return XPublisher(*(os.getenv(k, "").strip() for k in X_ENV), username=os.getenv("TWITTER_USERNAME", ""))
    return None


def build_linkedin_publisher() -> Optional[LinkedInPublisher]:
    token = os.getenv("LINKEDIN_ACCESS_TOKEN", "").strip()
    if not token:
        return None
    return LinkedInPublisher(
        token=token,
        author=os.getenv("LINKEDIN_AUTHOR_URN", "") or os.getenv("LINKEDIN_PERSON_URN", ""),
        version=os.getenv("LINKEDIN_API_VERSION", "").strip() or LINKEDIN_DEFAULT_VERSION,
        expires_at=_parse_expiry(os.getenv("LINKEDIN_TOKEN_EXPIRES_AT", "")),
    )


# ════════════════════════════════════════════════════════════
# SEVERAL DIRECT RAILS AT ONCE
# ════════════════════════════════════════════════════════════

class DirectPublisher:
    """LinkedIn and X together, each through its own API. Posts wait here until due.

    A post goes to every platform it has a rail for. If one network fails and
    another succeeds the post counts as published, and the failure is recorded on
    it per platform (never retried automatically: the other half is already live).
    """

    name = "direct"
    live = True
    remote_scheduling = False

    def __init__(self, rails: List[Any]) -> None:
        self.rails = {p: r for r in rails for p in r.platforms}
        self.label = " + ".join(r.label.replace(" (direct)", "") for r in rails) + " (direct)"
        self.platforms = set(self.rails)

    def skipped_for(self, variants: Dict[str, str]) -> Dict[str, str]:
        skipped = {}
        for platform, text in variants.items():
            if platform not in self.rails:
                skipped[platform] = f"no direct {platform} connection (connect it in Settings → Connections)"
            elif not text.strip():
                skipped[platform] = "empty variant"
        return skipped

    async def status(self) -> Dict[str, Any]:
        parts = [await r.status() for r in dict.fromkeys(self.rails.values())]
        problems = [p["reason"] for p in parts if p.get("reason")]
        return {"provider": self.name, "label": self.label, "live": True, "canSync": False,
                "ok": all(p.get("ok", True) for p in parts), "reason": "; ".join(problems) or None,
                "connectedPlatforms": sorted(self.rails), "rails": parts,
                "author": ", ".join(p["author"] for p in parts if p.get("author")),
                "tokenExpiresAt": next((p.get("tokenExpiresAt") for p in parts if p.get("tokenExpiresAt")), None)}

    async def channels(self, refresh: bool = False) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for r in dict.fromkeys(self.rails.values()):
            out += await r.channels(refresh)
        return out

    async def publish(self, variants: Dict[str, str], when: Optional[dt.datetime], now: bool,
                      media: Optional[List[Dict[str, str]]] = None) -> Dict[str, Any]:
        skipped = self.skipped_for(variants)
        targets = [p for p in variants if p not in skipped]
        if not targets:
            raise PublishError("Nothing to publish: " + "; ".join(f"{k}: {v}" for k, v in skipped.items()), 422)
        external, urls, errors = {}, {}, {}
        for platform in targets:
            try:
                res = await self.rails[platform].publish({platform: variants[platform]}, when, now, media)
            except PublishError as exc:
                errors[platform] = exc
                continue
            external.update(res["externalIds"])
            urls.update(res.get("releaseUrls", {}))
        if not external:
            first = next(iter(errors.values()))
            msg = "; ".join(f"{p}: {e}" for p, e in errors.items())
            raise PublishError(msg, first.status_code, outcome_unknown=any(e.outcome_unknown for e in errors.values()))
        for platform, exc in errors.items():
            skipped[platform] = f"failed: {exc}"
        return {"externalIds": external, "skipped": skipped, "dryRun": False, "published": True,
                "releaseUrls": urls}

    async def reply(self, text: str, in_reply_to: str) -> Dict[str, Any]:
        rail = self.rails.get("twitter")
        if rail is None:
            raise PublishError("X is not connected for posting", 503)
        return await rail.reply(text, in_reply_to)

    async def cancel(self, external_ids: Dict[str, str]) -> None:
        return None

    async def fetch_states(self, start: dt.datetime, end: dt.datetime) -> List[Dict[str, Any]]:
        return []


_publisher = None

DIRECT_ALIASES = {"linkedin": "linkedin", "x": "twitter", "twitter": "twitter"}


# ── Publishing channels switched on from the dashboard ─────────────────────────
# Settings → Social Agent → Publishing channels writes the direct rails to publish to.
# Once saved it overrides SOCIAL_PUBLISHER (which stays the default until then), so
# turning X on is a click, not a Railway variable + redeploy. Kept on the volume.

DIRECT_CHANNELS = ("linkedin", "twitter")
CHANNEL_NAMES = {"linkedin": "LinkedIn", "twitter": "X (Twitter)", "instagram": "Instagram", "facebook": "Facebook"}
_CHANNELS: Dict[str, Any] = {"enabled": None, "updatedAt": None, "by": None}  # enabled None = follow env


def _channels_file():
    from app.agents.jsonstate import JsonFile

    return JsonFile("SOCIAL_CHANNELS_STATE_PATH", "social-channels.json")


def restore_channels() -> None:
    data = _channels_file().load()
    enabled = data.get("enabled")
    _CHANNELS.update(enabled=[p for p in enabled if p in DIRECT_CHANNELS] if isinstance(enabled, list) else None,
                     updatedAt=data.get("updatedAt"), by=data.get("by"))
    reset_publisher()


def set_channels(enabled: Optional[List[str]], by: str = "") -> None:
    """Save the dashboard's channel choice; None hands control back to SOCIAL_PUBLISHER."""
    clean = None if enabled is None else [p for p in DIRECT_CHANNELS if p in enabled]
    _CHANNELS.update(enabled=clean, updatedAt=dt.datetime.now(dt.timezone.utc).isoformat(), by=by or None)
    _channels_file().save(dict(_CHANNELS))
    reset_publisher()


def channel_override() -> Optional[List[str]]:
    return _CHANNELS["enabled"]


def channel_readiness() -> Dict[str, Dict[str, Any]]:
    """Per direct channel: can it be switched on, as which account, and if not, why."""
    from app.agents import x_oauth

    li_author = os.getenv("LINKEDIN_AUTHOR_URN", "").strip() or os.getenv("LINKEDIN_PERSON_URN", "").strip()
    if not os.getenv("LINKEDIN_ACCESS_TOKEN", "").strip():
        li = {"ready": False, "account": None, "reason": "Add LINKEDIN_ACCESS_TOKEN on the backend (Settings → Connections)"}
    elif not li_author:
        li = {"ready": False, "account": None, "reason": "Set LINKEDIN_AUTHOR_URN (company page) or LINKEDIN_PERSON_URN"}
    else:
        li = {"ready": True, "reason": None,
              "account": "Company page" if ":organization:" in li_author else "Personal profile"}
    handle = x_oauth.TOKENS.get("username") or os.getenv("TWITTER_USERNAME", "").lstrip("@")
    if x_configured():
        xs = {"ready": True, "reason": None, "account": f"@{handle}" if handle else None}
    elif x_oauth.configured():
        xs = {"ready": False, "account": None, "reason": "Connect the X account first (Connect X account)"}
    else:
        xs = {"ready": False, "account": None,
              "reason": "Add X_CLIENT_ID / X_CLIENT_SECRET, then Connect X account (Settings → Connections)"}
    return {"linkedin": li, "twitter": xs}


def publisher_choice() -> List[str]:
    """Dashboard channel choice if saved, else SOCIAL_PUBLISHER parsed: ["postiz"], ["dryrun"],
    or direct platforms like ["linkedin", "twitter"]."""
    if _CHANNELS["enabled"] is not None:
        return list(_CHANNELS["enabled"]) or ["dryrun"]
    raw = os.getenv("SOCIAL_PUBLISHER", "").strip().lower()
    if raw in ("postiz", "dryrun", "dry-run"):
        return [raw.replace("-", "")]
    if raw == "direct":
        return ["linkedin", "twitter"]
    return [DIRECT_ALIASES[p.strip()] for p in raw.split(",") if p.strip() in DIRECT_ALIASES]


def get_publisher():
    """SOCIAL_PUBLISHER = linkedin | x | linkedin,x | direct | postiz | dryrun.

    direct = every direct rail that has credentials (LinkedIn token, connected X account).
    Unset: Postiz if POSTIZ_API_KEY is set, else dry run. Direct rails are opt-in
    on purpose: LINKEDIN_ACCESS_TOKEN / TWITTER_BEARER_TOKEN may exist only for
    reading, and approving a post must not start publishing for real without a
    deliberate switch.
    """
    global _publisher
    if _publisher is None:
        choice = publisher_choice()
        key = os.getenv("POSTIZ_API_KEY", "").strip()
        raw = os.getenv("SOCIAL_PUBLISHER", "").strip().lower()
        direct = [p for p in choice if p in ("linkedin", "twitter")]
        if direct:
            rails = []
            if "linkedin" in direct:
                li = build_linkedin_publisher()
                if li:
                    rails.append(li)
                else:
                    logger.warning("SOCIAL_PUBLISHER includes linkedin but LINKEDIN_ACCESS_TOKEN is empty")
            if "twitter" in direct:
                xp = build_x_publisher()
                if xp:
                    rails.append(xp)
                else:
                    logger.warning("SOCIAL_PUBLISHER includes x but no X account is connected (Settings → Connections)")
            if len(rails) == 1 and (raw != "direct" or _CHANNELS["enabled"] is not None):
                _publisher = rails[0]
            elif rails:
                _publisher = DirectPublisher(rails)
            else:
                _publisher = DryRunPublisher()
        elif key and choice in ([], ["postiz"]):
            _publisher = PostizPublisher(
                api_key=key,
                base_url=os.getenv("POSTIZ_API_URL", "https://api.postiz.com/public/v1"),
                pinned=_parse_pins(os.getenv("POSTIZ_CHANNELS", "")),
                shortlink=os.getenv("POSTIZ_SHORTLINK", "false").lower() == "true",
            )
        else:
            _publisher = DryRunPublisher()
    return _publisher


def reset_publisher() -> None:
    """Rebuild from env on next use (after Settings → Connections changes, and in tests)."""
    global _publisher
    _publisher = None


def set_publisher(publisher) -> None:
    """Tests swap in a PostizPublisher with a mock transport."""
    global _publisher
    _publisher = publisher
