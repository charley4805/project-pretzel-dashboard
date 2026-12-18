"""
Persist the knowledge vault (store.VAULT) across restarts.

The vault is what the support agent is allowed to tell customers, so an answer
someone confirmed must not vanish on the next redeploy.

Storage: one JSON file on the Railway volume, next to the agent settings:
    VAULT_PATH, or <dir of AGENT_CONFIG_PATH>/vault.json
With neither set (tests, local dev) the vault stays in memory only.

The file holds every article plus the ids of deleted seed questions, so a seed
someone removed doesn't come back. Seeds added in a later release (new ids)
are appended on load, and seed articles nobody has edited are refreshed when a
release ships newer drafts (store.SEED_REV).
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.agents import store

logger = logging.getLogger(__name__)

_lock = threading.Lock()
DELETED: List[str] = []


def _path() -> Optional[Path]:
    explicit = os.getenv("VAULT_PATH", "").strip()
    if explicit:
        return Path(explicit)
    cfg = os.getenv("AGENT_CONFIG_PATH", "").strip()
    return Path(cfg).parent / "vault.json" if cfg else None


def persistent() -> bool:
    return _path() is not None


def save() -> None:
    path = _path()
    if path is None:
        return
    with _lock:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": 1, "articles": store.VAULT, "deleted": DELETED}, default=str))
            tmp.replace(path)
        except OSError as exc:
            logger.error(f"Could not persist the knowledge vault to {path}: {exc}")


def _untouched(article: Dict[str, Any]) -> bool:
    """Nobody has edited this seed article: it still carries seedRev, or (files saved
    before seedRev existed) it has never been updated."""
    return "seedRev" in article or article.get("updatedAt") is None


def _refresh_seed(article: Dict[str, Any]) -> Dict[str, Any]:
    """Swap an untouched seed article for a newer seed draft. Edited articles are kept as they are."""
    seed = next((s for s in store.VAULT if s["id"] == article["id"]), None)
    if seed is None or not _untouched(article):
        return article
    if int(article.get("seedRev") or 0) >= int(seed.get("seedRev") or 0):
        return article
    return dict(seed)


def load() -> int:
    """Replace the seeded vault with the saved one. Returns the number of articles loaded."""
    path = _path()
    if path is None or not path.exists():
        return 0
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError) as exc:
        logger.warning(f"Ignoring unreadable vault at {path}: {exc}")
        return 0
    saved: List[Dict[str, Any]] = [a for a in raw.get("articles", []) if isinstance(a, dict) and a.get("id")]
    DELETED[:] = [str(i) for i in raw.get("deleted", [])]
    saved = [_refresh_seed(a) for a in saved]
    known = {a["id"] for a in saved}
    new_seeds = [a for a in store.VAULT if a["id"] not in known and a["id"] not in DELETED]
    store.VAULT[:] = saved + new_seeds
    logger.info(f"Loaded {len(saved)} vault articles from {path} (+{len(new_seeds)} new seed questions)")
    return len(saved)
