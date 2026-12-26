"""
Who may ask the expert, and as which audience.

    EXPERT_KEY_PUBLIC     agents whose output can reach customers: public sources only
    EXPERT_KEY_INTERNAL   the team's own agents: may ask as public or internal
    EXPERT_RATE_PER_MINUTE  default 30 per key
    EXPERT_DAILY_LIMIT      default 500 per key (each call costs model tokens)

A key is at least 32 characters (`openssl rand -hex 32`); shorter ones are ignored.
The audience is limited by the key, so a prompt-injected public agent cannot talk its
way into internal documents. Limits are per process.
"""
from __future__ import annotations

import hmac
import os
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Optional

from fastapi import HTTPException, Request

from app import auth

MIN_KEY_LEN = 32
_hits: Dict[str, Deque[float]] = defaultdict(deque)
_lock = threading.Lock()


def _limit(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def keys() -> Dict[str, str]:
    found = {level: os.getenv(f"EXPERT_KEY_{level.upper()}", "").strip() for level in ("internal", "public")}
    return {level: key for level, key in found.items() if len(key) >= MIN_KEY_LEN}


def level_for_key(request: Request) -> Optional[str]:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return None
    token = header[7:].strip().encode()
    for level, key in keys().items():
        if hmac.compare_digest(token, key.encode()):
            return level
    return None


async def require_caller(request: Request) -> str:
    """"public" or "internal": the widest audience this caller may use. A signed-in admin is internal."""
    level = level_for_key(request)
    if level:
        return level
    await auth.require_admin(request)
    return "internal"


def resolve_audience(level: str, wanted: Optional[str]) -> str:
    """Public unless asked otherwise; only an internal caller may ask for internal."""
    audience = wanted or "public"
    if audience == "internal" and level != "internal":
        raise HTTPException(status_code=403, detail="This key may only ask as the public audience")
    return audience


def spend(level: str) -> None:
    now = time.time()
    with _lock:
        q = _hits[level]
        while q and q[0] < now - 86_400:
            q.popleft()
        if len(q) >= _limit("EXPERT_DAILY_LIMIT", 500):
            raise HTTPException(status_code=429, detail="Daily limit for the product expert reached")
        if sum(1 for t in q if t > now - 60) >= _limit("EXPERT_RATE_PER_MINUTE", 30):
            raise HTTPException(status_code=429, detail="Too many questions; retry in a minute")
        q.append(now)


def reset_limits() -> None:
    with _lock:
        _hits.clear()
