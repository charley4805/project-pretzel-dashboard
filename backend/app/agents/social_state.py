"""
Persist the social queue (store.POSTS) and the autopilot's state across restarts.

Without this, every redeploy wiped drafts awaiting approval, the record of what
was scheduled in Postiz (so cancel/sync broke), and the autopilot's topic
rotation and weekly quota count. The autopilot would then draft again, paying
for Claude calls a second time.

Storage is one JSON file on the Railway volume, next to the agent settings:
    SOCIAL_STATE_PATH, or <dir of AGENT_CONFIG_PATH>/social-state.json
With neither set (tests, local dev), state stays in memory only.

Writes are atomic (temp file + rename) and happen only when something changes,
which is a handful of times a day, so there is no need for a database here.
"""
from __future__ import annotations

import itertools
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from app.agents import store

logger = logging.getLogger(__name__)

MAX_POSTS = 500  # keep the file small; old published/cancelled posts age out first
_lock = threading.Lock()
_ID_RE = re.compile(r"-(\d+)$")


def _path() -> Optional[Path]:
    explicit = os.getenv("SOCIAL_STATE_PATH", "").strip()
    if explicit:
        return Path(explicit)
    cfg = os.getenv("AGENT_CONFIG_PATH", "").strip()
    if cfg:
        return Path(cfg).parent / "social-state.json"
    return None


def persistent() -> bool:
    return _path() is not None


def _trim(posts: list) -> list:
    if len(posts) <= MAX_POSTS:
        return posts
    live = [p for p in posts if p.get("status") in ("draft", "needs_review", "failed", "scheduled")]
    done = [p for p in posts if p not in live]
    return live + done[: max(0, MAX_POSTS - len(live))]


def save(autopilot_state: Dict[str, Any]) -> None:
    path = _path()
    if path is None:
        return
    with _lock:
        store.POSTS[:] = _trim(store.POSTS)
        payload = {
            "version": 1,
            "posts": store.POSTS,
            "autopilot": {k: v for k, v in autopilot_state.items() if k != "loop"},
        }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, default=str))
            tmp.replace(path)
        except OSError as exc:
            logger.error(f"Could not persist social state to {path}: {exc}")


def load(autopilot_state: Dict[str, Any]) -> int:
    """Restore posts + autopilot state. Returns the number of posts loaded."""
    path = _path()
    if path is None or not path.exists():
        return 0
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        logger.warning(f"Ignoring unreadable social state at {path}: {exc}")
        return 0

    posts = [p for p in raw.get("posts", []) if isinstance(p, dict) and p.get("id")]
    known = {p["id"] for p in store.POSTS}
    store.POSTS.extend(p for p in posts if p["id"] not in known)
    for key in ("topicIndex", "topicPosts", "hookIndex", "lastRunAt", "lastResult"):
        if key in raw.get("autopilot", {}):
            autopilot_state[key] = raw["autopilot"][key]

    # store.new_id() counts from 1 per process; move it past every restored id
    # so a new post can never reuse the id of an old one (UTM links carry it).
    highest = max((int(m.group(1)) for p in store.POSTS if (m := _ID_RE.search(str(p["id"])))), default=0)
    store._ids = itertools.count(highest + 1)
    logger.info(f"Loaded {len(posts)} social posts from {path}")
    return len(posts)
