"""
Per-agent runtime configuration — what the Settings page edits.

Every field here is honored by runtime.py; nothing is decorative:
    enabled              → jobs for a paused agent return 409
    model / effort       → passed straight to the Claude call
    customInstructions   → appended to the agent's system prompt
    support.autoEscalation / escalationTriggers
    social.brandVoice / brandedHashtags / prohibitedWords
    leadgen.idealCustomerProfile / scoringWeights / qualifyThreshold / outreach (cold email)

Storage: in memory, optionally mirrored to a JSON file when AGENT_CONFIG_PATH
is set (point it at a mounted volume on Railway so settings survive deploys).
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Dict, List, Literal, Optional, Union

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

logger = logging.getLogger(__name__)

AgentKind = Literal["support", "social", "leadgen"]
AGENT_KINDS: List[str] = ["support", "social", "leadgen"]

# Models the dashboard offers. `server_fallback`: whether the API accepts
# `fallbacks: "default"` for refusals on this model (Haiku 5.5 does not).
MODELS: Dict[str, Dict[str, object]] = {
    "claude-opus-5-5": {"label": "Claude Opus 5.5", "description": "Best quality. Default.", "server_fallback": True},
    "claude-sonnet-5-5": {"label": "Claude Sonnet 5.5", "description": "Faster and cheaper; strong for drafting.", "server_fallback": True},
    "claude-haiku-5-5": {"label": "Claude Haiku 5.5", "description": "Fastest and cheapest; simple, high-volume tasks.", "server_fallback": False},
}
EFFORTS = ["low", "medium", "high"]

_ENV_MODEL = os.getenv("AGENT_MODEL", "claude-opus-5-5")
DEFAULT_MODEL = _ENV_MODEL if _ENV_MODEL in MODELS else "claude-opus-5-5"
_ENV_EFFORT = os.getenv("AGENT_EFFORT", "low")
DEFAULT_EFFORT = _ENV_EFFORT if _ENV_EFFORT in EFFORTS else "low"

DEFAULT_ICP = (
    "Residential renovation and construction. Primary: general contractors, remodelers and specialty "
    "trades (roughly 1-50 people) running several jobs at once, who lose time to scattered texts, "
    "change orders, documents and budgets, and want verified reviews on PretzelKnot to win work. "
    "Secondary: homeowners in the middle of a renovation. Pain: communication sprawl, lost change "
    "orders, slow payments, hiring without trustworthy reviews."
)
DEFAULT_BRAND_VOICE = (
    "Practical, confident, a little dry-witted; written for builders and operators, not marketers. "
    "Lead with something useful (a tip, a concrete situation from the job, a sharp observation)."
)
DEFAULT_AUTOPILOT_TOPICS = [
    "A trade runs late: pausing the activity with a recorded reason, and what its dependencies show next",
    "Change orders lost between email, text and paper: one record with notes, photos and an approval",
    "Getting paid by milestone: submit, approve, then pay, with the contract in the same place",
    "Kicking off a project: uploading the contract or scope of work to get a suggested task plan",
    "Who was on site and what got done: daily progress updates with check-in and check-out times",
]
DEFAULT_ESCALATION_TRIGGERS = [
    "Refunds, billing changes or disputes",
    "Account security or access lockouts",
    "Outages or API errors lasting more than 15 minutes",
    "Customer explicitly asks for a human",
    "Customer is very upset after two replies",
]


def _clean_list(values: List[str], max_items: int = 30, max_len: int = 200) -> List[str]:
    out: List[str] = []
    for v in values:
        v = str(v).strip()[:max_len]
        if v and v not in out:
            out.append(v)
    return out[:max_items]


class BaseAgentConfig(BaseModel):
    model_config = {"extra": "forbid"}

    enabled: bool = True
    model: str = DEFAULT_MODEL
    effort: Literal["low", "medium", "high"] = DEFAULT_EFFORT  # type: ignore[assignment]
    customInstructions: str = Field("", max_length=4000)

    @field_validator("model")
    @classmethod
    def _known_model(cls, v: str) -> str:
        if v not in MODELS:
            raise ValueError(f"model must be one of {list(MODELS)}")
        return v


class SupportConfig(BaseAgentConfig):
    kind: Literal["support"] = "support"
    autoEscalation: bool = True
    escalationTriggers: List[str] = Field(default_factory=lambda: list(DEFAULT_ESCALATION_TRIGGERS))

    @field_validator("escalationTriggers")
    @classmethod
    def _triggers(cls, v: List[str]) -> List[str]:
        return _clean_list(v)


class AutopilotConfig(BaseModel):
    """The marketing loop: draft on a cadence from a rotating topic list."""
    model_config = {"extra": "forbid"}

    enabled: bool = False
    postsPerWeek: int = Field(5, ge=1, le=42)
    platforms: List[str] = Field(default_factory=lambda: ["twitter", "linkedin"])
    # UTC hours posts are scheduled into; the next free slot is used.
    postingHoursUtc: List[int] = Field(default_factory=lambda: [14, 17, 21])
    topics: List[str] = Field(default_factory=lambda: list(DEFAULT_AUTOPILOT_TOPICS))

    @field_validator("platforms")
    @classmethod
    def _platforms(cls, v: List[str]) -> List[str]:
        allowed = {"twitter", "linkedin", "instagram", "facebook"}
        out = [p for p in _clean_list(v, 4, 20) if p in allowed]
        if not out:
            raise ValueError(f"platforms must include at least one of {sorted(allowed)}")
        return out

    @field_validator("postingHoursUtc")
    @classmethod
    def _hours(cls, v: List[int]) -> List[int]:
        out = sorted({int(h) for h in v if 0 <= int(h) <= 23})
        if not out:
            raise ValueError("postingHoursUtc needs at least one hour between 0 and 23")
        return out

    @field_validator("topics")
    @classmethod
    def _topics(cls, v: List[str]) -> List[str]:
        return _clean_list(v, 50, 500)


class SocialConfig(BaseAgentConfig):
    kind: Literal["social"] = "social"
    brandVoice: str = Field(DEFAULT_BRAND_VOICE, max_length=2000)
    brandedHashtags: List[str] = Field(default_factory=lambda: ["#ProjectPretzel"])
    prohibitedWords: List[str] = Field(default_factory=lambda: ["guarantee", "risk-free", "scam", "100%"])
    # approval: every post waits for a human click. auto: clean autopilot posts
    # are scheduled without review (flagged posts always wait).
    publishMode: Literal["approval", "auto"] = "approval"
    # Where posts should send people; the agent is told to include it when it fits.
    landingUrl: str = Field("https://projectpretzel.org", max_length=500)
    # Links to these hosts get utm_* params so signups are attributable per post.
    trackedDomains: List[str] = Field(default_factory=lambda: ["projectpretzel.org", "pretzelknot.com"])
    utmCampaign: str = Field("always-on", max_length=100, pattern=r"^[A-Za-z0-9_\-]*$")
    # X bills a post that contains a link about 13x a plain one ($0.20 vs $0.015), so
    # links (and bare domains X would auto-link) are kept out of the X variant.
    xNoLinks: bool = True
    autopilot: AutopilotConfig = Field(default_factory=AutopilotConfig)

    @field_validator("brandedHashtags")
    @classmethod
    def _hashtags(cls, v: List[str]) -> List[str]:
        return _clean_list([t if t.startswith("#") else f"#{t}" for t in (s.strip() for s in v) if t], 10, 50)

    @field_validator("prohibitedWords")
    @classmethod
    def _words(cls, v: List[str]) -> List[str]:
        return _clean_list(v, 100, 80)


class ScoringWeights(BaseModel):
    model_config = {"extra": "forbid"}
    problemFit: int = Field(30, ge=0, le=100)
    intentSignals: int = Field(30, ge=0, le=100)
    profileFit: int = Field(25, ge=0, le=100)
    accessibility: int = Field(15, ge=0, le=100)

    @model_validator(mode="after")
    def _non_zero(self) -> "ScoringWeights":
        if self.problemFit + self.intentSignals + self.profileFit + self.accessibility == 0:
            raise ValueError("at least one scoring weight must be above 0")
        return self

    def combine(self, parts: Dict[str, int]) -> int:
        w = self.model_dump()
        total = sum(w.values())
        return round(sum(parts.get(k, 0) * v for k, v in w.items()) / total)


class OutreachConfig(BaseModel):
    """Cold email sequences (sales_ops). Sending is off until a person turns it on.

    Deliverability, not politeness, sets these defaults: a fresh Google Workspace
    mailbox that jumps to hundreds of cold emails a day gets throttled or
    suspended, and the whole domain's mail (support included) lands in spam.
    """
    model_config = {"extra": "forbid"}

    enabled: bool = False                 # the sender loop drafts, sends and follows up
    sendMode: Literal["approval", "auto"] = "approval"
    dailyCap: int = Field(25, ge=1, le=200)
    sendHoursUtc: List[int] = Field(default_factory=lambda: list(range(14, 22)))  # ~9am-5pm US Eastern
    sendDays: List[int] = Field(default_factory=lambda: [0, 1, 2, 3, 4])           # Mon-Fri (0 = Monday)
    followUpDays: List[int] = Field(default_factory=lambda: [3, 5])                # gap before touch 2, 3
    autoDraft: bool = True                # draft first touches for qualified leads automatically
    autoScore: bool = True                # score newly imported leads automatically
    fromName: str = Field("Project Pretzel", max_length=100)
    signature: str = Field("", max_length=1000)
    # Required by CAN-SPAM in every commercial email; sending refuses without it.
    postalAddress: str = Field("", max_length=300)
    offer: str = Field("A free Lite Renovation workspace, or a 14-day trial of Pro for contractors.",
                       max_length=1000)
    # Cold email is low volume and every send spends domain reputation: draft it with more
    # thought than lead scoring (which uses the Lead Gen agent's own effort setting).
    draftEffort: Literal["low", "medium", "high"] = "high"
    researchLeads: bool = True            # read the lead's company website before the first email

    @field_validator("sendHoursUtc")
    @classmethod
    def _hours(cls, v: List[int]) -> List[int]:
        out = sorted({int(h) for h in v if 0 <= int(h) <= 23})
        if not out:
            raise ValueError("sendHoursUtc needs at least one hour between 0 and 23")
        return out

    @field_validator("sendDays")
    @classmethod
    def _days(cls, v: List[int]) -> List[int]:
        out = sorted({int(d) for d in v if 0 <= int(d) <= 6})
        if not out:
            raise ValueError("sendDays needs at least one day (0 = Monday)")
        return out

    @field_validator("followUpDays")
    @classmethod
    def _followups(cls, v: List[int]) -> List[int]:
        return [max(1, min(int(d), 30)) for d in v][:4]


class LeadgenConfig(BaseAgentConfig):
    kind: Literal["leadgen"] = "leadgen"
    effort: Literal["low", "medium", "high"] = "medium"
    idealCustomerProfile: str = Field(DEFAULT_ICP, max_length=3000)
    scoringWeights: ScoringWeights = Field(default_factory=ScoringWeights)
    qualifyThreshold: int = Field(70, ge=0, le=100)
    outreach: OutreachConfig = Field(default_factory=OutreachConfig)


AnyConfig = Union[SupportConfig, SocialConfig, LeadgenConfig]
_CLASSES = {"support": SupportConfig, "social": SocialConfig, "leadgen": LeadgenConfig}


class ConfigStore:
    def __init__(self, path: Optional[str]) -> None:
        self._path = Path(path) if path else None
        self._lock = threading.Lock()
        self._configs: Dict[str, AnyConfig] = {k: _CLASSES[k]() for k in AGENT_KINDS}
        self._load()

    def _load(self) -> None:
        if not self._path or not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text())
            for kind in AGENT_KINDS:
                if kind in raw:
                    self._configs[kind] = _CLASSES[kind](**{**raw[kind], "kind": kind})
            logger.info(f"Loaded agent config from {self._path}")
        except (OSError, ValueError, ValidationError) as exc:
            logger.warning(f"Ignoring unreadable agent config at {self._path}: {exc}")

    def _save(self) -> None:
        if not self._path:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps({k: c.model_dump() for k, c in self._configs.items()}, indent=2))
            tmp.replace(self._path)
        except OSError as exc:
            logger.error(f"Could not persist agent config to {self._path}: {exc}")

    @property
    def persistent(self) -> bool:
        return self._path is not None

    def get(self, kind: str) -> AnyConfig:
        return self._configs[kind]

    def all(self) -> Dict[str, AnyConfig]:
        return dict(self._configs)

    def build(self, kind: str, patch: Dict[str, object]) -> AnyConfig:
        """Validate `patch` merged onto the current config without saving (for tests/previews)."""
        current = self._configs[kind].model_dump()
        merged = {**current, **{k: v for k, v in patch.items() if k != "kind"}, "kind": kind}
        for nested in ("scoringWeights", "autopilot", "outreach"):
            if isinstance(patch.get(nested), dict) and isinstance(current.get(nested), dict):
                merged[nested] = {**current[nested], **patch[nested]}
        return _CLASSES[kind](**merged)

    def update(self, kind: str, patch: Dict[str, object]) -> AnyConfig:
        cfg = self.build(kind, patch)
        with self._lock:
            self._configs[kind] = cfg
            self._save()
        return cfg

    def reset(self, kind: str) -> AnyConfig:
        with self._lock:
            self._configs[kind] = _CLASSES[kind]()
            self._save()
        return self._configs[kind]


store = ConfigStore(os.getenv("AGENT_CONFIG_PATH"))
