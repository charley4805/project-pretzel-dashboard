"""
Mailbox health for cold email, and the breaker that stops sending when it slips.

    7-day window: sends (sentByDay) · bounces · opt-outs (reply or unsubscribe link)
         │
         ├─ bounce rate > DELIVERABILITY_MAX_BOUNCE (3%)  ─┐
         └─ opt-out rate > DELIVERABILITY_MAX_OPTOUT (2%) ─┴─▶ breaker trips: sending stops,
                                                                an alert goes out, and it stays
                                                                stopped until a person resets it

Health also gates the orchestrator: the daily cap only goes up while the mailbox is
healthy with enough recent sends to judge (DELIVERABILITY_MIN_SENDS, 20), never just
because the goal is behind. Gmail doesn't report spam complaints, so the bounce and
opt-out rates are the early warning; keep thresholds conservative.

State (the breaker) lives in sales_ops.STATE, on the volume with the rest of sales.
"""
from __future__ import annotations

import datetime as dt
import os
from typing import Any, Dict, Optional

from app.agents import store

WINDOW_DAYS = 7
OPT_OUT_REASONS = {"asked to stop", "unsubscribe link"}


def _float_env(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def thresholds() -> Dict[str, float]:
    return {"maxBounceRate": _float_env("DELIVERABILITY_MAX_BOUNCE", 0.03),
            "maxOptOutRate": _float_env("DELIVERABILITY_MAX_OPTOUT", 0.02),
            "minSends": int(_float_env("DELIVERABILITY_MIN_SENDS", 20)),
            # Under minSends a rate means little, but this many bounces is a bad list whatever the volume.
            "maxBouncesSmallSample": int(_float_env("DELIVERABILITY_MAX_BOUNCES_SMALL", 3))}


def _ts(value: Any) -> Optional[dt.datetime]:
    if not value:
        return None
    try:
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def health(at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    from app.agents import sales_ops

    at = at or store.now()
    # The same calendar window for sends (counted per day) and bounces/opt-outs: today and the 6 days before.
    first_day = at.date() - dt.timedelta(days=WINDOW_DAYS - 1)
    start = dt.datetime.combine(first_day, dt.time.min, tzinfo=dt.timezone.utc)
    sent = sum(int(n) for day, n in sales_ops.STATE.get("sentByDay", {}).items() if day >= first_day.isoformat())
    bounces = opt_outs = 0
    for entry in sales_ops.SUPPRESSED.values():
        when = _ts(entry.get("at"))
        if when is None or when < start:
            continue
        if entry.get("reason") == "bounced":
            bounces += 1
        elif entry.get("reason") in OPT_OUT_REASONS:
            opt_outs += 1
    replies = sum(1 for l in store.LEADS.values() if (t := _ts(l.get("repliedAt"))) and t >= start)
    t = thresholds()
    bounce_rate = bounces / sent if sent else None
    opt_out_rate = opt_outs / sent if sent else None
    breaker = sales_ops.STATE.get("breaker")
    if breaker:
        status = "tripped"
    elif sent < t["minSends"]:
        status = "insufficient_data"
    elif bounce_rate > t["maxBounceRate"] / 2 or opt_out_rate > t["maxOptOutRate"] / 2:
        status = "warning"  # past half the limit: hold the cap, keep sending
    else:
        status = "ok"
    return {"windowDays": WINDOW_DAYS, "sent": sent, "bounces": bounces, "optOuts": opt_outs, "replies": replies,
            "bounceRate": None if bounce_rate is None else round(bounce_rate, 4),
            "optOutRate": None if opt_out_rate is None else round(opt_out_rate, 4),
            "replyRate": round(replies / sent, 4) if sent else None,
            "status": status, "breaker": breaker, "thresholds": t}


def evaluate(at: Optional[dt.datetime] = None) -> Optional[Dict[str, Any]]:
    """Trip the breaker if the mailbox is unhealthy. Returns the breaker only when it trips now."""
    from app.agents import sales_ops

    h = health(at)
    if h["breaker"]:
        return None
    reasons = []
    if h["sent"] < h["thresholds"]["minSends"]:
        if h["bounces"] < h["thresholds"]["maxBouncesSmallSample"]:
            return None
        reasons.append(f"{h['bounces']} bounces from {h['sent']} sends in {WINDOW_DAYS} days: the list has bad addresses")
    elif h["bounceRate"] > h["thresholds"]["maxBounceRate"]:
        reasons.append(f"bounce rate {h['bounceRate']:.1%} over {WINDOW_DAYS} days "
                       f"(limit {h['thresholds']['maxBounceRate']:.0%}): the list has bad addresses")
    if h["sent"] >= h["thresholds"]["minSends"] and h["optOutRate"] > h["thresholds"]["maxOptOutRate"]:
        reasons.append(f"opt-out rate {h['optOutRate']:.1%} over {WINDOW_DAYS} days "
                       f"(limit {h['thresholds']['maxOptOutRate']:.0%}): the targeting or the copy is off")
    if not reasons:
        return None
    breaker = {"trippedAt": (at or store.now()).isoformat(), "reason": "; ".join(reasons), "by": "deliverability",
               "metrics": {k: h[k] for k in ("sent", "bounces", "optOuts", "bounceRate", "optOutRate")}}
    sales_ops.STATE["breaker"] = breaker
    store.log_activity(store.ROUTING["lead_outreach"], "Sending paused", breaker["reason"][:120], "Breaker", "red")
    sales_ops.persist()
    return breaker


def trip(reason: str, by: str) -> Dict[str, Any]:
    """Stop sending by hand (the kill switch uses this)."""
    from app.agents import sales_ops

    existing = sales_ops.STATE.get("breaker")
    if existing:  # keep the mailbox check's reason, metrics and time; just add this one
        breaker = {**existing, "reason": f"{existing.get('reason')}; {reason}"}
    else:
        breaker = {"trippedAt": store.now().isoformat(), "reason": reason, "by": by, "metrics": None}
    sales_ops.STATE["breaker"] = breaker
    store.log_activity(store.ROUTING["lead_outreach"], "Sending paused", reason[:120], "Paused", "red")
    sales_ops.persist()
    return breaker


def reset(by: str) -> Dict[str, Any]:
    from app.agents import sales_ops

    old = sales_ops.STATE.get("breaker")
    sales_ops.STATE["breaker"] = None
    if old:
        store.log_activity(store.ROUTING["lead_outreach"], "Sending resumed", f"Breaker reset by {by}", "Resumed",
                           "emerald")
    sales_ops.persist()
    return health()


def cap_raise_blocker(at: Optional[dt.datetime] = None) -> Optional[str]:
    """Why the daily cold-email cap must not go up right now, or None when it may."""
    h = health(at)
    if h["status"] == "tripped":
        return f"sending is paused: {h['breaker']['reason']}"
    if h["status"] == "insufficient_data":
        return (f"only {h['sent']} sends in the last {WINDOW_DAYS} days; mailbox health needs "
                f"{h['thresholds']['minSends']} to judge")
    if h["status"] == "warning":
        return (f"bounce {h['bounceRate']:.1%} / opt-out {h['optOutRate']:.1%} are past half their limits; "
                "hold volume until they settle")
    return None
