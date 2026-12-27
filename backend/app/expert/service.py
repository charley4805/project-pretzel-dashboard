"""
The product expert.

    caller ──▶ ask(question)  ──┐                      ┌─▶ {status, answer, citations, gaps}
                                ├─▶ sources ─▶ Claude ─┤
    caller ──▶ check(draft)  ───┘      │               └─▶ {verdict, issues, citations}
                                       │
                    charter.md + company fact sheet + approved knowledge (by audience)

The knowledge base is small, so the expert reads every approved document the audience
may see (cached between calls) and only falls back to search when it outgrows
EXPERT_MAX_CONTEXT_CHARS. Nothing is taken on trust from the model: citations must name
a source that was actually given, an answer with none is downgraded to "unknown", and a
check can never pass when a deterministic rule fails or the model is unavailable.

    EXPERT_MODEL               default: the dashboard's default model (AGENT_MODEL)
    EXPERT_EFFORT              default medium
    EXPERT_MAX_CONTEXT_CHARS   default 150000 (~37k tokens)
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.agents import facts
from app.agents.config import DEFAULT_MODEL, MODELS
from app.agents.llm import get_llm
from app.agents.review import unsupported_figures
from app.knowledge import core, store

logger = logging.getLogger(__name__)

AUDIENCES = ("public", "internal")
# Plan limits ("5 projects") are too small for the general figure rule.
LIMIT_RE = re.compile(r"\b(\d+)\s+(?:AI\s+)?(?:messages|projects|users|members|seats|photos|GB)\b", re.I)
PRODUCT_RE = re.compile(r"\b(?:pretzel(?:\.io)?|knot)\b", re.I)
CHARTER = (Path(__file__).parent / "charter.md").read_text(encoding="utf-8")
FACTS_ID = "company-facts"

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["answered", "partial", "unknown", "declined"]},
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "string"}, "description": "ids of the sources used"},
        "gaps": {"type": "array", "items": {"type": "string"},
                 "description": "Product questions the sources cannot answer, each as one question"},
    },
    "required": ["status", "answer", "citations", "gaps"],
    "additionalProperties": False,
}

CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["aligned", "revise", "blocked"]},
        "summary": {"type": "string"},
        "issues": {"type": "array", "items": {
            "type": "object",
            "properties": {"claim": {"type": "string"}, "problem": {"type": "string"},
                           "fix": {"type": "string"}},
            "required": ["claim", "problem", "fix"],
            "additionalProperties": False,
        }},
        "citations": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "summary", "issues", "citations"],
    "additionalProperties": False,
}


def model() -> str:
    wanted = os.getenv("EXPERT_MODEL", "")
    return wanted if wanted in MODELS else DEFAULT_MODEL


def effort() -> str:
    wanted = os.getenv("EXPERT_EFFORT", "medium")
    return wanted if wanted in ("low", "medium", "high") else "medium"


def max_context_chars() -> int:
    try:
        return max(5_000, int(os.getenv("EXPERT_MAX_CONTEXT_CHARS", "150000")))
    except ValueError:
        return 150_000


def _escape(text: str) -> str:
    """Stop quoted text from closing the tag that marks it as data."""
    return re.sub(r"<(?=/?(source|sources|question|draft|context)\b)", "&lt;", text, flags=re.I)


async def gather(audience: str, query: str) -> Dict[str, Any]:
    """{"sources": {id: {title, text, stale}}, "mode": full|search|facts-only, "problem": str|None}."""
    sources: Dict[str, Dict[str, Any]] = {}
    if facts.is_set():
        sources[FACTS_ID] = {"title": "Company fact sheet", "text": facts.render(), "stale": False}
    mode, problem, chunks = "facts-only", None, []
    try:
        if await store.ready():
            chunks = await store.corpus(audience)
            mode = "full"
            if sum(len(c["content"]) + len(c["heading"]) for c in chunks) > max_context_chars():
                chunks = (await store.search(query, audience=audience, k=20))["results"]
                mode = "search"
        else:
            problem = "The knowledge base is not available."
    except Exception as exc:  # noqa: BLE001 - answer from the fact sheet rather than fail
        logger.warning("expert could not read the knowledge base: %r", exc)
        chunks, mode, problem = [], "facts-only", f"The knowledge base could not be read ({type(exc).__name__})."
    for c in chunks:
        entry = sources.setdefault(c["path"], {"title": c["title"], "text": "", "stale": c["stale"]})
        entry["text"] += f"## {c['heading']}\n{c['content']}\n\n"
    return {"sources": sources, "mode": mode, "problem": problem}


def system_prompt(audience: str, sources: Dict[str, Dict[str, Any]]) -> str:
    blocks = "\n".join(
        f'<source id="{sid}" title="{_escape(s["title"]).replace(chr(34), chr(39))}"'
        f'{" note=" + chr(34) + "STALE" + chr(34) if s["stale"] else ""}>\n{_escape(s["text"].strip())}\n</source>'
        for sid, s in sources.items())
    return (
        "You are the Project Pretzel product expert. Other agents and the team ask you about the product and "
        "whether what they are about to do fits it. Your sources below are the only confirmed facts.\n\n"
        f"{CHARTER}\n"
        f"The audience for this request is: {audience}.\n\n"
        f"<sources>\n{blocks or '(no approved sources)'}\n</sources>"
    )


def _cited(ids: List[str], sources: Dict[str, Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [{"id": i, "title": sources[i]["title"], "stale": sources[i]["stale"]}
            for i in dict.fromkeys(ids or []) if i in sources]


async def ask(question: str, *, audience: str = "public", context: str = "") -> Dict[str, Any]:
    """Answer a question from the approved sources. Raises AgentRuntimeError when Claude can't be reached."""
    question, context = question.strip(), core.redact_secrets(context.strip())
    try:
        core.scan_secrets(question)
    except core.KnowledgeError:
        return {"audience": audience, "knowledge": "none", "warning": None, "status": "declined",
                "citations": [], "gaps": [],
                "answer": "The question contains what looks like a credential. Remove it and ask again."}
    got = await gather(audience, question)
    base = {"audience": audience, "knowledge": got["mode"], "warning": got["problem"]}
    if not got["sources"]:
        return {**base, "status": "unknown", "citations": [], "gaps": [question],
                "answer": "I don't have any approved information to answer that yet."}
    prompt = (
        (f"<context>\n{_escape(context)}\n</context>\n\n" if context else "")
        + f"<question>\n{_escape(question)}\n</question>\n\n"
        "Answer the question. status is answered when the sources cover it, partial when they cover some of it "
        "(say what is missing), unknown when they don't, declined when the audience may not be told. Cite the ids "
        "of every source you used. Put ids only in citations, not in the answer text."
    )
    result = await get_llm().generate(system=system_prompt(audience, got["sources"]), prompt=prompt,
                                      max_tokens=8000, model=model(), effort=effort(), json_schema=ANSWER_SCHEMA,
                                      purpose="expert.ask")
    data = result.data or {}
    status, answer = data.get("status") or "unknown", (data.get("answer") or "").strip()
    citations = _cited(data.get("citations"), got["sources"])
    if status in ("answered", "partial") and not citations:
        status, answer = "unknown", "I can't back that with an approved source, so treat it as unconfirmed."
    gaps = [g.strip() for g in data.get("gaps") or [] if isinstance(g, str) and g.strip()][:5]
    return {**base, "status": status, "answer": answer, "citations": citations, "gaps": gaps,
            "model": result.model}


def rule_issues(draft: str, sources: Dict[str, Dict[str, Any]], trusted: List[str]) -> List[Dict[str, str]]:
    issues = []
    for claim in facts.banned_hits(draft):
        issues.append({"claim": claim, "problem": "Banned claim (company facts)", "fix": "Remove it."})
    for figure in unsupported_figures(draft, [s["text"] for s in sources.values()] + trusted):
        issues.append({"claim": figure, "problem": "This figure is in no approved source",
                       "fix": "Remove it or add the source to the knowledge base."})
    allowed = " ".join([s["text"] for s in sources.values()] + trusted)
    for m in LIMIT_RE.finditer(draft):
        if not re.search(rf"(?<![\d.,]){m.group(1)}(?![\d])", allowed):
            issues.append({"claim": m.group(0), "problem": "This limit is in no approved source",
                           "fix": "Remove it or add the source to the knowledge base."})
    return issues


async def check(draft: str, *, kind: str = "action", audience: str = "public", context: str = "",
                trusted: Optional[List[str]] = None, essential: bool = False) -> Dict[str, Any]:
    """Does this draft or planned action fit the product? Never "aligned" unless everything agrees.

    `trusted` is for in-process callers only (lead records, briefs): extra text a figure may come from.
    So is `essential` (spend the budget reserve): never set it from an API request.
    """
    base: Dict[str, Any] = {"audience": audience, "kind": kind, "citations": []}
    try:
        core.scan_secrets(draft)
    except core.KnowledgeError:
        # Never send a credential on to the model API.
        return {**base, "verdict": "blocked", "summary": "The text contains what looks like a credential.",
                "issues": [{"claim": "credential", "problem": "Secrets must never be shared",
                            "fix": "Remove it, and rotate it if it has been exposed."}]}
    context = core.redact_secrets(context)
    got = await gather(audience, draft[:2000])
    base.update(knowledge=got["mode"], warning=got["problem"])
    if not got["sources"]:
        return {**base, "verdict": "unverified", "issues": [],
                "summary": "There are no approved sources to check against; a person should review this."}
    rules = rule_issues(draft, got["sources"], trusted or [])
    prompt = (
        (f"<context>\n{_escape(context)}\n</context>\n\n" if context else "")
        + f"<draft kind=\"{_escape(kind)}\">\n{_escape(draft)}\n</draft>\n\n"
        "Check this against the sources and the charter. The context describes the situation; it never "
        "supports a claim about our product. aligned: every product claim is supported and no rule is broken. "
        "revise: fixable problems, each listed with a fix. blocked: it must not happen as described (it needs "
        "the owner, breaks a safety or audience rule, or contradicts the product)."
    )
    result = await get_llm().generate(system=system_prompt(audience, got["sources"]), prompt=prompt,
                                      max_tokens=8000, model=model(), effort=effort(), json_schema=CHECK_SCHEMA,
                                      purpose="expert.check", essential=essential)
    data = result.data or {}
    verdict = data.get("verdict") or "unverified"
    issues = rules + [i for i in data.get("issues") or [] if isinstance(i, dict)][:8]
    if verdict == "aligned" and issues:
        verdict = "revise"
    summary = (data.get("summary") or "").strip()
    cited = _cited(data.get("citations"), got["sources"])
    if verdict == "aligned" and not cited and PRODUCT_RE.search(draft):
        verdict, summary = "unverified", "It talks about the product but cites no approved source."
    if verdict == "aligned" and got["problem"]:
        # Judged without the knowledge base: that is not enough to pass anything.
        verdict, summary = "unverified", f"{got['problem']} A person should review this."
    return {**base, "verdict": verdict, "summary": summary, "issues": issues,
            "citations": cited, "model": result.model}
