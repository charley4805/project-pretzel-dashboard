"""
Post campaigns: a named push with a goal, dates, platforms and a list of angles.
The social agent writes a batch of drafts for a campaign on request (or the
orchestrator asks for one), and every post it writes carries the campaign id, so
its links are tagged utm_campaign=<id> and its visits/signups roll up here.

Stats are computed from real records only: posts in store.POSTS with this
campaignId, and attribution rows from analytics_events. Nothing is typed in.
Persisted to campaigns-state.json next to the agent settings.
"""
from __future__ import annotations

import datetime as dt
import re
import uuid
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator

from app.agents import store
from app.agents.jsonstate import JsonFile
from app.agents.llm import AgentRuntimeError

_file = JsonFile("CAMPAIGNS_STATE_PATH", "campaigns-state.json")
STATUSES = ("draft", "active", "paused", "completed")
PLATFORMS = {"twitter", "linkedin", "instagram", "facebook"}
_SLUG = re.compile(r"[^a-z0-9]+")


class CampaignIn(BaseModel):
    model_config = {"extra": "forbid"}

    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field("", max_length=2000)
    goal: str = Field("", max_length=500)           # e.g. "40 contractor signups"
    audience: str = Field("", max_length=500)       # e.g. "GCs running 3+ residential jobs"
    status: str = Field("draft", pattern="^(draft|active|paused|completed)$")
    platforms: List[str] = Field(default_factory=lambda: ["linkedin", "twitter"])
    startDate: Optional[str] = None                 # YYYY-MM-DD
    endDate: Optional[str] = None
    angles: List[str] = Field(default_factory=list)  # post topics the agent rotates through
    landingUrl: str = Field("", max_length=500)
    postsPerWeek: int = Field(3, ge=1, le=21)

    @field_validator("platforms")
    @classmethod
    def _platforms(cls, v: List[str]) -> List[str]:
        out = [p for p in dict.fromkeys(x.strip().lower() for x in v) if p in PLATFORMS]
        if not out:
            raise ValueError(f"platforms must include at least one of {sorted(PLATFORMS)}")
        return out

    @field_validator("angles")
    @classmethod
    def _angles(cls, v: List[str]) -> List[str]:
        return [a.strip()[:500] for a in v if a and a.strip()][:30]

    @field_validator("startDate", "endDate")
    @classmethod
    def _date(cls, v: Optional[str]) -> Optional[str]:
        if v in (None, ""):
            return None
        dt.date.fromisoformat(v)
        return v


def persist() -> None:
    _file.save({"campaigns": store.CAMPAIGNS})


def restore() -> None:
    known = {c["id"] for c in store.CAMPAIGNS}
    store.CAMPAIGNS.extend(c for c in _file.load().get("campaigns", [])
                           if isinstance(c, dict) and c.get("id") not in known)


def _new_id(name: str) -> str:
    slug = _SLUG.sub("-", name.lower()).strip("-")[:40] or "campaign"
    return f"{slug}-{uuid.uuid4().hex[:4]}"  # also the utm_campaign value, so keep it readable


def get(campaign_id: str) -> Dict[str, Any]:
    c = next((c for c in store.CAMPAIGNS if c["id"] == campaign_id), None)
    if c is None:
        raise KeyError(campaign_id)
    return c


def create(data: CampaignIn) -> Dict[str, Any]:
    c = {"id": _new_id(data.name), **data.model_dump(), "angleIndex": 0,
         "createdAt": store.now().isoformat(), "updatedAt": store.now().isoformat()}
    store.CAMPAIGNS.insert(0, c)
    store.log_activity(store.ROUTING["social_post"], "Created campaign", c["name"], "Campaign", "violet")
    persist()
    return c


def update(campaign_id: str, patch: Dict[str, Any]) -> Dict[str, Any]:
    c = get(campaign_id)
    current = {k: c.get(k) for k in CampaignIn.model_fields}
    merged = CampaignIn(**{**current, **{k: v for k, v in patch.items() if k in CampaignIn.model_fields}})
    c.update(merged.model_dump(), updatedAt=store.now().isoformat())
    persist()
    return c


def delete(campaign_id: str) -> None:
    c = get(campaign_id)
    store.CAMPAIGNS.remove(c)
    persist()


def stats(c: Dict[str, Any], attribution: Optional[Dict[str, Dict[str, int]]] = None) -> Dict[str, Any]:
    posts = [p for p in store.POSTS if p.get("campaignId") == c["id"]]
    by = lambda *s: sum(1 for p in posts if p.get("status") in s)  # noqa: E731
    att = (attribution or {}).get(c["id"], {})
    return {**c, "posts": len(posts), "published": by("published"), "scheduled": by("scheduled", "publishing"),
            "awaitingApproval": by("draft", "needs_review"), "failed": by("failed"),
            "visits": att.get("visits"), "signups": att.get("signups")}


async def attribution(days: int = 90) -> Optional[Dict[str, Dict[str, int]]]:
    """Visits and signups per utm_campaign; None when the analytics DB isn't reachable."""
    try:
        from sqlalchemy import text as sa_text

        from app.models.database import AsyncSessionLocal

        async with AsyncSessionLocal() as db:
            rows = (await db.execute(sa_text("""
                SELECT metadata->>'utm_campaign' AS campaign,
                       COUNT(DISTINCT session_id) AS visits,
                       COUNT(*) FILTER (WHERE event_name IN ('signup', 'sign_up', 'user_signed_up')) AS signups
                FROM analytics_events
                WHERE metadata->>'utm_medium' = 'social'
                  AND created_at >= now() - make_interval(days => :days)
                GROUP BY 1
            """), {"days": days})).fetchall()
    except Exception:
        return None
    return {r.campaign: {"visits": int(r.visits), "signups": int(r.signups)} for r in rows if r.campaign}


async def generate(campaign_id: str, count: int = 3, post_type: Optional[str] = None,
                   origin: str = "campaign") -> List[Dict[str, Any]]:
    """Have the social agent draft `count` posts for the campaign, rotating its angles."""
    from app.agents import runtime

    c = get(campaign_id)
    if c.get("status") == "completed":
        raise AgentRuntimeError("Campaign is completed; reopen it to write more posts", 409)
    count = max(1, min(count, 10))
    angles = c.get("angles") or [c.get("description") or c["name"]]
    types = ["educational", "engagement", "educational", "promotional"]
    out = []
    for _ in range(count):
        idx = c.get("angleIndex", 0)
        angle = angles[idx % len(angles)]
        c["angleIndex"] = idx + 1
        brief = "\n".join(x for x in (
            f"Angle: {angle}",
            f"Campaign goal: {c['goal']}" if c.get("goal") else "",
            f"Audience: {c['audience']}" if c.get("audience") else "",
            f"Point readers to: {c['landingUrl']}" if c.get("landingUrl") else "",
        ) if x)
        hook = None
        if origin == "autopilot":  # the autopilot rotates opening styles across all its posts
            from app.agents.social_ops import next_hook
            hook = next_hook()
        post = await runtime.generate_post(brief, list(c["platforms"]), post_type or types[idx % len(types)],
                                           c["id"], origin=origin, hook=hook)
        out.append(post)
    persist()
    return out
