"""
Admin authentication for the dashboard API.

One admin account, configured by environment variables:

    ADMIN_EMAIL        login email
    ADMIN_PASSWORD     login password (store it as a Railway variable, never in git)
    AUTH_SECRET        random string used to sign sessions (e.g. `openssl rand -hex 32`).
                       Rotating it signs everyone out.
    SESSION_TTL_HOURS  optional, default 12
    AUTH_COOKIE_SECURE optional, default true. Set to false only for plain-http local dev.

Sessions are stateless HMAC-signed tokens carried in an HttpOnly, SameSite=Lax
cookie. The frontend reaches this API through a same-origin Next.js rewrite, so
the cookie is first-party. `Authorization: Bearer <token>` is also accepted, for
scripts. If any of the three required variables is missing, every protected
route returns 503: the API fails closed instead of running open.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Optional

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

COOKIE_NAME = "pp_session"
_MIN_SECRET_LEN = 32

# Brute-force protection: per client IP, at most N failures per window.
MAX_FAILURES = 5
FAILURE_WINDOW_S = 15 * 60


class _Settings:
    """Read on every request so a Railway variable change needs no code change (just the redeploy it triggers)."""

    @property
    def email(self) -> str:
        return os.getenv("ADMIN_EMAIL", "").strip().lower()

    @property
    def password(self) -> str:
        return os.getenv("ADMIN_PASSWORD", "")

    @property
    def secret(self) -> bytes:
        return os.getenv("AUTH_SECRET", "").encode()

    @property
    def ttl_s(self) -> int:
        try:
            return max(300, int(float(os.getenv("SESSION_TTL_HOURS", "12")) * 3600))
        except ValueError:
            return 12 * 3600

    @property
    def cookie_secure(self) -> bool:
        return os.getenv("AUTH_COOKIE_SECURE", "true").lower() not in {"0", "false", "no"}

    def problem(self) -> Optional[str]:
        missing = [n for n, v in (("ADMIN_EMAIL", self.email), ("ADMIN_PASSWORD", self.password),
                                  ("AUTH_SECRET", self.secret)) if not v]
        if missing:
            return f"Admin login is not configured on the server: set {', '.join(missing)}."
        if len(self.secret) < _MIN_SECRET_LEN:
            return f"AUTH_SECRET must be at least {_MIN_SECRET_LEN} characters."
        return None


settings = _Settings()


# ── Tokens ──────────────────────────────────────────────────

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def _sign(payload: str) -> str:
    return _b64(hmac.new(settings.secret, payload.encode(), hashlib.sha256).digest())


def issue_token(email: str, now: Optional[float] = None) -> tuple[str, int]:
    now = int(now or time.time())
    exp = now + settings.ttl_s
    payload = _b64(json.dumps({"sub": email, "iat": now, "exp": exp}, separators=(",", ":")).encode())
    return f"{payload}.{_sign(payload)}", exp


def verify_token(token: str) -> Optional[dict]:
    try:
        payload, sig = token.split(".", 1)
    except ValueError:
        return None
    if not hmac.compare_digest(sig, _sign(payload)):
        return None
    try:
        claims = json.loads(_unb64(payload))
    except (ValueError, json.JSONDecodeError):
        return None
    # A changed ADMIN_EMAIL invalidates sessions issued to the old one.
    if claims.get("exp", 0) < time.time() or claims.get("sub") != settings.email:
        return None
    return claims


# ── Rate limiting ───────────────────────────────────────────

_failures: Dict[str, Deque[float]] = defaultdict(deque)
_lock = threading.Lock()


def _client_ip(request: Request) -> str:
    # Railway and Vercel both put the real client first in X-Forwarded-For.
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or (request.client.host if request.client else "unknown")


def _recent_failures(ip: str) -> Deque[float]:
    q = _failures[ip]
    cutoff = time.time() - FAILURE_WINDOW_S
    while q and q[0] < cutoff:
        q.popleft()
    return q


def reset_rate_limits() -> None:
    with _lock:
        _failures.clear()


# ── Dependency ──────────────────────────────────────────────

def _token_from(request: Request) -> Optional[str]:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.cookies.get(COOKIE_NAME)


async def require_admin(request: Request) -> dict:
    """FastAPI dependency: attach to every router that must not be public."""
    if request.method == "OPTIONS":  # let CORS preflights through
        return {}
    problem = settings.problem()
    if problem:
        raise HTTPException(status_code=503, detail=problem)
    token = _token_from(request)
    claims = verify_token(token) if token else None
    if not claims:
        raise HTTPException(status_code=401, detail="Sign in required", headers={"WWW-Authenticate": "Bearer"})
    return claims


# ── Routes ──────────────────────────────────────────────────

router = APIRouter()


class LoginRequest(BaseModel):
    email: str = Field(..., max_length=320)
    password: str = Field(..., max_length=1024)


def _set_cookie(response: Response, token: str, max_age: int) -> None:
    response.set_cookie(
        COOKIE_NAME, token, max_age=max_age, httponly=True, secure=settings.cookie_secure,
        samesite="lax", path="/",
    )


@router.post("/login")
async def login(body: LoginRequest, request: Request, response: Response):
    problem = settings.problem()
    if problem:
        raise HTTPException(status_code=503, detail=problem)

    ip = _client_ip(request)
    with _lock:
        if len(_recent_failures(ip)) >= MAX_FAILURES:
            raise HTTPException(status_code=429, detail="Too many failed sign-ins. Try again in 15 minutes.")

    # Compare both fields in constant time and always do both, so timing reveals nothing.
    email_ok = hmac.compare_digest(body.email.strip().lower().encode(), settings.email.encode())
    password_ok = hmac.compare_digest(
        hashlib.sha256(body.password.encode()).digest(), hashlib.sha256(settings.password.encode()).digest()
    )
    if not (email_ok and password_ok):
        with _lock:
            _recent_failures(ip).append(time.time())
        raise HTTPException(status_code=401, detail="Incorrect email or password")

    with _lock:
        _failures.pop(ip, None)
    token, exp = issue_token(settings.email)
    _set_cookie(response, token, settings.ttl_s)
    return {"email": settings.email, "expiresAt": exp}


@router.post("/logout")
async def logout(response: Response):
    response.delete_cookie(COOKIE_NAME, path="/", secure=settings.cookie_secure, httponly=True, samesite="lax")
    return {"ok": True}


@router.get("/me")
async def me(request: Request):
    claims = await require_admin(request)
    return {"email": claims["sub"], "expiresAt": claims["exp"]}
