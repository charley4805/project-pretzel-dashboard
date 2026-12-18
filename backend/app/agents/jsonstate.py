"""
Small JSON files on the Railway volume, for state that must survive redeploys.

Same rules as social_state / orchestrator: one file per concern, next to the agent
settings (dir of AGENT_CONFIG_PATH) unless its own env var names a path, atomic
writes (temp file + rename), and in-memory only when neither is set (tests, dev).

    campaigns = JsonFile("CAMPAIGNS_STATE_PATH", "campaigns-state.json")
    data = campaigns.load()          # {} when there is no file yet
    campaigns.save({"campaigns": [...]})
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


class JsonFile:
    def __init__(self, env_var: str, filename: str) -> None:
        self.env_var = env_var
        self.filename = filename
        self._lock = threading.Lock()

    def path(self) -> Optional[Path]:
        explicit = os.getenv(self.env_var, "").strip()
        if explicit:
            return Path(explicit)
        cfg = os.getenv("AGENT_CONFIG_PATH", "").strip()
        return Path(cfg).parent / self.filename if cfg else None

    def persistent(self) -> bool:
        return self.path() is not None

    def load(self) -> Dict[str, Any]:
        path = self.path()
        if path is None or not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text())
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError) as exc:
            logger.warning("Ignoring unreadable state at %s: %s", path, exc)
            return {}

    def save(self, payload: Dict[str, Any]) -> None:
        path = self.path()
        if path is None:
            return
        with self._lock:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"version": 1, **payload}, default=str))
                tmp.replace(path)
            except OSError as exc:
                logger.error("Could not persist state to %s: %s", path, exc)
