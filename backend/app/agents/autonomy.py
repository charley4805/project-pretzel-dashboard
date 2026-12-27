"""
Earned autonomy: record what people do with each draft, and say when a channel is ready for auto.

    agent drafts ──▶ original text kept on the record
    a person approves ──▶ humanDecision: approved_unchanged | approved_edited (+ editRatio)
    a person rejects ──▶ humanDecision: rejected

readiness() turns the last TRUST_WINDOW_DAYS of decisions into a per-channel verdict. A
channel is "ready" for auto when people approved at least TRUST_MIN_DECISIONS drafts, at
least TRUST_MIN_UNCHANGED of them unedited, and rejected at most TRUST_MAX_REJECTED. It only
recommends: switching to auto stays a person's call in Settings. When the quality review ran
in shadow mode, gateAgreement shows how often its verdict matched the person's.

kill_switch() is the way back: every channel to approval mode, agent-approved emails back to
draft, cold email sending paused, agent-scheduled posts cancelled, orchestrator auto-apply off.
"""
from __future__ import annotations

import datetime as dt
import difflib
import logging
import os
from typing import Any, Dict, List, Optional

from app.agents import spend, store

logger = logging.getLogger(__name__)

# Approvals by these names are the agents' own, not a human decision.
AGENT_APPROVERS = {"Autopilot", "Orchestrator", "Sales Outreach Agent"}

# Statuses in which an item is still the agent's draft, so a person's action on it is a verdict on the text.
JUDGEABLE = {"draft", "needs_review", "approved", "drafted", "new"}


def _env_num(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def policy() -> Dict[str, float]:
    return {"windowDays": int(_env_num("TRUST_WINDOW_DAYS", 14)),
            "minDecisions": int(_env_num("TRUST_MIN_DECISIONS", 50)),
            "minUnchanged": _env_num("TRUST_MIN_UNCHANGED", 0.9),
            "maxRejected": _env_num("TRUST_MAX_REJECTED", 0.05)}


def _norm(text: str) -> str:
    return " ".join((text or "").split())


def record(item: Dict[str, Any], original: Optional[str], final: Optional[str], *, outcome: str, by: str) -> None:
    """Store a person's decision on a draft. `outcome` is "approved" or "rejected".

    Callers record only judgements of the draft itself: retrying or clearing a failed send is an
    infrastructure problem, not a verdict on the writing, and isn't recorded. The first judgement
    stands, except that rejecting something already approved (it never went out) overrides it.
    """
    if by in AGENT_APPROVERS:
        return
    previous = (item.get("humanDecision") or {}).get("outcome")
    if previous and not (outcome == "rejected" and previous != "rejected"):
        return
    decision: Dict[str, Any] = {"by": by, "at": store.now().isoformat()}
    if outcome == "rejected":
        decision["outcome"] = "rejected"
    else:
        a, b = _norm(original or ""), _norm(final or "")
        if original is None:  # drafted before edits were recorded: can't tell, so don't count it
            return
        decision["outcome"] = "approved_unchanged" if a == b else "approved_edited"
        decision["editRatio"] = round(1 - difflib.SequenceMatcher(None, a, b).ratio(), 3)
    item["humanDecision"] = decision
    spend.event("decision", itemId=item.get("id"), runId=item.get("runId"), outcome=decision["outcome"],
                editRatio=decision.get("editRatio"), by=by)


def post_text(variants: Optional[Dict[str, str]]) -> Optional[str]:
    if variants is None:
        return None
    return "\n\n".join(f"[{p}] {v}" for p, v in sorted(variants.items()))


def email_text(subject: Optional[str], body: Optional[str]) -> Optional[str]:
    if subject is None and body is None:
        return None
    return f"{subject or ''}\n\n{body or ''}"


# ════════════════════════════════════════════════════════════
# READINESS
# ════════════════════════════════════════════════════════════

def _ts(value: Any) -> Optional[dt.datetime]:
    if not value:
        return None
    try:
        t = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _stats(items: List[Dict[str, Any]], since: dt.datetime) -> Dict[str, Any]:
    decided = [i for i in items if (d := i.get("humanDecision")) and (_ts(d.get("at")) or since) >= since]
    n = len(decided)
    by = {k: sum(1 for i in decided if i["humanDecision"]["outcome"] == k)
          for k in ("approved_unchanged", "approved_edited", "rejected")}
    edits = [i["humanDecision"].get("editRatio", 0) for i in decided if i["humanDecision"]["outcome"] != "rejected"]
    # Shadow-mode agreement: the reviewer passed what the person sent unedited, or held what they changed.
    judged = [i for i in decided if ((i.get("review") or {}).get("critic") is not None)]
    agree = sum(1 for i in judged
                if bool(i["review"]["passed"]) == (i["humanDecision"]["outcome"] == "approved_unchanged"))
    return {"decisions": n, "approvedUnchanged": by["approved_unchanged"], "approvedEdited": by["approved_edited"],
            "rejected": by["rejected"],
            "unchangedRate": round(by["approved_unchanged"] / n, 3) if n else None,
            "rejectedRate": round(by["rejected"] / n, 3) if n else None,
            "avgEditRatio": round(sum(edits) / len(edits), 3) if edits else None,
            "gateAgreement": {"judged": len(judged), "rate": round(agree / len(judged), 3) if judged else None}}


def _verdict(s: Dict[str, Any], p: Dict[str, float], mode: str, label: str, can_auto: bool) -> Dict[str, Any]:
    if not can_auto:
        return {**s, "mode": mode, "ready": False,
                "recommendation": f"{label} stays with a person: replies in public carry too much platform risk."}
    if mode == "auto":
        return {**s, "mode": mode, "ready": True, "recommendation": f"{label} already runs in auto mode."}
    missing = []
    if s["decisions"] < p["minDecisions"]:
        missing.append(f"{p['minDecisions'] - s['decisions']} more approvals")
    if s["unchangedRate"] is not None and s["unchangedRate"] < p["minUnchanged"]:
        missing.append(f"unedited rate {s['unchangedRate']:.0%} (needs {p['minUnchanged']:.0%})")
    if s["rejectedRate"] is not None and s["rejectedRate"] > p["maxRejected"]:
        missing.append(f"reject rate {s['rejectedRate']:.0%} (max {p['maxRejected']:.0%})")
    ready = not missing
    rec = (f"Ready: {s['approvedUnchanged']} of {s['decisions']} drafts went out unedited in "
           f"{p['windowDays']} days. Consider auto mode; the quality review still holds anything doubtful."
           if ready else f"Not yet: {'; '.join(missing)}.")
    return {**s, "mode": mode, "ready": ready, "recommendation": rec}


def readiness(at: Optional[dt.datetime] = None) -> Dict[str, Any]:
    from app.agents import sales_ops
    from app.agents.config import store as config_store

    p = policy()
    since = (at or store.now()) - dt.timedelta(days=p["windowDays"])
    social = config_store.get("social")
    outreach = config_store.get("leadgen").outreach
    first = [m for m in sales_ops.MESSAGES if int(m.get("touch") or 1) == 1]
    follow = [m for m in sales_ops.MESSAGES if int(m.get("touch") or 1) > 1]
    channels = {
        "social": _verdict(_stats(store.POSTS, since), p, social.publishMode, "Social posts", True),
        "outreach_first": _verdict(_stats(first, since), p, outreach.sendMode, "First cold emails", True),
        "outreach_followup": _verdict(_stats(follow, since), p, outreach.sendMode, "Follow-up emails", True),
        "engagement": _verdict(_stats(store.ENGAGEMENT, since), p, "approval", "X replies", False),
    }
    return {"policy": p, "channels": channels}


# ════════════════════════════════════════════════════════════
# KILL SWITCH
# ════════════════════════════════════════════════════════════

async def kill_switch(by: str) -> Dict[str, Any]:
    """Put a person back in front of everything that goes out. Safe to press twice."""
    from app.agents import deliverability, orchestrator, sales_ops, social_ops
    from app.agents.config import store as config_store
    from app.agents.llm import AgentRuntimeError

    done: Dict[str, Any] = {"by": by, "at": store.now().isoformat(), "errors": []}
    config_store.update("social", {"publishMode": "approval"})
    config_store.update("leadgen", {"outreach": {"sendMode": "approval"}})
    goal = orchestrator.STATE.get("goal")
    if goal and goal.get("autoApply"):
        goal["autoApply"] = False
        orchestrator.save()
    done["modes"] = "social and cold email set to approval; orchestrator auto-apply off"

    back = 0
    for m in sales_ops.MESSAGES:
        if m["status"] == "approved" and m.get("approvedBy") in AGENT_APPROVERS:
            m.update(status="draft", error=f"Returned to draft by the kill switch ({by})")
            back += 1
    done["emailsReturnedToDraft"] = back
    deliverability.trip(f"Kill switch pressed by {by}", by)
    sales_ops.persist()

    cancelled = 0
    for post in list(store.POSTS):
        if post.get("status") == "scheduled" and post.get("approvedBy") in AGENT_APPROVERS:
            try:
                await social_ops.cancel_post(post["id"])
                # Back in the queue for a person, not lost.
                post.update(status="draft", externalIds=None, scheduledFor=None, approvedBy=None,
                            error=f"Unscheduled by the kill switch ({by})")
                cancelled += 1
            except (AgentRuntimeError, Exception) as exc:  # noqa: BLE001 - keep going: stop as much as we can
                done["errors"].append(f"{post['id']}: {str(exc)[:160]}")
    social_ops.persist()
    done["postsUnscheduled"] = cancelled
    store.log_activity(orchestrator.AGENT_ID, "Kill switch", f"{by}: all channels back to approval", "Stopped", "red")
    from app.agents import notify

    await notify.alert("kill-switch", "Kill switch pressed",
                       f"{by} put every channel back to approval mode. {back} email(s) returned to draft, "
                       f"{cancelled} scheduled post(s) pulled, cold email paused until reset."
                       + (f" STILL SCHEDULED (cancel by hand): {'; '.join(done['errors'])}" if done["errors"] else ""),
                       severity="critical", force=True)
    return done
