"""Knowledge base: parsing, validation, chunking and embeddings (no database).

Same rules as the pretzel-knowledge skill's kb.py, so a document behaves the same
whether it was uploaded here or ingested from a kb/ folder:

- Front matter carries title, audience (public | internal), status, topic, owner,
  source, updated and review_by.
- Chunks split on H2/H3 headings, then on paragraphs, at most MAX_CHARS each, and
  every chunk keeps its heading breadcrumb.
- Anything that looks like a credential is refused.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

EMBED_MODEL = "text-embedding-3-small"
EMBED_DIMS = 1536
MAX_CHARS = 1800                     # ~450 tokens: one idea per chunk
MAX_DOC_CHARS = 200_000
AUDIENCES = ("public", "internal")
STATUSES = ("draft", "approved", "retired")
TOPICS = ("product", "pricing", "billing", "support", "brand", "sales", "ops", "onboarding")
META_KEYS = ("title", "audience", "status", "topic", "owner", "source", "updated", "review_by")
REVIEW_DAYS = 90

SECRET_PATTERNS = [
    (re.compile(r"sk_(live|test)_[A-Za-z0-9]{10,}"), "a Stripe secret key"),
    (re.compile(r"rk_(live|test)_[A-Za-z0-9]{10,}"), "a Stripe restricted key"),
    (re.compile(r"whsec_[A-Za-z0-9]{10,}"), "a webhook signing secret"),
    (re.compile(r"sk-[A-Za-z0-9_-]{20,}"), "an API key"),
    (re.compile(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}\."), "a JWT or Supabase key"),
    (re.compile(r"postgres(ql)?(\+\w+)?://[^\s:/]+:[^\s@]+@"), "a database URL with a password"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "a private key"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "an AWS access key"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"), "a GitHub token"),
    (re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"), "a Slack token"),
]


class KnowledgeError(ValueError):
    """A document the knowledge base refuses; the message is shown to the user."""


@dataclass
class Doc:
    title: str
    body: str
    audience: str = "internal"
    status: str = "draft"
    topic: Optional[str] = None
    owner: Optional[str] = None
    source: Optional[str] = None
    updated: Optional[dt.date] = None
    review_by: Optional[dt.date] = None
    extra: Dict[str, str] = field(default_factory=dict)

    def meta(self) -> Dict[str, Optional[str]]:
        return {
            "title": self.title, "audience": self.audience, "status": self.status, "topic": self.topic,
            "owner": self.owner, "source": self.source,
            "updated": self.updated.isoformat() if self.updated else None,
            "review_by": self.review_by.isoformat() if self.review_by else None,
        }


# ── Parsing ─────────────────────────────────────────────────────────────────

_FRONT = re.compile(r"^\ufeff?---\r?\n(.*?)\r?\n---[ \t]*\r?\n?(.*)$", re.S)


def split_front_matter(text: str) -> Tuple[Dict[str, str], str]:
    """Return (front matter, body). Text without front matter is all body."""
    m = _FRONT.match(text)
    if not m:
        return {}, text.strip()
    meta: Dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        k, v = line.split(":", 1)
        v = re.sub(r"\s+#.*$", "", v).strip().strip('"').strip("'")   # drop trailing comments
        meta[k.strip().lower()] = v
    return meta, m.group(2).strip()


def _date(value: Optional[str], name: str) -> Optional[dt.date]:
    if not value:
        return None
    try:
        return dt.date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise KnowledgeError(f"{name} must be a date like 2027-03-31 (got {value!r})") from exc


def _title_from(body: str, filename: Optional[str]) -> Optional[str]:
    h1 = re.search(r"^#\s+(.+)$", body, re.M)
    if h1:
        return h1.group(1).strip()
    if filename:
        stem = re.sub(r"\.(md|markdown|txt)$", "", filename.rsplit("/", 1)[-1], flags=re.I)
        return re.sub(r"[-_]+", " ", stem).strip().capitalize() or None
    return None


def build_doc(text: str, filename: Optional[str] = None, defaults: Optional[Dict[str, str]] = None,
              today: Optional[dt.date] = None) -> Doc:
    """Front matter in the file wins over form defaults; missing dates get sensible values.

    Uploads always start as drafts, whatever the file says: approval happens in the dashboard.
    """
    today = today or dt.date.today()
    if len(text) > MAX_DOC_CHARS:
        raise KnowledgeError(f"Document is too long ({len(text):,} characters; the limit is {MAX_DOC_CHARS:,}). Split it by topic.")
    meta, body = split_front_matter(text)
    merged = {k: v for k, v in (defaults or {}).items() if v not in (None, "")}
    merged.update({k: v for k, v in meta.items() if v not in (None, "")})

    title = (merged.get("title") or _title_from(body, filename) or "").strip()
    if not title:
        raise KnowledgeError("Give the document a title (front matter `title:`, a `# Heading`, or the title field).")
    if not body.strip():
        raise KnowledgeError("The document has no content.")
    audience = (merged.get("audience") or "internal").lower()
    if audience not in AUDIENCES:
        raise KnowledgeError("audience must be public or internal.")
    topic = (merged.get("topic") or "").lower() or None
    if topic and topic not in TOPICS:
        raise KnowledgeError(f"topic must be one of {', '.join(TOPICS)}.")
    updated = _date(merged.get("updated"), "updated") or today
    review_by = _date(merged.get("review_by"), "review_by") or (updated + dt.timedelta(days=REVIEW_DAYS))

    doc = Doc(title=title[:300], body=body, audience=audience, status="draft", topic=topic,
              owner=(merged.get("owner") or None), source=(merged.get("source") or None),
              updated=updated, review_by=review_by,
              extra={k: v for k, v in meta.items() if k not in META_KEYS})
    scan_secrets(doc.title + "\n" + doc.body)
    return doc


def scan_secrets(text: str) -> None:
    for pat, what in SECRET_PATTERNS:
        if pat.search(text):
            raise KnowledgeError(f"This looks like it contains {what}. Remove it: the knowledge base never stores credentials.")


def redact_secrets(text: str) -> str:
    """For quoted material that is only background: drop what looks like a credential, keep the rest."""
    for pat, _what in SECRET_PATTERNS:
        text = pat.sub("[redacted]", text)
    return text


ANSWER_NEEDED = "[ANSWER NEEDED]"
OWNER_NOTE = "[OWNER NOTE]"
_PLACEHOLDERS = (
    (ANSWER_NEEDED, "Replace [ANSWER NEEDED] with the answer before approving."),
    (OWNER_NOTE, "Delete the [OWNER NOTE] paragraph before approving: it's context for you, not for customers."),
    ("[DECIDE", "Replace every [DECIDE: ...] placeholder with your answer before approving."),
    ("DRAFT, UNCONFIRMED", "Remove the 'DRAFT, unconfirmed' text and check every fact before approving."),
)


def check_approvable(body: str) -> None:
    upper = body.upper()
    for marker, message in _PLACEHOLDERS:
        if marker in upper:
            raise KnowledgeError(message)


def gap_doc(question: str, topic: str = "support", audience: str = "public") -> Doc:
    """An open question (from a support draft or a person) as a draft for the owner to answer."""
    q = re.sub(r"\s+", " ", question).strip()
    if not q:
        raise KnowledgeError("The question is empty.")
    q = q if q.endswith("?") else q + "?"
    body = f"## {q}\n\n{ANSWER_NEEDED}\n"
    return build_doc(body, defaults={"title": q[:200], "topic": topic, "audience": audience,
                                     "source": "Knowledge gap raised by the support agent"})


def to_markdown(doc: Doc) -> str:
    """Front matter + body: the same file format as kb/*.md, for export to git."""
    lines = ["---"]
    for k, v in doc.meta().items():
        if v:
            lines.append(f'{k}: "{v}"' if k in ("title", "owner", "source") else f"{k}: {v}")
    lines.append("---")
    return "\n".join(lines) + "\n" + doc.body.strip() + "\n"


def content_hash(doc: Doc) -> str:
    return hashlib.sha256(to_markdown(doc).encode()).hexdigest()


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:80] or "doc"


def doc_path(doc: Doc, filename: Optional[str] = None) -> str:
    """Stable key, grouped by topic: pricing/plans-and-prices.md."""
    stem = slugify(re.sub(r"\.(md|markdown|txt)$", "", filename.rsplit("/", 1)[-1], flags=re.I)) if filename else slugify(doc.title)
    return f"{doc.topic or 'general'}/{stem}.md"


# ── Chunking ────────────────────────────────────────────────────────────────

def chunk(title: str, body: str, max_chars: int = MAX_CHARS) -> List[Tuple[str, str]]:
    """Split on H2/H3 headings, then paragraphs; each chunk keeps its heading breadcrumb."""
    sections: List[Tuple[str, str]] = []
    trail: List[str] = [title]
    buf: List[str] = []

    def flush() -> None:
        txt = "\n".join(buf).strip()
        if txt:
            sections.append((" > ".join(trail), txt))
        buf.clear()

    for line in body.splitlines():
        h = re.match(r"^(#{2,3})\s+(.*)$", line)
        if h:
            flush()
            level = len(h.group(1))
            trail[:] = trail[: level - 1] + [h.group(2).strip()]
        elif re.match(r"^#\s+", line) and not sections and not buf:
            continue                                   # the document's own H1 is already the title
        else:
            buf.append(line)
    flush()

    out: List[Tuple[str, str]] = []
    for heading, txt in sections:
        if len(txt) <= max_chars:
            out.append((heading, txt))
            continue
        cur = ""
        for para in re.split(r"\n\s*\n", txt):
            while len(para) > max_chars:               # one enormous paragraph: hard split
                if cur.strip():
                    out.append((heading, cur.strip()))
                    cur = ""
                out.append((heading, para[:max_chars].strip()))
                para = para[max_chars:]
            if cur and len(cur) + len(para) + 2 > max_chars:
                out.append((heading, cur.strip()))
                cur = ""
            cur += para + "\n\n"
        if cur.strip():
            out.append((heading, cur.strip()))
    return out


# ── Embeddings ──────────────────────────────────────────────────────────────

def embeddings_enabled() -> bool:
    return bool(os.getenv("OPENAI_API_KEY", "").strip())


async def embed(texts: List[str]) -> Optional[List[List[float]]]:
    """OpenAI embeddings, or None when no key is configured (search falls back to keywords)."""
    key = os.getenv("OPENAI_API_KEY", "").strip()
    if not key or not texts:
        return None
    import httpx

    out: List[List[float]] = []
    async with httpx.AsyncClient(timeout=60) as client:
        for i in range(0, len(texts), 96):
            resp = await client.post(
                "https://api.openai.com/v1/embeddings",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": EMBED_MODEL, "input": texts[i:i + 96]},
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Embeddings request failed ({resp.status_code})")
            out.extend(d["embedding"] for d in resp.json()["data"])
    return out


def vector_literal(v: List[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"
