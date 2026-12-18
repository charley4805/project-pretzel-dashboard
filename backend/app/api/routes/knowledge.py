"""Knowledge base (RAG) admin API: upload, review, approve, retire, search.

Mounted at /api/admin/knowledge behind the admin login. Uploads arrive as JSON
(the browser reads each file as text), so no multipart dependency is needed.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from app import auth
from app.knowledge import core, store
from app.knowledge.core import KnowledgeError

router = APIRouter()
logger = logging.getLogger(__name__)

MAX_FILES = 25


def _actor(session: dict) -> str:
    return session.get("sub") or "Operator"


async def _require_ready() -> None:
    st = await store.status()
    if not st["ready"]:
        raise HTTPException(status_code=503, detail=st["reason"] or "Knowledge base unavailable")


def _bad(exc: Exception) -> HTTPException:
    return HTTPException(status_code=422, detail=str(exc))


class Defaults(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Optional[str] = Field(None, max_length=300)
    audience: Optional[str] = Field(None, pattern="^(public|internal)$")
    topic: Optional[str] = Field(None, max_length=40)
    owner: Optional[str] = Field(None, max_length=200)
    source: Optional[str] = Field(None, max_length=500)
    review_by: Optional[str] = Field(None, max_length=10)


class UploadedFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, max_length=255)
    text: str = Field(..., max_length=core.MAX_DOC_CHARS + 5000)


class UploadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    files: List[UploadedFile] = Field(..., min_length=1, max_length=MAX_FILES)
    defaults: Defaults = Defaults()


class DocPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Optional[str] = Field(None, min_length=1, max_length=300)
    body: Optional[str] = Field(None, min_length=1, max_length=core.MAX_DOC_CHARS)
    audience: Optional[str] = Field(None, pattern="^(public|internal)$")
    topic: Optional[str] = Field(None, max_length=40)
    owner: Optional[str] = Field(None, max_length=200)
    source: Optional[str] = Field(None, max_length=500)
    review_by: Optional[str] = Field(None, max_length=10)
    approve: bool = False


class GapIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(..., min_length=3, max_length=1000)
    topic: str = Field("support", max_length=40)


@router.get("/status")
async def get_status():
    return await store.status()


@router.get("/documents")
async def list_documents(status: Optional[str] = Query(None, pattern="^(draft|approved|retired)$"),
                         q: Optional[str] = Query(None, max_length=200)):
    await _require_ready()
    return await store.list_docs(status, q)


@router.get("/documents/{doc_id}")
async def get_document(doc_id: int):
    await _require_ready()
    try:
        return await store.get_doc(doc_id)
    except store.NotFound:
        raise HTTPException(status_code=404, detail="Document not found")


@router.post("/upload")
async def upload(payload: UploadIn, session: dict = Depends(auth.require_admin)):
    """Each file becomes a draft. A file whose path already exists becomes that document's next version."""
    await _require_ready()
    defaults = payload.defaults.model_dump(exclude_none=True)
    results: List[Dict[str, Any]] = []
    for f in payload.files:
        label = f.name or (defaults.get("title") or "pasted text")
        if f.name and not f.name.lower().endswith((".md", ".markdown", ".txt")):
            results.append({"name": label, "ok": False, "error": "Only Markdown (.md) and text (.txt) files are supported."})
            continue
        try:
            # A title typed in the form names a single pasted document, not every file in a batch.
            per_file = defaults if len(payload.files) == 1 else {k: v for k, v in defaults.items() if k != "title"}
            doc = core.build_doc(f.text, filename=f.name, defaults=per_file)
            path = core.doc_path(doc, f.name)
            saved, outcome = await store.save_upload(doc, path, _actor(session))
            results.append({"name": label, "ok": True, "outcome": outcome, "id": saved["id"], "path": saved["path"],
                            "status": saved["status"], "version": saved["version"]})
        except KnowledgeError as exc:
            results.append({"name": label, "ok": False, "error": str(exc)})
        except Exception:
            logger.exception("knowledge upload failed for %s", label)
            results.append({"name": label, "ok": False, "error": "Couldn't save this file. Check the backend logs."})
    return {"results": results}


@router.put("/documents/{doc_id}")
async def update_document(doc_id: int, payload: DocPatch, session: dict = Depends(auth.require_admin)):
    await _require_ready()
    fields = payload.model_dump(exclude_none=True, exclude={"approve"})
    try:
        doc = await store.update(doc_id, fields, _actor(session)) if fields else await store.get_doc(doc_id)
        if payload.approve:
            doc = await store.approve(doc_id, _actor(session))
        return doc
    except store.NotFound:
        raise HTTPException(status_code=404, detail="Document not found")
    except KnowledgeError as exc:
        raise _bad(exc)


@router.post("/documents/{doc_id}/approve")
async def approve_document(doc_id: int, session: dict = Depends(auth.require_admin)):
    await _require_ready()
    try:
        return await store.approve(doc_id, _actor(session))
    except store.NotFound:
        raise HTTPException(status_code=404, detail="Document not found")
    except KnowledgeError as exc:
        raise _bad(exc)


@router.post("/documents/{doc_id}/retire")
async def retire_document(doc_id: int, session: dict = Depends(auth.require_admin)):
    await _require_ready()
    try:
        return await store.set_status(doc_id, "retired", _actor(session))
    except store.NotFound:
        raise HTTPException(status_code=404, detail="Document not found")


@router.post("/documents/{doc_id}/restore")
async def restore_document(doc_id: int, session: dict = Depends(auth.require_admin)):
    await _require_ready()
    try:
        return await store.set_status(doc_id, "draft", _actor(session))
    except store.NotFound:
        raise HTTPException(status_code=404, detail="Document not found")


@router.get("/search")
async def search(q: str = Query(..., min_length=1, max_length=2000),
                 audience: str = Query("public", pattern="^(public|internal)$"),
                 k: int = Query(6, ge=1, le=20)):
    await _require_ready()
    return await store.search(q, audience, k)


@router.post("/reindex")
async def reindex(session: dict = Depends(auth.require_admin)):
    await _require_ready()
    try:
        return await store.reindex(_actor(session))
    except KnowledgeError as exc:
        raise _bad(exc)


@router.post("/gaps")
async def add_gap(payload: GapIn, session: dict = Depends(auth.require_admin)):
    """A fact the support agent was missing, saved as a draft question for the owner to answer."""
    await _require_ready()
    try:
        doc = core.gap_doc(payload.question, topic=payload.topic if payload.topic in core.TOPICS else "support")
        saved, outcome = await store.save_upload(doc, f"gaps/{core.slugify(doc.title)}.md", _actor(session))
        return {**saved, "outcome": outcome}
    except KnowledgeError as exc:
        raise _bad(exc)


@router.post("/import-vault")
async def import_vault(session: dict = Depends(auth.require_admin)):
    """Copy the legacy Knowledge Vault in: confirmed answers are approved, the rest stay drafts."""
    await _require_ready()
    from app.knowledge import vault_import
    return await vault_import.run(_actor(session))
