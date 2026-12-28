"""Contractor license and insurance review. The data and the decisions live in PretzelKnot."""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app import auth
from app.knot import knot_get, knot_post

router = APIRouter()


class Decision(BaseModel):
    kind: Literal["license", "insurance"]
    subject_id: str = Field(..., max_length=64)
    snapshot: str = Field(..., max_length=4000)
    approve: bool
    reason: str = Field("", max_length=1000)
    expires_at: Optional[date] = None  # licenses: the last day it is valid; Knot uses one year if absent


@router.get("")
async def queue() -> dict:
    data, reason = await knot_get("/api/admin/verifications", timeout=15.0)
    if data is None:
        return {"connected": False, "reason": reason}
    return {"connected": True, **data}


@router.post("/decision")
async def decide(body: Decision, admin: dict = Depends(auth.require_admin)) -> dict:
    if not body.approve and not body.reason.strip():
        raise HTTPException(status_code=422, detail="A reason is required to reject")
    status, data = await knot_post("/api/admin/verifications/decision", {
        "kind": body.kind,
        "subjectId": body.subject_id,
        "snapshot": body.snapshot,
        "approve": body.approve,
        "reason": body.reason.strip() or None,
        "expiresAt": body.expires_at.isoformat() if body.expires_at else None,
        # Taken from the session, never from the request body, so the audit trail can be trusted.
        "reviewer": admin.get("sub") or admin.get("email") or "admin",
    })
    if status == 200:
        return data
    message = data.get("error") if isinstance(data, dict) else None
    # Never pass Knot's 401 through: the dashboard would read it as the admin's session expiring.
    raise HTTPException(status_code=502 if status in (401, 403) else status,
                        detail=message or f"PretzelKnot returned HTTP {status}")
