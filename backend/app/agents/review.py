"""
Quality gate: what an agent must pass before anything goes out without a person reading it.

    draft ──▶ rules (always, free) ──▶ Claude reviewer (auto mode, or every draft in shadow mode)
                 │                         │
                 └──── any failure ────────┴──▶ held in the approval queue, with the reasons

Rules are the floor: empty or placeholder text, over-long variants, prohibited words,
figures that appear nowhere in what the writer was given, a post that repeats a recent
one, a cold email that names nothing about the lead or repeats an earlier touch.

The reviewer is a second Claude call with a rubric (claims supported, specific, on-voice,
one clear ask). It runs on REVIEW_MODEL (default Sonnet) so the judge isn't the same
model as the writer, and it fails closed: if it can't run, the draft waits for a person.

    QUALITY_REVIEW_ALL=true   shadow mode: also run the reviewer on every draft in
                              approval mode, so its verdicts can be compared with yours
                              (see autonomy.readiness → gateAgreement) before you rely on it.
    REVIEW_MODEL              model for the reviewer (default claude-sonnet-5-5)
    REVIEW_MIN_SCORE          reviewer score needed to pass (default 75)
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import re
from typing import Any, Dict, Iterable, List, Optional

from app.agents import capabilities, store
from app.agents.llm import AgentRuntimeError, get_llm

logger = logging.getLogger(__name__)

REVIEW_MODEL = os.getenv("REVIEW_MODEL", "claude-sonnet-5-5")
DUPLICATE_THRESHOLD = 0.4   # word-trigram Jaccard: above this, two posts say the same thing
FOLLOWUP_REPEAT_THRESHOLD = 0.5
DUPLICATE_LOOKBACK_DAYS = 60

PLACEHOLDER_RE = re.compile(r"\[(name|first ?name|company|your name|link|url|insert[^\]]*)\]|\{\{?\s*\w+\s*\}?\}|"
                            r"\bTODO\b|lorem ipsum|<insert", re.I)
# Statistic-shaped figures: percentages, money, multipliers, big round counts ("10,000+").
FIGURE_RE = re.compile(r"\$\s?\d[\d,.]*\s?[kKmMbB]?\b|\b\d[\d,.]*\s?(?:%|percent\b)|\b\d+(?:\.\d+)?x\b|"
                       r"\b\d{1,3}(?:,\d{3})+\+?|\b\d{3,}\+")
SPAMMY_RE = re.compile(r"\b(act now|limited time|risk[- ]free|100% free|click here|guaranteed?|"
                       r"don'?t miss out|once in a lifetime|urgent)\b", re.I)


def min_score() -> int:
    try:
        return max(0, min(100, int(os.getenv("REVIEW_MIN_SCORE", "75"))))
    except ValueError:
        return 75


def shadow_mode() -> bool:
    return os.getenv("QUALITY_REVIEW_ALL", "").lower() in ("1", "true", "yes")


# ════════════════════════════════════════════════════════════
# RULES
# ════════════════════════════════════════════════════════════

def _digits(s: str) -> str:
    return re.sub(r"[^\d.]", "", s).strip(".")


def unsupported_figures(text: str, sources: Iterable[str]) -> List[str]:
    """Statistic-shaped figures in `text` whose number appears in none of the sources."""
    allowed = " ".join(s for s in sources if s)
    allowed_numbers = {_digits(m) for m in re.findall(r"\d[\d,.]*", allowed)}
    out = []
    for m in FIGURE_RE.finditer(text):
        if _digits(m.group(0)) not in allowed_numbers:
            out.append(m.group(0).strip())
    return list(dict.fromkeys(out))


def _shingles(text: str) -> set:
    words = re.findall(r"[a-z0-9']+", re.sub(r"https?://\S+", " ", text.lower()))
    return {" ".join(words[i:i + 3]) for i in range(max(0, len(words) - 2))}


def similarity(a: str, b: str) -> float:
    sa, sb = _shingles(a), _shingles(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _parse_ts(value: Any) -> Optional[dt.datetime]:
    if not value:
        return None
    try:
        ts = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def _recent_posts(exclude_id: str) -> List[Dict[str, Any]]:
    cutoff = store.now() - dt.timedelta(days=DUPLICATE_LOOKBACK_DAYS)
    return [p for p in store.POSTS
            if p.get("id") != exclude_id and p.get("status") not in ("rejected", "cancelled")
            and (_parse_ts(p.get("createdAt")) or store.now()) >= cutoff]


def _campaign_text(post: Dict[str, Any]) -> str:
    """The campaign's words only: its ids, dates and cadence would whitelist numbers like 1-31 and the year."""
    c = next((c for c in store.CAMPAIGNS if c.get("id") == post.get("campaignId")), None)
    return "\n".join(str(c.get(k) or "") for k in ("name", "description", "goal", "audience")) if c else ""


def post_rules(post: Dict[str, Any], cfg) -> List[str]:
    from app.agents.runtime import find_prohibited, over_limit

    issues: List[str] = []
    variants: Dict[str, str] = post.get("variants") or {}
    for p in post.get("platforms") or variants.keys():
        if not (variants.get(p) or "").strip():
            issues.append(f"The {p} version is empty")
    for p in over_limit(variants):
        issues.append(f"Too long for {p}")
    words = sorted({w for v in variants.values() for w in find_prohibited(v, cfg.prohibitedWords)})
    if words:
        issues.append("Prohibited words: " + ", ".join(words))
    text = "\n".join(variants.values())
    if PLACEHOLDER_RE.search(text):
        issues.append("Contains placeholder text")
    from app.agents import facts
    figures = unsupported_figures(text, [post.get("brief") or "", *facts.sources(), cfg.customInstructions,
                                         cfg.brandVoice, _campaign_text(post), post.get("grounding") or ""])
    if figures:
        issues.append("Figures not in the brief or company facts (possibly invented): " + ", ".join(figures))
    banned = facts.banned_hits(text)
    if banned:
        issues.append("Banned claim (company facts): " + ", ".join(banned))
    issues += capabilities.issues(post)
    for other in _recent_posts(post.get("id", "")):
        for p, v in variants.items():
            theirs = (other.get("variants") or {}).get(p)
            if theirs and similarity(v, theirs) >= DUPLICATE_THRESHOLD:
                issues.append(f"The {p} version repeats post {other['id']} ({other.get('status')})")
                break
        else:
            continue
        break
    return issues


def email_rules(msg: Dict[str, Any], lead: Dict[str, Any], cfg, history: List[Dict[str, Any]]) -> List[str]:
    from app.agents import facts

    issues: List[str] = []
    subject, body = (msg.get("subject") or "").strip(), (msg.get("body") or "").strip()
    touch = int(msg.get("touch") or 1)
    if not subject or not body:
        issues.append("Subject or body is empty")
    if touch == 1 and re.match(r"^(re|fwd?):", subject, re.I):
        issues.append("First email pretends to be a reply (Re:/Fwd:)")
    if len(subject) > 90:
        issues.append("Subject is over 90 characters")
    words = len(body.split())
    if touch == 1 and not 35 <= words <= 160:
        issues.append(f"First email is {words} words (aim for 50-110)")
    if touch > 1 and words > 100:
        issues.append(f"Follow-up is {words} words (aim for under 60)")
    if PLACEHOLDER_RE.search(subject + "\n" + body):
        issues.append("Contains placeholder text")
    spam = sorted({m.group(0).lower() for m in SPAMMY_RE.finditer(subject + " " + body)})
    if spam:
        issues.append("Spam-trigger phrasing: " + ", ".join(spam))
    lead_text = " ".join(str(lead.get(k) or "") for k in ("name", "role", "company", "industry", "companySize",
                                                          "location", "website", "painPoint", "notes"))
    research = lead.get("research") or {}
    # Only words verified on their website count as a source; the model's paraphrase doesn't.
    research_text = " ".join(f.get("quote", "") for f in research.get("facts") or [])
    figures = unsupported_figures(subject + " " + body, [lead_text, research_text, cfg.outreach.offer,
                                                         *facts.sources(), cfg.customInstructions])
    if figures:
        issues.append("Figures not in the lead record or offer (possibly invented): " + ", ".join(figures))
    banned = facts.banned_hits(subject + " " + body)
    if banned:
        issues.append("Banned claim (company facts): " + ", ".join(banned))
    if touch == 1:
        first = (lead.get("name") or "").split()[0] if lead.get("name") else ""
        specifics = [t for t in (first, lead.get("company"), lead.get("industry"), lead.get("location"))
                     if t and len(str(t)) > 2]
        if specifics and not any(str(t).lower() in body.lower() for t in specifics):
            issues.append("Names nothing about the lead (no name, company, trade or location)")
    for prev in history:
        if similarity(body, prev.get("body") or "") >= FOLLOWUP_REPEAT_THRESHOLD:
            issues.append(f"Repeats touch {prev.get('touch')}")
            break
    return issues


# ════════════════════════════════════════════════════════════
# CLAUDE REVIEWER
# ════════════════════════════════════════════════════════════

CRITIC_SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "description": "0-100 overall quality against the rubric"},
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
        "unsupportedClaims": {"type": "array", "items": {"type": "string"},
                              "description": "Statements of fact not backed by the facts provided"},
        "issues": {"type": "array", "items": {"type": "string"}, "description": "Specific problems, worst first"},
    },
    "required": ["score", "verdict", "unsupportedClaims", "issues"],
    "additionalProperties": False,
}

CRITIC_SYSTEM = (
    "You are the last check before a startup's {kind} goes out with no human reading it. Be strict: a "
    "mediocre draft that goes out costs the brand more than a draft held for a person. Judge only against "
    "the writer's own rules and the facts given; do not rewrite it.\n"
    "Rubric:\n"
    "1. Every factual claim (features, numbers, customers, results, prices, deadlines) is supported by the "
    "facts given. List any that aren't in unsupportedClaims; any one of them means fail.\n"
    "2. Specific and useful to the reader, not generic filler.\n"
    "3. Follows the writer's rules (voice, length, banned phrasing, format).\n"
    "4. One clear, honest call to action; no fake urgency, no bait.\n"
    "5. Reads like a competent human wrote it; nothing broken, cut off or off-topic.\n"
    "{extra}"
    "verdict is pass only if all five hold. score: 90+ ready to publish as is, 75-89 fine, below 75 hold it."
)


async def critic(kind: str, draft: str, *, rules: str, facts: str, extra: str = "") -> Dict[str, Any]:
    llm = get_llm()
    if not llm.available:
        raise AgentRuntimeError(llm.status().get("reason") or "LLM unavailable", 503)
    result = await llm.generate(
        system=CRITIC_SYSTEM.format(kind=kind, extra=extra),
        prompt=f"<writer_rules>\n{rules}\n</writer_rules>\n\n<facts>\n{facts}\n</facts>\n\n<draft>\n{draft}\n</draft>",
        max_tokens=1500, model=REVIEW_MODEL, effort="medium", json_schema=CRITIC_SCHEMA,
        purpose="quality.review")
    data = result.data or {}
    score = max(0, min(100, int(data.get("score") or 0)))
    unsupported = [str(x)[:200] for x in data.get("unsupportedClaims") or []][:5]
    issues = [str(x)[:300] for x in data.get("issues") or []][:5]
    passed = data.get("verdict") == "pass" and score >= min_score() and not unsupported
    return {"passed": passed, "score": score, "unsupportedClaims": unsupported, "issues": issues,
            "model": result.model}


# ════════════════════════════════════════════════════════════
# PRODUCT EXPERT (opt-in second gate: EXPERT_GATE=true)
# ════════════════════════════════════════════════════════════

def expert_gate_on() -> bool:
    return os.getenv("EXPERT_GATE", "").lower() in ("1", "true", "yes")


async def expert_verdict(kind: str, draft: str, *, context: str = "",
                         trusted: Optional[List[str]] = None) -> Optional[Dict[str, Any]]:
    """The product expert's view of a public draft; None when the gate is off. Never raises.

    {passed, verdict, summary, issues: [str]}. Fails closed, like the reviewer. `context` describes the
    situation and supports no claim; `trusted` is text a figure may legitimately come from.
    """
    if not expert_gate_on():
        return None
    from app.expert import service

    try:
        out = await service.check(draft, kind=kind, audience="public", context=context[-8000:],
                                  trusted=trusted or [], essential=kind == "support reply")
    except Exception as exc:  # noqa: BLE001 - never crash the caller
        message = f"Product expert unavailable ({_error_text(exc)}); held for a person"
        return {"passed": False, "verdict": "unverified", "summary": message, "issues": [message], "error": True}
    passed = out["verdict"] == "aligned"
    found = [f"Product expert: {i.get('claim')}: {i.get('problem')}" for i in out["issues"]]
    return {"passed": passed, "verdict": out["verdict"], "summary": out["summary"],
            "issues": [] if passed else (found or [f"Product expert: {out['summary']}"])[:8]}


async def _expert_gate(review: Dict[str, Any], kind: str, draft: str, trusted: List[str]) -> None:
    """Hold a draft the product expert does not call aligned."""
    if not review["passed"]:
        return
    out = await expert_verdict(kind, draft, context="\n".join(trusted), trusted=trusted)
    if out is None:
        return
    review["expert"] = {"verdict": out["verdict"], "summary": out["summary"]}
    if out.get("error"):
        review["expertError"] = True  # asked again next time, see _reusable
    if not out["passed"]:
        review["issues"] = (review["issues"] + out["issues"])[:8]
        review["passed"] = False


# ════════════════════════════════════════════════════════════
# ENTRY POINTS
# ════════════════════════════════════════════════════════════

def _error_text(exc: Exception) -> str:
    if not isinstance(exc, AgentRuntimeError):
        logger.warning("quality review failed: %r", exc)
    return (str(exc) or type(exc).__name__)[:200]


def _hash(text: str) -> str:
    # The fact sheet is part of what was judged: a new banned claim or fact must trigger a fresh review.
    from app.agents import facts

    stamp = f"facts:{facts.version() or 0}"
    if expert_gate_on():
        from app.knowledge import store as knowledge

        stamp += f" kb:{knowledge.revision}"
    return hashlib.sha256(f"{text}\x00{stamp}".encode()).hexdigest()[:16]


def _result(text: str, rule_issues: List[str], judged: Optional[Dict[str, Any]], error: Optional[str],
            wanted_critic: bool) -> Dict[str, Any]:
    issues = list(rule_issues)
    if judged:
        issues += [f"Unsupported claim: {c}" for c in judged["unsupportedClaims"]]
        if not judged["passed"]:
            issues += judged["issues"] or [f"Reviewer score {judged['score']} is under {min_score()}"]
    if error:
        issues.append(f"Claude review unavailable ({error}); held for a person")
    passed = not rule_issues and (not wanted_critic or (judged is not None and judged["passed"]))
    return {"passed": passed, "issues": issues[:8], "ruleIssues": rule_issues,
            "critic": judged, "criticError": error, "textHash": _hash(text), "at": store.now().isoformat()}


def _reusable(previous: Optional[Dict[str, Any]], text: str, wanted_critic: bool) -> bool:
    return bool(previous and previous.get("textHash") == _hash(text) and not previous.get("expertError")
                and (not wanted_critic or previous.get("critic") is not None))


def _post_text(post: Dict[str, Any]) -> str:
    return "\n\n".join(f"[{p}]\n{v}" for p, v in sorted((post.get("variants") or {}).items()))


async def review_post(post: Dict[str, Any], cfg, *, critic_on: bool) -> Dict[str, Any]:
    """Review a post; the result is stored on post["review"]. Cached while the text is unchanged."""
    from app.agents.prompts import company_context, social_system

    text = _post_text(post)
    if _reusable(post.get("review"), text, critic_on):
        return post["review"]
    rule_issues = post_rules(post, cfg)
    judged, error = None, None
    if critic_on and not rule_issues:  # a rules failure already holds it: don't pay for a second opinion
        campaign = _campaign_text(post)
        facts = "\n".join(x for x in (company_context(), capabilities.render(), f"Brief: {post.get('brief') or ''}",
                                      f"Campaign: {campaign}" if campaign else "",
                                      f"Product documentation:\n{post['grounding']}" if post.get("grounding") else "")
                          if x)
        try:
            judged = await critic("social media post", text, rules=social_system(cfg), facts=facts,
                                  extra=capabilities.FEATURE_RULES + "\n"
                                  if post.get("type") == capabilities.FEATURE_QUESTION else "")
        except Exception as exc:  # noqa: BLE001 - any reviewer failure holds the post, never crashes the tick
            error = _error_text(exc)
    post["review"] = _result(text, rule_issues, judged, error, critic_on and not rule_issues)
    if rule_issues:
        post["review"]["passed"] = False
    if critic_on:
        await _expert_gate(post["review"], "social post", text,
                           [post.get("brief") or "", _campaign_text(post), post.get("grounding") or "",
                            cfg.customInstructions, cfg.brandVoice])
    return post["review"]


async def review_email(msg: Dict[str, Any], lead: Dict[str, Any], cfg, history: List[Dict[str, Any]],
                       *, critic_on: bool) -> Dict[str, Any]:
    """Review a cold email; the result is stored on msg["review"]."""
    from app.agents.prompts import company_context
    from app.agents.sales_ops import _lead_context, sales_system

    text = f"Subject: {msg.get('subject') or ''}\n\n{msg.get('body') or ''}"
    if _reusable(msg.get("review"), text, critic_on):
        return msg["review"]
    rule_issues = email_rules(msg, lead, cfg, history)
    judged, error = None, None
    if critic_on and not rule_issues:
        from app.agents import research

        facts = "\n\n".join([company_context(), f"Offer: {cfg.outreach.offer}", f"<lead>\n{_lead_context(lead)}\n</lead>",
                             f"<research>\n{research.context(lead)}\n</research>",
                             *[f"Already sent (touch {h.get('touch')}): {h.get('body')}" for h in history]])
        try:
            judged = await critic("cold email", text, rules=sales_system(cfg), facts=facts,
                                  extra="6. Personal to this lead: it uses something real from the lead record "
                                        "or <research>, and invents nothing about them. <research> is quoted from "
                                        "the lead's own website: it describes the lead only and never supports a "
                                        "claim about us, our product, pricing, offers or results.\n")
        except Exception as exc:  # noqa: BLE001 - any reviewer failure holds the email, never crashes the tick
            error = _error_text(exc)
    msg["review"] = _result(text, rule_issues, judged, error, critic_on and not rule_issues)
    if rule_issues:
        msg["review"]["passed"] = False
    if critic_on:
        # The same sources email_rules accepts figures from.
        quotes = " ".join(f.get("quote", "") for f in (lead.get("research") or {}).get("facts") or [])
        await _expert_gate(msg["review"], "cold email", text, [
            cfg.outreach.offer, cfg.customInstructions, quotes, " ".join(str(lead.get(k) or "") for k in (
                "name", "role", "company", "industry", "companySize", "location", "painPoint", "notes", "website"))])
    return msg["review"]
