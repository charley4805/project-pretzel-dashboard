"""
Admin API authentication.

Every /api/admin/* route requires a service token. The browser never holds it:

    browser ──(Google sign-in session cookie)──▶ Next.js /api/backend/* proxy
            ──(Authorization: Bearer ADMIN_API_TOKEN, X-Admin-Email)──▶ FastAPI

The proxy is the only caller that knows the token, and it only forwards requests
from signed-in, allow-listed admins. It passes who that admin is in X-Admin-Email,
which we trust *only* because the token checked out; it's used for audit fields
such as "approved by".

Env:
    ADMIN_API_TOKEN       required. Long random string shared with the dashboard frontend.
                          Unset = every admin route answers 503 (fail closed).
    ADMIN_AUTH_DISABLED   "true" to skip the check. Local development only; refused
                          when ENVIRONMENT/RAILWAY_ENVIRONMENT_NAME says production.
"""
from __future__ import annotations

import hmac
import logging
import os
import re

from fastapi import HTTPException, Request

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")


def _is_production() -> bool:
    env = (os.getenv("ENVIRONMENT") or os.getenv("RAILWAY_ENVIRONMENT_NAME") or "").lower()
    return env in ("production", "prod")


def auth_disabled() -> bool:
    if os.getenv("ADMIN_AUTH_DISABLED", "").lower() != "true":
        return False
    if _is_production():
        logger.error("ADMIN_AUTH_DISABLED=true ignored in production")
        return False
    return True


def _check_token(header: str) -> bool:
    expected = os.getenv("ADMIN_API_TOKEN", "")
    if not expected:
        raise HTTPException(status_code=503, detail="Admin API auth is not configured (ADMIN_API_TOKEN is unset)")
    if len(expected) < 32:
        raise HTTPException(status_code=503, detail="ADMIN_API_TOKEN is too short; use at least 32 random characters")
    scheme, _, supplied = header.partition(" ")
    if scheme.lower() != "bearer" or not supplied:
        return False
    return hmac.compare_digest(supplied.strip().encode(), expected.encode())


async def require_admin(request: Request) -> str:
    """FastAPI dependency for every admin router. Returns the acting admin's email."""
    if auth_disabled():
        request.state.admin_email = "dev@localhost"
        return request.state.admin_email
    if not _check_token(request.headers.get("authorization", "")):
        raise HTTPException(status_code=401, detail="Missing or invalid admin token",
                            headers={"WWW-Authenticate": "Bearer"})
    email = request.headers.get("x-admin-email", "").strip().lower()
    request.state.admin_email = email if _EMAIL_RE.match(email) else "service"
    return request.state.admin_email


def admin_email(request: Request) -> str:
    return getattr(request.state, "admin_email", "unknown")
