"""
What the agents cost, and the daily and monthly caps on it (roadmap stage 1: measure).

    AgentLLM.generate() ──▶ reserve(worst case) ──▶ Claude ──▶ settle(real tokens)
                               │ over budget                       │
                               └─ BudgetExceeded (429)             └─ one line in agent-runs.jsonl

    person approves/rejects ─┐
    email or post goes out ──┴─▶ event() ──▶ agent-runs.jsonl   (joined to the call by runId)

    AGENT_MONTHLY_BUDGET_USD cap per UTC calendar month (default 30; "off" removes it; 0 blocks every call)
    AGENT_DAILY_BUDGET_USD   cap per UTC day, so one bad day cannot use up the month (default 1; same values)
    AGENT_BUDGET_SOFT        share of either cap at which non-essential work stops (default 0.8)
    SPEND_STATE_PATH         totals per day (default: next to AGENT_CONFIG_PATH)
    AGENT_RUNS_PATH          run log (default: next to AGENT_CONFIG_PATH)

A call must fit under both caps. Essential work (answering customers, reading prospects' replies) may
use the whole of each; everything
else stops at the soft limit, so marketing cannot spend the money support needs. One replica is
assumed, like the rest of the JSON state. Costs are estimates from list prices: the Anthropic
Console is the bill. OpenAI embeddings are not counted.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
import uuid
from typing import Any, Dict, List, Optional

from app.agents.jsonstate import JsonFile

logger = logging.getLogger(__name__)

# USD per million tokens: input, output, cache read, 5-minute cache write.
# https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-27)
PRICES = {
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.50),
    "claude-haiku-5-5": (0.10, 0.50, 0.01, 0.125),
}
HAIKU_LONG_PROMPT = 100_000          # above this many prompt tokens Haiku 5.5 costs five times more
UNKNOWN_PRICE = (4.0, 20.0, 0.20, 5.0)   # a model we don't know is priced as the dearest one we do
DEFAULT_BUDGET_USD = 30.0
DEFAULT_DAILY_BUDGET_USD = 1.0
KEEP_DAYS = 90
MAX_LOG_BYTES = 20_000_000           # then rotated once to .1

_totals = JsonFile("SPEND_STATE_PATH", "spend-state.json")
_log = JsonFile("AGENT_RUNS_PATH", "agent-runs.jsonl")
_lock = threading.RLock()
_days: Optional[Dict[str, Dict[str, Any]]] = None
_reserved: Dict[str, float] = {}     # in-flight calls, so concurrent calls cannot overshoot together


def reset() -> None:
    """Forget in-memory state (tests)."""
    global _days
    with _lock:
        _days = None
        _reserved.clear()


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _today() -> str:
    return _now().date().isoformat()


def _limit(name: str, default: float) -> Optional[float]:
    raw = os.getenv(name, "").strip().lower()
    if raw in ("off", "none", "unlimited"):
        return None
    try:
        value = float(raw) if raw else default
    except ValueError:
        logger.error("%s=%r is not a number; using %s", name, raw, default)
        return default
    return max(value, 0.0) if value == value else default   # NaN would disable the cap


def budget() -> Optional[float]:
    return _limit("AGENT_MONTHLY_BUDGET_USD", DEFAULT_BUDGET_USD)


def daily_budget() -> Optional[float]:
    return _limit("AGENT_DAILY_BUDGET_USD", DEFAULT_DAILY_BUDGET_USD)


def soft_share() -> float:
    try:
        value = float(os.getenv("AGENT_BUDGET_SOFT", "0.8"))
    except ValueError:
        return 0.8
    return value if 0 < value <= 1 else 0.8


def price(model: str, input_tokens: int = 0, output_tokens: int = 0,
          cache_read: int = 0, cache_write: int = 0) -> float:
    rates = next((p for name, p in PRICES.items() if (model or "").startswith(name)), UNKNOWN_PRICE)
    if (model or "").startswith("claude-haiku-5-5") and input_tokens + cache_read + cache_write > HAIKU_LONG_PROMPT:
        rates = tuple(r * 5 for r in rates)
    in_rate, out_rate, read_rate, write_rate = rates
    return (input_tokens * in_rate + output_tokens * out_rate
            + cache_read * read_rate + cache_write * write_rate) / 1_000_000


def estimate(model: str, chars_in: int, max_tokens: int) -> float:
    """Upper bound for one call: ~3 characters a token, all of it written to cache, full output."""
    return price(model, output_tokens=max_tokens, cache_write=chars_in // 3 + 1)


def tokens(usage: Any) -> Dict[str, int]:
    get = usage.get if isinstance(usage, dict) else lambda k: getattr(usage, k, None)
    return {"input_tokens": int(get("input_tokens") or 0), "output_tokens": int(get("output_tokens") or 0),
            "cache_read": int(get("cache_read_input_tokens") or 0),
            "cache_write": int(get("cache_creation_input_tokens") or 0)}


def cost_of(usage: Any, model: str) -> float:
    """Real cost of a response. With a server-side fallback every attempt is billed, so add them up."""
    attempts = getattr(usage, "iterations", None) or [usage]
    total = 0.0
    for a in attempts:
        used = getattr(a, "model", None) or model
        total += price(str(used), **tokens(a))
    return total


def _load() -> Dict[str, Dict[str, Any]]:
    global _days
    if _days is None:
        _days = _totals.load().get("days") or {}
    return _days


def _day(date: str) -> Dict[str, Any]:
    days = _load()
    if date not in days:
        days[date] = {"costUsd": 0.0, "calls": 0, "blocked": 0, "byPurpose": {}}
        for old in sorted(days)[:-KEEP_DAYS]:
            del days[old]
    return days[date]


def spent_today() -> float:
    with _lock:
        return float((_load().get(_today()) or {}).get("costUsd") or 0.0)


def spent_this_month() -> float:
    month = _today()[:7]
    with _lock:
        return sum(float(v.get("costUsd") or 0.0) for d, v in _load().items() if d.startswith(month))


def _append(line: Dict[str, Any]) -> None:
    path = _log.path()
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            path.replace(path.with_name(path.name + ".1"))
        with path.open("a") as f:
            f.write(json.dumps(line, default=str) + "\n")
    except OSError as exc:
        logger.error("Could not write the run log at %s: %s", path, exc)


def event(kind: str, **fields: Any) -> None:
    """A decision or an outcome for something an agent wrote. Never raises: it must not stop a send."""
    try:
        with _lock:
            _append({"at": _now().isoformat(), "kind": kind, **fields})
    except Exception:  # noqa: BLE001
        logger.exception("could not record %s", kind)


def reserve(purpose: str, amount: float, essential: bool) -> Optional[str]:
    """Hold `amount` against both caps. Returns a run id, or None when the call must not happen."""
    with _lock:
        share, pending = 1.0 if essential else soft_share(), sum(_reserved.values()) + amount
        for period, cap, spent in (("month", budget(), spent_this_month()), ("day", daily_budget(), spent_today())):
            if cap is not None and spent + pending > cap * share:
                _day(_today())["blocked"] += 1
                _save()
                event("call", purpose=purpose, status="blocked", limit=period, costUsd=0.0)
                return None
        run_id = f"run-{uuid.uuid4().hex[:12]}"
        _reserved[run_id] = amount
        return run_id


def settle(run_id: str, purpose: str, model: str, status: str, cost: Optional[float] = None,
           usage: Any = None, ms: int = 0) -> None:
    """Replace a reservation with what the call cost. cost=None means unknown: charge the reservation."""
    with _lock:
        held = _reserved.pop(run_id, 0.0)
        cost = held if cost is None else cost
        day = _day(_today())
        day["costUsd"] = round(day["costUsd"] + cost, 6)
        day["calls"] += 1
        by = day["byPurpose"].setdefault(purpose, {"costUsd": 0.0, "calls": 0})
        by["costUsd"], by["calls"] = round(by["costUsd"] + cost, 6), by["calls"] + 1
        _save()
        event("call", runId=run_id, purpose=purpose, model=model, status=status, costUsd=round(cost, 6),
              ms=ms, **(tokens(usage) if usage is not None else {}))


def _save() -> None:
    _totals.save({"days": _load()})


def _state(spent: float, cap: Optional[float]) -> str:
    if cap is None:
        return "off"
    return "stopped" if spent >= cap else "essential_only" if spent >= cap * soft_share() else "ok"


def report(days: int = 14) -> Dict[str, Any]:
    with _lock:
        cap, spent = budget(), spent_this_month()
        day_cap, day_spent = daily_budget(), spent_today()
        today = _load().get(_today()) or {}
        month_state, day_state = _state(spent, cap), _state(day_spent, day_cap)
        rank = ("off", "ok", "essential_only", "stopped")
        state = max(month_state, day_state, key=rank.index)
        history: List[Dict[str, Any]] = [{"date": d, **v} for d, v in sorted(_load().items(), reverse=True)[:days]]
        return {"date": _today(), "month": _today()[:7], "spentUsd": round(spent, 4),
                "spentTodayUsd": round(day_spent, 4), "budgetUsd": cap, "dailyBudgetUsd": day_cap,
                "softLimitUsd": None if cap is None else round(cap * soft_share(), 4), "state": state,
                "monthState": month_state, "dayState": day_state,
                "blockedToday": today.get("blocked", 0), "persistent": _totals.persistent(), "days": history}
