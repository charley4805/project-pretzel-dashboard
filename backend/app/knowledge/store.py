"""Knowledge base storage: the `kb` schema in the Pretzel.io database.

Lifecycle:  upload/edit -> draft (never served) -> approve -> chunks built (served)
            -> retire (chunks deleted, never served) -> restore -> draft

Only `approve` builds chunks, so the search index holds approved documents and
nothing else. Every change is recorded in kb.document_versions with who did it.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import text

from app.knowledge import core
from app.knowledge.core import Doc, KnowledgeError

logger = logging.getLogger(__name__)

SCHEMA_HINT = "Run backend/sql/kb_schema.sql on the Pretzel.io database to create the kb schema."


class NotFound(KeyError):
    pass


def _session():
    from app.models.database import AsyncSessionLocal
    return AsyncSessionLocal()


# ── Status ──────────────────────────────────────────────────────────────────

async def status() -> Dict[str, Any]:
    out: Dict[str, Any] = {"ready": False, "reason": "", "embeddings": core.embeddings_enabled(),
                           "embedModel": core.EMBED_MODEL, "counts": {}, "chunks": 0, "unembedded": 0, "stale": 0}
    try:
        async with _session() as db:
            ok = (await db.execute(text(
                "select to_regclass('kb.documents') is not null and to_regclass('kb.chunks') is not null "
                "and to_regprocedure('kb.search(public.vector,text,text[],integer)') is not null"))).scalar()
            if not ok:
                out["reason"] = "The knowledge base tables don't exist yet. " + SCHEMA_HINT
                return out
            rows = (await db.execute(text("select status, count(*) from kb.documents group by status"))).fetchall()
            out["counts"] = {r[0]: r[1] for r in rows}
            out["chunks"], out["unembedded"] = (await db.execute(text(
                "select count(*), count(*) filter (where embedding is null) from kb.chunks"))).one()
            out["stale"] = (await db.execute(text(
                "select count(*) from kb.documents where status = 'approved' and review_by < current_date"))).scalar()
        out["ready"] = True
    except RuntimeError as exc:                       # DATABASE_URL not set
        out["reason"] = str(exc)
    except Exception as exc:
        logger.warning("knowledge status check failed: %s", exc)
        out["reason"] = f"Pretzel.io database unavailable ({type(exc).__name__})"
    return out


_READY: Dict[str, Any] = {"at": 0.0, "ok": False}


async def ready(max_age: float = 60.0) -> bool:
    """Cheap, cached check used on the support agent's hot path."""
    import time
    now = time.monotonic()
    if now - _READY["at"] > max_age:
        try:
            async with _session() as db:
                _READY["ok"] = bool((await db.execute(text(
                    "select to_regprocedure('kb.search(public.vector,text,text[],integer)') is not null"))).scalar())
        except Exception:
            _READY["ok"] = False
        _READY["at"] = now
    return _READY["ok"]


# ── Reads ───────────────────────────────────────────────────────────────────

_DOC_COLS = ("d.id, d.path, d.title, d.audience, d.status, d.topic, d.owner, d.source, d.updated, d.review_by, "
             "d.version, d.created_by, d.approved_by, d.approved_at, d.created_at, d.updated_at, d.ingested_at")


def _row(r) -> Dict[str, Any]:
    m = dict(r._mapping)
    for k, v in list(m.items()):
        if isinstance(v, (dt.date, dt.datetime)):
            m[k] = v.isoformat()
    rb = r._mapping.get("review_by")
    m["stale"] = bool(m.get("status") == "approved" and rb and rb < dt.date.today())
    return m


async def list_docs(status: Optional[str] = None, q: Optional[str] = None) -> List[Dict[str, Any]]:
    where, params = ["true"], {}
    if status:
        where.append("d.status = :status")
        params["status"] = status
    if q:
        where.append("(d.title ilike :q or d.path ilike :q or d.body ilike :q)")
        params["q"] = f"%{q}%"
    async with _session() as db:
        rows = (await db.execute(text(
            f"select {_DOC_COLS}, length(d.body) as chars, "
            "(select count(*) from kb.chunks c where c.doc_id = d.id) as chunks "
            f"from kb.documents d where {' and '.join(where)} "
            "order by case d.status when 'draft' then 0 when 'approved' then 1 else 2 end, d.updated_at desc"),
            params)).fetchall()
    return [_row(r) for r in rows]


async def get_doc(doc_id: int) -> Dict[str, Any]:
    async with _session() as db:
        r = (await db.execute(text(f"select {_DOC_COLS}, d.body from kb.documents d where d.id = :id"),
                              {"id": doc_id})).first()
        if r is None:
            raise NotFound(doc_id)
        versions = (await db.execute(text(
            "select version, action, actor, title, at from kb.document_versions where doc_id = :id order by id desc limit 30"),
            {"id": doc_id})).fetchall()
        chunks = (await db.execute(text(
            "select ord, heading, length(content) as chars, embedding is not null as embedded "
            "from kb.chunks where doc_id = :id order by ord"), {"id": doc_id})).fetchall()
    doc = _row(r)
    doc["versions"] = [_row(v) for v in versions]
    doc["chunkList"] = [dict(c._mapping) for c in chunks]
    doc["markdown"] = core.to_markdown(_as_doc(doc))
    return doc


def _as_doc(m: Dict[str, Any]) -> Doc:
    def d(v):
        return dt.date.fromisoformat(v[:10]) if isinstance(v, str) and v else v
    return Doc(title=m["title"], body=m.get("body") or "", audience=m["audience"], status=m["status"],
               topic=m.get("topic"), owner=m.get("owner"), source=m.get("source"),
               updated=d(m.get("updated")), review_by=d(m.get("review_by")))


async def _version(db, doc_id: int, version: int, action: str, actor: Optional[str], doc: Doc) -> None:
    await db.execute(text(
        "insert into kb.document_versions (doc_id, version, action, actor, title, meta, body) "
        "values (:d, :v, :a, :actor, :t, cast(:m as jsonb), :b)"),
        {"d": doc_id, "v": version, "a": action, "actor": actor, "t": doc.title,
         "m": json.dumps(doc.meta()), "b": doc.body})


# ── Writes ──────────────────────────────────────────────────────────────────

async def save_upload(doc: Doc, path: str, actor: Optional[str], action: str = "uploaded") -> Tuple[Dict[str, Any], str]:
    """Insert a new draft, or record a new draft version of the document at `path`.

    Returns (doc, outcome): "created", "updated" or "unchanged". Uploading a file
    whose path already exists replaces its text and takes it back to draft: the
    served version comes down until it is approved again.
    """
    h = core.content_hash(doc)
    async with _session() as db:
        existing = (await db.execute(text(
            "select id, content_hash, version, status from kb.documents where path = :p"), {"p": path})).first()
        if existing and existing.content_hash == h and existing.status != "retired":
            return await get_doc(existing.id), "unchanged"
        params = {"p": path, "t": doc.title, "a": doc.audience, "topic": doc.topic, "o": doc.owner, "s": doc.source,
                  "u": doc.updated, "r": doc.review_by, "b": doc.body, "h": h, "actor": actor}
        if existing:
            version = existing.version + 1
            await db.execute(text("delete from kb.chunks where doc_id = :id"), {"id": existing.id})
            await db.execute(text(
                "update kb.documents set title=:t, audience=:a, status='draft', topic=:topic, owner=:o, source=:s, "
                "updated=:u, review_by=:r, body=:b, content_hash=:h, version=:v, approved_by=null, approved_at=null, "
                "ingested_at=null, updated_at=now() where id=:id"), {**params, "v": version, "id": existing.id})
            doc_id, outcome = existing.id, "updated"
        else:
            version = 1
            doc_id = (await db.execute(text(
                "insert into kb.documents (path, title, audience, status, topic, owner, source, updated, review_by, body, "
                "content_hash, version, created_by) values (:p, :t, :a, 'draft', :topic, :o, :s, :u, :r, :b, :h, 1, :actor) "
                "returning id"), params)).scalar()
            outcome = "created"
        await _version(db, doc_id, version, action, actor, doc)
        await db.commit()
    return await get_doc(doc_id), outcome


async def update(doc_id: int, fields: Dict[str, Any], actor: Optional[str]) -> Dict[str, Any]:
    """Edit text or metadata. Any change takes the document back to draft."""
    current = await get_doc(doc_id)
    merged = {**{k: current.get(k) for k in core.META_KEYS}, "body": current["body"]}
    merged.update({k: v for k, v in fields.items() if v is not None})
    text_in = core.to_markdown(Doc(title=str(merged["title"]), body=str(merged["body"]),
                                   audience=merged["audience"], topic=merged.get("topic"),
                                   owner=merged.get("owner"), source=merged.get("source"),
                                   updated=_d(merged.get("updated")), review_by=_d(merged.get("review_by"))))
    doc = core.build_doc(text_in)
    if fields.get("body") is not None or fields.get("title") is not None:
        doc.updated = dt.date.today()                 # the facts changed today
    saved, _ = await save_upload(doc, current["path"], actor, action="edited")
    return saved


def _d(v) -> Optional[dt.date]:
    if isinstance(v, dt.date):
        return v
    return dt.date.fromisoformat(v[:10]) if v else None


# Bumped whenever what is served changes, so cached expert verdicts are asked again.
revision = 0


async def approve(doc_id: int, actor: Optional[str]) -> Dict[str, Any]:
    """Build the served chunks (with embeddings when a key is set) and mark the document approved."""
    current = await get_doc(doc_id)
    if current["status"] == "retired":
        raise KnowledgeError("Restore the document before approving it.")
    doc = _as_doc(current)
    core.scan_secrets(doc.title + "\n" + doc.body)
    core.check_approvable(doc.body)
    chunks = core.chunk(doc.title, doc.body)
    if not chunks:
        raise KnowledgeError("The document has no content to index.")
    try:
        vectors = await core.embed([f"{h}\n{t}" for h, t in chunks])
    except Exception as exc:
        logger.warning("embedding failed during approve: %s", exc)
        raise KnowledgeError("Couldn't create embeddings (OpenAI request failed). Nothing was changed; try again.") from exc
    async with _session() as db:
        await db.execute(text("delete from kb.chunks where doc_id = :id"), {"id": doc_id})
        for i, (heading, content) in enumerate(chunks):
            await db.execute(text(
                "insert into kb.chunks (doc_id, ord, heading, content, embedding) "
                "values (:d, :o, :h, :c, cast(:e as public.vector))"),
                {"d": doc_id, "o": i, "h": heading, "c": content,
                 "e": core.vector_literal(vectors[i]) if vectors else None})
        version = current["version"] + 1
        await db.execute(text(
            "update kb.documents set status='approved', approved_by=:a, approved_at=now(), ingested_at=now(), "
            "version=:v, updated_at=now() where id=:id"), {"a": actor, "v": version, "id": doc_id})
        doc.status = "approved"
        await _version(db, doc_id, version, "approved", actor, doc)
        await db.commit()
    global revision
    revision += 1
    return await get_doc(doc_id)


async def set_status(doc_id: int, status: str, actor: Optional[str]) -> Dict[str, Any]:
    """retire (unserve) or restore (back to draft)."""
    current = await get_doc(doc_id)
    if status not in ("retired", "draft"):
        raise KnowledgeError("Unknown status change.")
    if current["status"] == status:
        return current
    doc = _as_doc(current)
    doc.status = status
    async with _session() as db:
        await db.execute(text("delete from kb.chunks where doc_id = :id"), {"id": doc_id})
        version = current["version"] + 1
        await db.execute(text(
            "update kb.documents set status=:s, version=:v, ingested_at=null, updated_at=now(), "
            "approved_by=case when :s = 'retired' then approved_by else null end, "
            "approved_at=case when :s = 'retired' then approved_at else null end where id=:id"),
            {"s": status, "v": version, "id": doc_id})
        await _version(db, doc_id, version, "retired" if status == "retired" else "restored", actor, doc)
        await db.commit()
    global revision
    revision += 1
    return await get_doc(doc_id)


async def reindex(actor: Optional[str] = None) -> Dict[str, int]:
    """Embed approved chunks that have no embedding yet (e.g. approved before a key was set)."""
    if not core.embeddings_enabled():
        raise KnowledgeError("Set OPENAI_API_KEY on the dashboard backend to turn on semantic search.")
    async with _session() as db:
        rows = (await db.execute(text(
            "select id, heading, content from kb.chunks where embedding is null order by id limit 2000"))).fetchall()
        if not rows:
            return {"embedded": 0}
        vectors = await core.embed([f"{r.heading}\n{r.content}" for r in rows])
        for r, v in zip(rows, vectors or []):
            await db.execute(text("update kb.chunks set embedding = cast(:e as public.vector) where id = :id"),
                             {"e": core.vector_literal(v), "id": r.id})
        await db.commit()
    return {"embedded": len(rows)}


# ── Search ──────────────────────────────────────────────────────────────────

async def search(query: str, audience: str = "public", k: int = 6) -> Dict[str, Any]:
    """Approved documents only (enforced in kb.search). public -> public docs; internal -> both."""
    query = (query or "").strip()[:2000]
    if not query:
        return {"results": [], "mode": "none"}
    audiences = ["public"] if audience == "public" else ["public", "internal"]
    vector = None
    mode = "keyword"
    if core.embeddings_enabled():
        try:
            v = await core.embed([query])
            vector = core.vector_literal(v[0]) if v else None
            mode = "hybrid" if vector else "keyword"
        except Exception as exc:                      # keyword search still works without the embedding
            logger.warning("query embedding failed, keyword search only: %s", exc)
    async with _session() as db:
        rows = (await db.execute(text(
            "select doc_id, path, title, heading, content, audience, updated, review_by, score "
            "from kb.search(cast(:e as public.vector), :q, cast(:a as text[]), :k)"),
            {"e": vector, "q": query, "a": audiences, "k": max(1, min(k, 20))})).fetchall()
    results = []
    for r in rows:
        m = dict(r._mapping)
        m["stale"] = bool(m["review_by"] and m["review_by"] < dt.date.today())
        for key in ("updated", "review_by"):
            m[key] = m[key].isoformat() if m[key] else None
        results.append(m)
    return {"results": results, "mode": mode}


async def corpus(audience: str = "public") -> List[Dict[str, Any]]:
    """Every approved chunk the audience may see, in document order (for full-context reading)."""
    audiences = ["public"] if audience == "public" else ["public", "internal"]
    async with _session() as db:
        rows = (await db.execute(text(
            "select d.id as doc_id, d.path, d.title, d.audience, d.review_by, c.heading, c.content "
            "from kb.chunks c join kb.documents d on d.id = c.doc_id "
            "where d.status = 'approved' and d.audience = any(cast(:a as text[])) "
            "order by d.path, c.ord"), {"a": audiences})).fetchall()
    out = []
    for r in rows:
        m = dict(r._mapping)
        m["stale"] = bool(m["review_by"] and m["review_by"] < dt.date.today())
        m["review_by"] = m["review_by"].isoformat() if m["review_by"] else None
        out.append(m)
    return out


async def matching_drafts(query: str, limit: int = 3) -> List[Dict[str, Any]]:
    """Drafts (unapproved answers or open questions) that look related: shown, never used."""
    async with _session() as db:
        rows = (await db.execute(text(
            "select id, title from kb.documents where status = 'draft' and "
            "to_tsvector('english', title || ' ' || body) @@ "
            "websearch_to_tsquery('english', regexp_replace(trim(:q), '\\s+', ' or ', 'g')) "
            "order by ts_rank_cd(to_tsvector('english', title || ' ' || body), "
            "websearch_to_tsquery('english', regexp_replace(trim(:q), '\\s+', ' or ', 'g'))) desc limit :n"),
            {"q": query[:2000], "n": limit})).fetchall()
    return [{"id": r.id, "title": r.title} for r in rows]
