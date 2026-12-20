"""
Show the writing agents what the founder actually approves, and what they change.

Every approval is recorded with the agent's original text and the final text
(autonomy.record). That is the best style guide there is, so each draft request
now carries:

    <approved_examples>  the last few posts / emails / replies a person approved
    <founder_edits>      the last couple of drafts a person changed: draft vs. what went out
    <recent_posts>       (social) what we said lately, so the next post says something else

All of it goes in the user turn, not the system prompt, so the cached system
prompt stays stable as approvals accumulate. Examples are style, not content:
the prompt says never to reuse their names, topics or details.
"""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Iterable, List, Optional

from app.agents import store

MAX_EXAMPLES = 3
MAX_EDITS = 2
MIN_EDIT_RATIO = 0.05      # smaller edits are typo fixes, not a lesson
MAX_CHARS = 700
RECENT_POSTS = 8
RECENT_DAYS = 30
APPROVED = ("approved_unchanged", "approved_edited")


def _clip(text: str, n: int = MAX_CHARS) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def _decided(items: Iterable[Dict[str, Any]], outcomes=APPROVED) -> List[Dict[str, Any]]:
    out = [i for i in items if (i.get("humanDecision") or {}).get("outcome") in outcomes]
    return sorted(out, key=lambda i: i["humanDecision"].get("at") or "", reverse=True)


def _block(tag: str, intro: str, entries: List[str]) -> str:
    if not entries:
        return ""
    return f"<{tag}>\n{intro}\n\n" + "\n\n".join(entries) + f"\n</{tag}>\n\n"


# ── Social ───────────────────────────────────────────────────

def social(platforms: List[str], exclude_id: Optional[str] = None) -> str:
    posts = [p for p in store.POSTS if p.get("id") != exclude_id]
    approved = _decided(posts)
    examples = []
    for p in approved:
        final = p.get("variants") or {}
        shown = [f"[{pl}] {_clip(final[pl])}" for pl in platforms if final.get(pl)]
        if shown:
            examples.append("\n".join(shown))
        if len(examples) >= MAX_EXAMPLES:
            break
    edits = []
    for p in approved:
        d = p["humanDecision"]
        if d["outcome"] != "approved_edited" or (d.get("editRatio") or 0) < MIN_EDIT_RATIO:
            continue
        before, after = p.get("originalVariants") or {}, p.get("variants") or {}
        pl = next((x for x in platforms if before.get(x) and after.get(x) and before[x] != after[x]),
                  next((x for x in after if before.get(x) and before[x] != after[x]), None))
        if pl:
            edits.append(f"[{pl}] Agent draft:\n{_clip(before[pl])}\nWhat the founder published:\n{_clip(after[pl])}")
        if len(edits) >= MAX_EDITS:
            break
    return (_block("approved_examples",
                   "Posts the founder approved recently. Match their voice, length and level of detail. "
                   "Never copy their wording, topic, examples or details.", examples)
            + _block("founder_edits",
                     "How the founder changed recent drafts. Learn the pattern (what they cut, add or "
                     "rephrase) and write this post the way they would have finished it.", edits))


def recent_posts(exclude_id: Optional[str] = None, now: Optional[dt.datetime] = None) -> str:
    """What we've said lately, so the next post finds a new angle."""
    cutoff = ((now or store.now()) - dt.timedelta(days=RECENT_DAYS)).isoformat()
    recent = [p for p in store.POSTS
              if p.get("id") != exclude_id and p.get("status") not in ("rejected", "cancelled")
              and str(p.get("createdAt") or "") >= cutoff][:RECENT_POSTS]
    lines = []
    for p in recent:
        v = p.get("variants") or {}
        text = v.get("linkedin") or v.get("twitter") or next(iter(v.values()), "")
        if text:
            lines.append(f"- {_clip(' '.join(text.split()), 220)}")
    return _block("recent_posts",
                  "Our posts from the last few weeks. Don't repeat their angle, opening line, example or "
                  "call to action; find a different way into the topic.", lines)


# ── Cold email ───────────────────────────────────────────────

def email(touch: int, exclude_lead: Optional[str] = None) -> str:
    from app.agents import sales_ops

    same_kind = [m for m in sales_ops.MESSAGES
                 if (int(m.get("touch") or 1) == 1) == (touch == 1) and m.get("leadId") != exclude_lead]
    approved = _decided(same_kind)
    examples = [f"Subject: {m.get('subject')}\n{_clip(m.get('body') or '')}" for m in approved[:MAX_EXAMPLES]]
    edits = []
    for m in approved:
        d = m["humanDecision"]
        if d["outcome"] != "approved_edited" or (d.get("editRatio") or 0) < MIN_EDIT_RATIO:
            continue
        edits.append(f"Agent draft:\nSubject: {m.get('originalSubject')}\n{_clip(m.get('originalBody') or '')}\n"
                     f"What the founder sent:\nSubject: {m.get('subject')}\n{_clip(m.get('body') or '')}")
        if len(edits) >= MAX_EDITS:
            break
    kind = "first emails" if touch == 1 else "follow-ups"
    return (_block("approved_examples",
                   f"Cold {kind} the founder approved recently, written to other leads. Match their tone, "
                   "length and structure. Never reuse their names, companies or details.", examples)
            + _block("founder_edits",
                     "How the founder changed recent drafts before sending. Learn the pattern and write "
                     "this email the way they would have finished it.", edits))


# ── X replies ────────────────────────────────────────────────

def replies(exclude_id: Optional[str] = None) -> str:
    approved = _decided(i for i in store.ENGAGEMENT if i.get("id") != exclude_id and i.get("reply"))
    examples = [f"Mention: {_clip(i.get('content') or '', 200)}\nOur reply: {_clip((i.get('reply') or {}).get('text') or '', 280)}"
                for i in approved[:MAX_EXAMPLES]]
    return _block("approved_examples",
                  "Replies the founder sent recently. Match their tone and length; never reuse their details.",
                  examples)
