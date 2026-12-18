"""One-time copy of the legacy Knowledge Vault (store.VAULT) into the knowledge base.

- A confirmed ("verified") article with an answer is approved right away: a person
  already confirmed it in the Vault.
- Everything else (seed questions, drafts with [DECIDE: ...]) arrives as a draft.
- Review notes come along as an owner note that must be deleted before approval,
  so internal context never reaches a customer by accident.
- Running it again is safe: unchanged articles are skipped, edited ones become
  a new draft version.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from app.agents import store as agent_store
from app.knowledge import core, store
from app.knowledge.core import KnowledgeError

logger = logging.getLogger(__name__)

TOPIC = {"support": "support", "social": "brand", "leadgen": "sales", "general": "product"}


def article_markdown(art: Dict[str, Any]) -> str:
    title = (art.get("title") or "").strip() or "Untitled"
    question = (art.get("question") or "").strip()
    content = (art.get("content") or "").strip()
    parts: List[str] = []
    if question:
        parts.append(f"## {question}")
    parts.append(content or core.ANSWER_NEEDED)
    notes = (art.get("reviewNotes") or "").strip()
    if notes:
        parts.append(f"{core.OWNER_NOTE} {notes}")
    return f"# {title}\n\n" + "\n\n".join(parts) + "\n"


def article_doc(art: Dict[str, Any]) -> core.Doc:
    category = art.get("category") or "general"
    sources = "; ".join(art.get("sources") or []) or "Imported from the dashboard Knowledge Vault"
    return core.build_doc(article_markdown(art), defaults={
        "title": (art.get("title") or "").strip(),
        "topic": TOPIC.get(category, "product"),
        # Support answers are what customers are told; the rest is team guidance.
        "audience": "public" if category == "support" else "internal",
        "source": sources[:500],
    })


async def run(actor: Optional[str]) -> Dict[str, Any]:
    summary = {"imported": 0, "approved": 0, "drafts": 0, "unchanged": 0, "errors": []}
    who = f"{actor or 'Operator'} (vault import)"
    for art in list(agent_store.VAULT):
        try:
            doc = article_doc(art)
            saved, outcome = await store.save_upload(doc, f"vault/{art['id']}.md", who, action="imported")
            if outcome == "unchanged":
                summary["unchanged"] += 1
                continue
            summary["imported"] += 1
            if art.get("status") == "verified" and (art.get("content") or "").strip():
                try:
                    await store.approve(saved["id"], who)
                    summary["approved"] += 1
                    continue
                except KnowledgeError as exc:          # placeholders or a credential: leave it as a draft
                    summary["errors"].append({"title": art.get("title"), "error": f"Kept as draft: {exc}"})
            summary["drafts"] += 1
        except KnowledgeError as exc:
            summary["errors"].append({"title": art.get("title"), "error": str(exc)})
        except Exception:
            logger.exception("vault import failed for %s", art.get("id"))
            summary["errors"].append({"title": art.get("title"), "error": "Unexpected error, see backend logs"})
    return summary
