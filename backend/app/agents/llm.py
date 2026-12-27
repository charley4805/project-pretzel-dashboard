"""
Thin async wrapper around the Claude API for the dashboard's agents.

Every agent action (support reply, lead scoring, outreach, social copy) goes
through `AgentLLM.generate()`, so model choice, effort, refusal handling and
error mapping live in exactly one place.

Configuration (env vars):
    ANTHROPIC_API_KEY   - required for live mode (or any credential the SDK
                          resolves: ANTHROPIC_AUTH_TOKEN, `ant auth login`)
    AGENT_MODEL         - default model ("claude-opus-5-5"); Settings can override per agent
    AGENT_EFFORT        - default effort ("low"); Settings can override per agent
    AGENT_ENABLE_LLM    - set to "false" to force template mode (tests/demos)
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

from app.agents import spend
from app.agents.config import DEFAULT_EFFORT, DEFAULT_MODEL, MODELS

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AgentRuntimeError(Exception):
    """Raised when the LLM call fails in a way the caller should surface."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class LLMResult:
    text: str
    model: str
    source: str  # "claude" | "template"
    usage: Dict[str, Any] = field(default_factory=dict)
    data: Optional[Dict[str, Any]] = None  # parsed JSON when a schema was requested
    run_id: str = ""  # joins this call to decisions and outcomes in the run log


class AgentLLM:
    def __init__(self) -> None:
        self.model = DEFAULT_MODEL
        self.default_effort = DEFAULT_EFFORT
        self._client = None
        self._init_error: Optional[str] = None

        if os.getenv("AGENT_ENABLE_LLM", "true").lower() == "false":
            self._init_error = "LLM disabled via AGENT_ENABLE_LLM=false"
            return

        has_credentials = any(
            os.getenv(k) for k in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE")
        ) or os.path.isdir(os.path.expanduser("~/.config/anthropic"))
        if not has_credentials:
            self._init_error = "No Anthropic credentials found (set ANTHROPIC_API_KEY)"
            return

        try:
            from anthropic import AsyncAnthropic

            self._client = AsyncAnthropic(timeout=90.0, max_retries=2)
        except Exception as exc:  # ImportError or credential resolution failure
            self._init_error = f"Anthropic SDK unavailable: {exc}"
            logger.warning(self._init_error)

    # ── status ─────────────────────────────────────────────
    @property
    def available(self) -> bool:
        return self._client is not None

    def status(self) -> Dict[str, Any]:
        return {
            "mode": "live" if self.available else "template",
            "model": self.model if self.available else None,
            "effort": self.default_effort,
            "reason": None if self.available else self._init_error,
        }

    # ── generation ─────────────────────────────────────────
    async def generate(
        self,
        *,
        system: str,
        prompt: str,
        max_tokens: int = 4000,
        model: Optional[str] = None,
        effort: Optional[str] = None,
        json_schema: Optional[Dict[str, Any]] = None,
        purpose: str = "unlabelled",
        essential: bool = False,  # may spend past the soft limit, up to the cap
    ) -> LLMResult:
        if not self.available:
            raise AgentRuntimeError(self._init_error or "LLM unavailable", status_code=503)

        import anthropic

        output_config: Dict[str, Any] = {"effort": effort or self.default_effort}
        if json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": json_schema}

        model = model or self.model
        extra: Dict[str, Any] = {}
        if MODELS.get(model, {}).get("server_fallback"):
            # On a policy decline the API re-runs the request on a fallback
            # model inside the same call instead of returning nothing.
            extra = {"betas": [FALLBACK_BETA], "fallbacks": "default"}

        chars = len(system) + len(prompt) + (len(json.dumps(json_schema)) if json_schema else 0)
        run_id = spend.reserve(purpose, spend.estimate(model, chars, max_tokens), essential)
        if run_id is None:
            raise AgentRuntimeError("The AI budget is used up for today or this month (UTC); this waits, or "
                                    "raise AGENT_DAILY_BUDGET_USD / AGENT_MONTHLY_BUDGET_USD", 429)
        started = time.monotonic()
        # Until we hear back, the call may have been billed: an unknown outcome is charged in full.
        bill: Dict[str, Any] = {"model": model, "status": "unknown", "cost": None, "usage": None}
        try:
            try:
                response = await self._client.beta.messages.create(
                    model=model,
                    max_tokens=max_tokens,
                    # The system prompt only changes when Settings or the company facts change
                    # (prompts.py), so it is cached: repeat calls pay ~10% for it. Prompts under the
                    # model's minimum cacheable length simply aren't cached; nothing breaks.
                    system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                    messages=[{"role": "user", "content": prompt}],
                    output_config=output_config,
                    **extra,
                )
            except anthropic.APIStatusError as exc:
                bill.update(status="api_error", cost=0.0)  # an error response is not billed
                if isinstance(exc, anthropic.AuthenticationError):
                    raise AgentRuntimeError(f"Anthropic auth failed: {exc.message}", 503) from exc
                if isinstance(exc, anthropic.RateLimitError):
                    raise AgentRuntimeError("Anthropic rate limit hit — retry shortly", 429) from exc
                if isinstance(exc, anthropic.BadRequestError):
                    raise AgentRuntimeError(f"Anthropic rejected the request: {exc.message}", 502) from exc
                raise AgentRuntimeError(f"Anthropic API error ({exc.status_code})", 502) from exc
            except anthropic.APIConnectionError as exc:
                raise AgentRuntimeError("Could not reach the Anthropic API", 504) from exc

            bill.update(model=response.model, usage=response.usage, status="ok",
                        cost=spend.cost_of(response.usage, response.model))

            if response.stop_reason == "refusal":
                bill["status"] = "refusal"
                raise AgentRuntimeError("The model declined this request", 422)

            text = "".join(b.text for b in response.content if b.type == "text").strip()
            if response.stop_reason == "max_tokens" and json_schema is not None:
                bill["status"] = "truncated"
                raise AgentRuntimeError("Model output was truncated", 502)

            data = None
            if json_schema is not None:
                try:
                    data = json.loads(text)
                except json.JSONDecodeError as exc:
                    bill["status"] = "invalid_json"
                    raise AgentRuntimeError("Model returned invalid JSON", 502) from exc

            usage = {
                "input_tokens": getattr(response.usage, "input_tokens", None),
                "output_tokens": getattr(response.usage, "output_tokens", None),
                "cache_read_input_tokens": getattr(response.usage, "cache_read_input_tokens", None),
                "cache_creation_input_tokens": getattr(response.usage, "cache_creation_input_tokens", None),
            }
            return LLMResult(text=text, model=response.model, source="claude", usage=usage, data=data,
                             run_id=run_id)
        finally:
            spend.settle(run_id, purpose, ms=int((time.monotonic() - started) * 1000), **bill)

_llm: Optional[AgentLLM] = None


def get_llm() -> AgentLLM:
    global _llm
    if _llm is None:
        _llm = AgentLLM()
    return _llm
