"""The product expert over HTTP (/api/expert/ask, /check) and MCP (/api/expert/mcp).

Outside /api/admin: agents authenticate with an expert key (app/expert/access.py); a
signed-in admin also works on the REST routes. The MCP endpoint is stateless Streamable
HTTP (JSON replies, POST only) and accepts keys only, never the session cookie.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents import store
from app.agents.llm import AgentRuntimeError
from app.expert import access, service

router = APIRouter()
logger = logging.getLogger(__name__)

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")


class AskIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(..., min_length=3, max_length=4000)
    audience: Optional[Literal["public", "internal"]] = None
    context: str = Field("", max_length=8000, description="What you are doing; never treated as product fact")


class CheckIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    draft: str = Field(..., min_length=3, max_length=20000, description="The text or planned action to check")
    kind: str = Field("action", max_length=40, description="e.g. social post, email, support reply, code change")
    audience: Optional[Literal["public", "internal"]] = None
    context: str = Field("", max_length=8000)


async def _run(tool: str, body: BaseModel, level: str) -> Dict[str, Any]:
    args = body.model_dump()
    args["audience"] = access.resolve_audience(level, args["audience"])
    access.spend(level)
    try:
        if tool == "ask":
            out = await service.ask(args.pop("question"), **args)
            outcome = out["status"]
        else:
            out = await service.check(args.pop("draft"), **args)
            outcome = out["verdict"]
    except AgentRuntimeError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    # What was asked is not logged: it can hold customer details.
    line = f"{level} key, {out['audience']} audience: {outcome}"
    logger.info("product expert %s: %s", tool, line)
    # The feed holds only 200 entries: routine calls must not push other agents' work out of it.
    if tool == "check" and outcome != "aligned":
        store.log_activity("or-1", "Product expert: check", line, None, "sky")
    return out


@router.post("/ask")
async def ask(body: AskIn, level: str = Depends(access.require_caller)):
    return await _run("ask", body, level)


@router.post("/check")
async def check(body: CheckIn, level: str = Depends(access.require_caller)):
    return await _run("check", body, level)


# ── MCP ─────────────────────────────────────────────────────────────────────

_MODELS = {"ask_product_expert": ("ask", AskIn), "check_alignment": ("check", CheckIn)}
_DESCRIPTIONS = {
    "ask_product_expert": "Ask anything about Project Pretzel, Pretzel.io or Pretzel Knot. Answers come only from "
                          "approved sources, with citations. status=unknown means do not guess.",
    "check_alignment": "Before you publish, send, or change something, check it fits Project Pretzel. Proceed "
                       "only on verdict=aligned; otherwise fix the listed issues or ask a person.",
}


def _tools():
    return [{"name": name, "description": _DESCRIPTIONS[name], "inputSchema": cls.model_json_schema(),
             "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}}
            for name, (_, cls) in _MODELS.items()]


def _tool_error(text: str) -> Dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


async def _call_tool(params: Dict[str, Any], level: str) -> Optional[Dict[str, Any]]:
    entry = _MODELS.get(params.get("name"))
    if not entry:
        return None
    tool, cls = entry
    try:
        out = await _run(tool, cls.model_validate(params.get("arguments") or {}), level)
    except ValidationError as exc:
        return _tool_error("Invalid arguments: " + "; ".join(
            f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()))
    except HTTPException as exc:
        return _tool_error(str(exc.detail))
    return {"content": [{"type": "text", "text": service_json(out)}], "structuredContent": out, "isError": False}


def service_json(out: Dict[str, Any]) -> str:
    import json
    return json.dumps(out, ensure_ascii=False)


@router.post("/mcp")
async def mcp(request: Request):
    level = access.level_for_key(request)
    if not level:
        return JSONResponse({"error": "A product expert key is required"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})
    try:
        msg = await request.json()
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                            status_code=400)
    if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32600, "message": "Invalid request"}}, status_code=400)
    if "id" not in msg:                       # a notification: nothing to answer
        return Response(status_code=202)
    method, params = msg["method"], msg.get("params") or {}
    result, error = None, None
    if not isinstance(params, dict):
        error = {"code": -32602, "message": "params must be an object"}
    elif method == "initialize":
        wanted = params.get("protocolVersion")
        result = {"protocolVersion": wanted if wanted in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "pretzel-product-expert", "version": "1.0.0"},
                  "instructions": "The authority on Project Pretzel. Ask before stating product facts and check "
                                  "drafts before they go out."}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": _tools()}
    elif method == "tools/call":
        result = await _call_tool(params, level)
        if result is None:
            error = {"code": -32602, "message": "Unknown tool"}
    else:
        error = {"code": -32601, "message": "Method not found"}
    return {"jsonrpc": "2.0", "id": msg["id"], **({"error": error} if error else {"result": result})}
