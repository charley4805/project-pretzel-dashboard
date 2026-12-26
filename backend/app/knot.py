"""
Client for PretzelKnot's REST API (KNOT_API_URL).

Every call returns (data, reason): data is the parsed JSON on a 200, else None
with a short human-readable reason the dashboard shows in place of the panel.
Before this, a missing endpoint or an unset URL came back as a row of zeros
that looked like real data.

Failures are logged once per (path, reason) per process, so a page that polls
doesn't flood the logs but a broken integration still shows up in them.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Optional, Set, Tuple

import httpx

logger = logging.getLogger(__name__)
_logged: Set[Tuple[str, str]] = set()


def _headers() -> dict:
    secret = os.getenv("KNOT_ANALYTICS_SECRET", "")
    return {"X-Dashboard-Secret": secret} if secret else {}


def _fail(path: str, reason: str) -> Tuple[None, str]:
    if (path, reason) not in _logged:
        _logged.add((path, reason))
        logger.warning("PretzelKnot %s unavailable: %s", path, reason)
    return None, reason


async def knot_get(path: str, params: Optional[dict] = None, timeout: float = 5.0) -> Tuple[Optional[Any], str]:
    base = os.getenv("KNOT_API_URL", "").rstrip("/")
    if not base:
        return _fail(path, "PretzelKnot not connected (KNOT_API_URL is not set)")
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.get(f"{base}{path}", params=params, headers=_headers())
    except httpx.HTTPError as exc:
        return _fail(path, f"PretzelKnot unreachable ({type(exc).__name__})")
    if resp.status_code == 404:
        return _fail(path, f"PretzelKnot has no {path} endpoint yet")
    if resp.status_code in (401, 403):
        return _fail(path, "PretzelKnot refused the dashboard's credentials")
    if resp.status_code != 200:
        return _fail(path, f"PretzelKnot returned HTTP {resp.status_code}")
    try:
        return resp.json(), ""
    except ValueError:
        return _fail(path, "PretzelKnot returned a non-JSON response")


async def knot_post(path: str, body: dict, timeout: float = 20.0) -> Tuple[int, Any]:
    """POST to Knot. Returns (status, parsed JSON or {"error": reason}); 502 if it cannot be reached."""
    base = os.getenv("KNOT_API_URL", "").rstrip("/")
    if not base:
        return 503, {"error": "PretzelKnot not connected (KNOT_API_URL is not set)"}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(f"{base}{path}", json=body, headers=_headers())
    except httpx.HTTPError as exc:
        return 502, {"error": f"PretzelKnot unreachable ({type(exc).__name__}). Reload before deciding again."}
    try:
        return resp.status_code, resp.json()
    except ValueError:
        return resp.status_code, {"error": f"PretzelKnot returned HTTP {resp.status_code}"}
