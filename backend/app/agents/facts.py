"""
The company fact sheet: the only product facts the writing agents may state.

    Settings → Company facts (a person edits it)
         │
         ├─▶ every system prompt (social, cold email, X replies, support)  "use only these"
         ├─▶ the quality review: numbers and claims are checked against it
         └─▶ bannedClaims: phrases that hold a draft for a person whenever they appear

Before this existed every agent got a three-line company blurb and a brand voice that
asked for "a number the reader can verify", with no numbers to verify. That pushes a
model toward plausible-sounding statistics. The sheet gives it real ones, and the
rules say: no number that isn't on the sheet, the brief or the lead record.

Stored as JSON beside the other agent state (FACTS_STATE_PATH, or AGENT_CONFIG_PATH's
folder). Empty until someone fills it in; until then the AGENT_COMPANY_CONTEXT blurb
is used, exactly as before.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from app.agents import store
from app.agents.jsonstate import JsonFile

logger = logging.getLogger(__name__)

_file = JsonFile("FACTS_STATE_PATH", "company-facts.json")

DEFAULT_OVERVIEW = os.getenv(
    "AGENT_COMPANY_CONTEXT",
    "Project Pretzel builds two products: Pretzel.io, a project management platform for "
    "real-world construction workflows (per-project messaging, role-based permissions, an "
    "AI assistant and a document RAG engine), and PretzelKnot, a contractor network with "
    "contractor profiles, billing and reviews.",
)


def _clean(values: List[str], max_items: int, max_len: int) -> List[str]:
    out: List[str] = []
    for v in values:
        v = " ".join(str(v).split())[:max_len]
        if v and v not in out:
            out.append(v)
    return out[:max_items]


class FactSheet(BaseModel):
    model_config = {"extra": "forbid"}

    overview: str = Field("", max_length=2000)
    facts: List[str] = Field(default_factory=list)          # features, limits, integrations, how it works
    pricing: str = Field("", max_length=1500)
    proofPoints: List[str] = Field(default_factory=list)    # numbers and results you can stand behind
    bannedClaims: List[str] = Field(default_factory=list)   # things never to say ("SOC 2 certified", "#1")

    @field_validator("facts", "proofPoints")
    @classmethod
    def _lists(cls, v: List[str]) -> List[str]:
        return _clean(v, 60, 400)

    @field_validator("bannedClaims")
    @classmethod
    def _banned(cls, v: List[str]) -> List[str]:
        return _clean(v, 60, 120)


STATE: Dict[str, Any] = {"sheet": FactSheet(), "version": 0, "updatedAt": None, "updatedBy": None}


def sheet() -> FactSheet:
    return STATE["sheet"]


def is_set() -> bool:
    s = sheet()
    return bool(s.overview.strip() or s.facts or s.pricing.strip() or s.proofPoints)


def overview() -> str:
    return sheet().overview.strip() or DEFAULT_OVERVIEW


def render() -> str:
    """The block every system prompt carries. Stable between edits, so it caches."""
    s = sheet()
    parts = [overview()]
    if s.facts:
        parts.append("Confirmed product facts (the only product claims you may make):\n"
                     + "\n".join(f"- {f}" for f in s.facts))
    if s.pricing.strip():
        parts.append(f"Pricing: {s.pricing.strip()}")
    if s.proofPoints:
        parts.append("Proof points you may cite as written:\n" + "\n".join(f"- {p}" for p in s.proofPoints))
    if s.bannedClaims:
        parts.append("Never claim or imply: " + "; ".join(s.bannedClaims) + ".")
    return "\n\n".join(parts)


def sources() -> List[str]:
    """Text a figure in a draft may come from (the review's invented-number check)."""
    s = sheet()
    return [overview(), *s.facts, s.pricing, *s.proofPoints]


def banned_hits(text: str) -> List[str]:
    lowered = " ".join(text.lower().split())
    return [c for c in sheet().bannedClaims if c.lower() in lowered]


def payload() -> Dict[str, Any]:
    return {**sheet().model_dump(), "version": STATE["version"], "updatedAt": STATE["updatedAt"],
            "updatedBy": STATE["updatedBy"], "defaultOverview": DEFAULT_OVERVIEW, "isSet": is_set(),
            "persistent": _file.persistent()}


def update(patch: Dict[str, Any], by: str) -> Dict[str, Any]:
    merged = {**sheet().model_dump(), **{k: v for k, v in patch.items() if k in FactSheet.model_fields}}
    STATE.update(sheet=FactSheet(**merged), version=int(STATE["version"]) + 1,
                 updatedAt=store.now().isoformat(), updatedBy=by)
    persist()
    store.log_activity("or-1", "Company facts updated", f"v{STATE['version']} by {by}", None, "sky")
    return payload()


def persist() -> None:
    _file.save({"sheet": sheet().model_dump(), "sheetVersion": STATE["version"],
                "updatedAt": STATE["updatedAt"], "updatedBy": STATE["updatedBy"]})


def restore() -> bool:
    raw = _file.load()
    if not isinstance(raw, dict) or not isinstance(raw.get("sheet"), dict):
        return False
    try:
        STATE.update(sheet=FactSheet(**raw["sheet"]), version=int(raw.get("sheetVersion") or 0),
                     updatedAt=raw.get("updatedAt"), updatedBy=raw.get("updatedBy"))
        return True
    except Exception as exc:  # noqa: BLE001 - a bad file must not stop the app; the default blurb still works
        logger.warning("ignoring unreadable company facts: %s", exc)
        return False


def reset() -> None:
    STATE.update(sheet=FactSheet(), version=0, updatedAt=None, updatedBy=None)


def version() -> Optional[int]:
    return STATE["version"] or None
