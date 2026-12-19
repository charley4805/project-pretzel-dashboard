"""
X (Twitter) OAuth 2.0 user context: Authorization Code with PKCE.

X stopped offering OAuth 1.0a access tokens to apps created on or after
1 Dec 2026, so the dashboard connects the posting account the OAuth 2.0 way:

  Settings → Connections → "Connect X account"
    → GET  /api/admin/agents/x/oauth/start      (admin) returns the x.com authorize URL
    → x.com: the account owner approves tweet.read tweet.write users.read offline.access
    → GET  /api/hooks/x/oauth/callback?code&state (public; `state` is the secret)
    → tokens saved to x-oauth-state.json on the volume

Access tokens live ~2 hours. Every refresh returns a NEW refresh token and the old
one stops working, so the newest pair is written to disk before it is used: an env
var could never hold it. Losing the file means reconnecting once, nothing worse.

Env:
  X_CLIENT_ID / X_CLIENT_SECRET   OAuth 2.0 Client ID and Secret (Keys and tokens tab,
                                  shown after User authentication settings are saved)
  X_OAUTH_STATE_PATH              optional; defaults next to AGENT_CONFIG_PATH
  PUBLIC_API_URL                  base of the callback URL (else https://$RAILWAY_PUBLIC_DOMAIN)
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import secrets
import time
import urllib.parse
from typing import Any, Dict, Optional

import httpx

from app.agents.jsonstate import JsonFile
from app.agents.llm import AgentRuntimeError

logger = logging.getLogger(__name__)

AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
TOKEN_URL = "https://api.x.com/2/oauth2/token"
ME_URL = "https://api.x.com/2/users/me"
SCOPES = "tweet.read tweet.write users.read offline.access"
CALLBACK_PATH = "/api/hooks/x/oauth/callback"
PENDING_TTL = 600  # seconds an authorize link stays valid
REFRESH_MARGIN = 300  # refresh when the access token has less than this left

_file = JsonFile("X_OAUTH_STATE_PATH", "x-oauth-state.json")
TOKENS: Dict[str, Any] = {}          # accessToken, refreshToken, expiresAt (epoch), scope, username, userId, connectedAt
_PENDING: Dict[str, Dict[str, Any]] = {}  # state -> {verifier, createdAt}
_lock: Optional[asyncio.Lock] = None
_transport: Optional[httpx.AsyncBaseTransport] = None  # tests inject a mock transport
LAST_ERROR: Dict[str, Optional[str]] = {"error": None}


def client_id() -> str:
    return os.getenv("X_CLIENT_ID", "").strip()


def client_secret() -> str:
    return os.getenv("X_CLIENT_SECRET", "").strip()


def configured() -> bool:
    """The app's OAuth 2.0 client is set, so the account can be connected."""
    return bool(client_id())


def connected() -> bool:
    return configured() and bool(TOKENS.get("refreshToken") or TOKENS.get("accessToken"))


def callback_url() -> Optional[str]:
    explicit = os.getenv("PUBLIC_API_URL", "").strip().rstrip("/")
    domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip()
    base = explicit or (f"https://{domain}" if domain else "")
    return f"{base}{CALLBACK_PATH}" if base else None


def restore() -> None:
    TOKENS.clear()
    data = _file.load()
    TOKENS.update({k: v for k, v in data.items() if k != "version"})


def _persist() -> None:
    _file.save(dict(TOKENS))


def status() -> Dict[str, Any]:
    return {
        "configured": configured(),
        "connected": connected(),
        "username": TOKENS.get("username"),
        "connectedAt": TOKENS.get("connectedAt"),
        "scope": TOKENS.get("scope"),
        "callbackUrl": callback_url(),
        "persistent": _file.persistent(),
        "lastError": LAST_ERROR["error"],
    }


def _basic_auth() -> Optional[str]:
    if not client_secret():
        return None  # public client: client_id in the body, PKCE only
    raw = f"{urllib.parse.quote(client_id(), safe='')}:{urllib.parse.quote(client_secret(), safe='')}"
    return "Basic " + base64.b64encode(raw.encode()).decode()


def start() -> str:
    """A one-time x.com authorize URL (PKCE S256). Raises if the client or callback isn't set."""
    if not configured():
        raise AgentRuntimeError("Set X_CLIENT_ID (and X_CLIENT_SECRET) on the backend first", 503)
    redirect = callback_url()
    if not redirect:
        raise AgentRuntimeError("Set PUBLIC_API_URL so X knows where to send you back", 503)
    now = time.time()
    for k in [k for k, v in _PENDING.items() if now - v["createdAt"] > PENDING_TTL]:
        _PENDING.pop(k, None)
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)[:128]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    _PENDING[state] = {"verifier": verifier, "createdAt": now}
    query = {
        "response_type": "code", "client_id": client_id(), "redirect_uri": redirect, "scope": SCOPES,
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    }
    return f"{AUTHORIZE_URL}?{urllib.parse.urlencode(query, quote_via=urllib.parse.quote)}"


async def _token_request(form: Dict[str, str]) -> Dict[str, Any]:
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    auth = _basic_auth()
    if auth:
        headers["Authorization"] = auth
    else:
        form = {**form, "client_id": client_id()}
    try:
        async with httpx.AsyncClient(timeout=20, transport=_transport) as client:
            resp = await client.post(TOKEN_URL, data=form, headers=headers)
    except httpx.HTTPError as exc:
        raise AgentRuntimeError(f"Could not reach X: {exc.__class__.__name__}", 502) from exc
    if resp.status_code >= 400:
        detail = resp.text[:300]
        err = AgentRuntimeError(f"X token endpoint {resp.status_code}: {detail}", 502)
        err.upstream_status = resp.status_code  # lets callers branch on the code, not on message text
        raise err
    return resp.json()


def _store(tok: Dict[str, Any]) -> None:
    if not tok.get("access_token"):
        raise AgentRuntimeError("X returned no access token", 502)
    TOKENS["accessToken"] = tok["access_token"]
    if tok.get("refresh_token"):
        TOKENS["refreshToken"] = tok["refresh_token"]  # rotated: the old one is now dead
    TOKENS["expiresAt"] = time.time() + float(tok.get("expires_in") or 7200)
    if tok.get("scope"):
        TOKENS["scope"] = tok["scope"]
    _persist()


async def callback(code: str, state: str) -> Dict[str, Any]:
    pending = _PENDING.pop(state, None)
    if not pending or time.time() - pending["createdAt"] > PENDING_TTL:
        raise AgentRuntimeError("This link expired or was already used. Start again from Settings → Connections.", 400)
    tok = await _token_request({
        "grant_type": "authorization_code", "code": code, "redirect_uri": callback_url() or "",
        "code_verifier": pending["verifier"],
    })
    if not tok.get("access_token"):
        # Check before touching the stored connection: a bad response must not wipe a working one.
        raise AgentRuntimeError("X returned no access token", 502)
    TOKENS.clear()
    _store(tok)
    TOKENS["connectedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    try:
        async with httpx.AsyncClient(timeout=15, transport=_transport) as client:
            me = await client.get(ME_URL, headers={"Authorization": f"Bearer {TOKENS['accessToken']}"})
        data = (me.json() or {}).get("data") or {} if me.status_code < 400 else {}
        TOKENS["username"], TOKENS["userId"] = data.get("username"), data.get("id")
    except (httpx.HTTPError, ValueError):
        pass  # posting works without it; the post URL just uses /i/web
    _persist()
    LAST_ERROR["error"] = None
    _reset_publisher()
    return status()


async def access_token() -> str:
    """A valid user access token, refreshing (and saving the rotated pair) when it is about to expire."""
    global _lock
    if not connected():
        raise AgentRuntimeError("X account isn't connected: Settings → Connections → Connect X account", 503)
    if TOKENS.get("accessToken") and time.time() < float(TOKENS.get("expiresAt") or 0) - REFRESH_MARGIN:
        return TOKENS["accessToken"]
    _lock = _lock or asyncio.Lock()
    async with _lock:
        if TOKENS.get("accessToken") and time.time() < float(TOKENS.get("expiresAt") or 0) - REFRESH_MARGIN:
            return TOKENS["accessToken"]  # another caller refreshed while we waited
        if not TOKENS.get("refreshToken"):
            raise AgentRuntimeError("X access expired and there is no refresh token: reconnect the X account", 401)
        try:
            tok = await _token_request({"grant_type": "refresh_token", "refresh_token": TOKENS["refreshToken"]})
        except AgentRuntimeError as exc:
            LAST_ERROR["error"] = f"Refreshing X access failed ({exc}). Reconnect the X account."
            if getattr(exc, "upstream_status", None) in (400, 401):
                # X rejected the refresh token (a real 400/401, not a 5xx whose body happens to
                # contain those digits): it never works again, so drop it and ask to reconnect.
                TOKENS.pop("refreshToken", None)
                TOKENS.pop("accessToken", None)
                _persist()
            raise AgentRuntimeError(LAST_ERROR["error"] or str(exc), 401) from exc
        _store(tok)
        LAST_ERROR["error"] = None
        return TOKENS["accessToken"]


def disconnect() -> Dict[str, Any]:
    TOKENS.clear()
    _persist()
    _reset_publisher()
    return status()


def _reset_publisher() -> None:
    from app.agents.publisher import reset_publisher

    reset_publisher()
