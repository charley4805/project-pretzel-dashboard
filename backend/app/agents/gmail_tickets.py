"""
Gmail as the support console's ticket source.

Each Gmail thread that matches GMAIL_SUPPORT_QUERY becomes one conversation in
store.CONVERSATIONS (id "gm-<threadId>"). Gmail is the only ticket source: with
it unconfigured or failing, the console is empty and says why.

    sync     threads.list (one call) -> threads.get only for threads whose
             historyId changed -> parsed off the event loop, applied on it
    reply    messages.send on the same thread, with In-Reply-To/References,
             so the customer sees a normal reply in their mail client
    status   resolved / escalated is ours, not Gmail's: kept in a small JSON
             file next to the agent settings so it survives redeploys

Scopes: reading needs gmail.readonly. Sending needs gmail.send, which has to be
granted when the refresh token is minted (it can't be added later). With a
read-only token, sync works and send fails with a clear message; /support/source
reports canSend so the console can say so up front.

Env:
    GMAIL_CLIENT_ID / GMAIL_CLIENT_SECRET / GMAIL_REFRESH_TOKEN   (required)
    GMAIL_SUPPORT_QUERY      Gmail search for tickets (default: _DEFAULT_QUERY)
    GMAIL_SUPPORT_MAX        threads to mirror, newest first (default 50)
    GMAIL_SYNC_SECONDS       min seconds between automatic syncs (default 60)
    GMAIL_SUPPORT_FROM       From header for replies, e.g. a verified send-as alias
    GMAIL_SUPPORT_ADDRESSES  extra comma-separated addresses that count as "us"
    SUPPORT_STATE_PATH       status file (default: <dir of AGENT_CONFIG_PATH>/support-state.json)
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import html
import json
import logging
import os
import re
import threading
import time
from email.message import EmailMessage
from email.utils import getaddresses, parseaddr
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.agents import store

logger = logging.getLogger(__name__)

REQUIRED_ENV = ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN")
SEND_SCOPES = {"https://www.googleapis.com/auth/gmail.send", "https://www.googleapis.com/auth/gmail.modify",
               "https://www.googleapis.com/auth/gmail.compose", "https://mail.google.com/"}
# Mail to the support alias is always a ticket; elsewhere in the inbox only mail
# whose subject reads like a support request. Override with GMAIL_SUPPORT_QUERY.
# Threads the sales agent started are never tickets (see outreach_threads).
_DEFAULT_QUERY = ("in:inbox newer_than:30d "
                  "(to:support@projectpretzel.org OR subject:support OR subject:help OR subject:issue "
                  "OR subject:bug OR subject:problem OR subject:refund OR subject:cancel OR subject:billing "
                  "OR subject:login OR subject:password)")
ID_PREFIX = "gm-"
MAX_MESSAGE_CHARS = 4000  # long emails stay readable and keep the agent's prompt bounded

_URGENT = re.compile(
    r"\b(urgent|asap|emergency|outage|down|broken|can'?t (log ?in|sign ?in|access)|cannot (log ?in|access)|"
    r"locked out|lost access|charged twice|double charged|payment failed|data loss)\b",
    re.I,
)

# What the API and console read. Mutated only on the event loop.
STATUS: Dict[str, Any] = {
    "configured": False,
    "connected": False,
    "account": None,
    "query": None,
    "lastSyncAt": None,
    "lastError": None,
    "canSend": None,  # None = not known yet
    "threadCount": 0,
}

_META: Dict[str, Dict[str, Any]] = {}      # threadId -> parsed thread (headers we need to reply)
# Gmail thread ids of cold-outreach emails (set by sales_ops): replies to those
# are sales conversations and stay out of the support console.
outreach_threads: set = set()
_SENT_BY: Dict[str, str] = {}              # Gmail message id -> console agent name, for replies we sent
_state: Dict[str, Dict[str, Any]] = {}     # threadId -> {"status", "since"}; persisted
_state_loaded = False
_state_lock = threading.Lock()
_sync_lock: Optional[asyncio.Lock] = None
_last_sync = 0.0
_scopes_checked = 0.0
_creds = None


# ── Config ────────────────────────────────────────────────

def configured() -> bool:
    return all(os.getenv(k) for k in REQUIRED_ENV)


def query() -> str:
    return os.getenv("GMAIL_SUPPORT_QUERY", "").strip() or _DEFAULT_QUERY


def _max_threads() -> int:
    try:
        return max(1, min(int(os.getenv("GMAIL_SUPPORT_MAX", "50")), 200))
    except ValueError:
        return 50


def _sync_interval() -> float:
    try:
        return max(10.0, float(os.getenv("GMAIL_SYNC_SECONDS", "60")))
    except ValueError:
        return 60.0


def is_gmail(conv_id: str) -> bool:
    return str(conv_id).startswith(ID_PREFIX)


def _thread_id(conv_id: str) -> str:
    return str(conv_id)[len(ID_PREFIX):]


# ── Status persistence ────────────────────────────────────

def _state_path() -> Optional[Path]:
    explicit = os.getenv("SUPPORT_STATE_PATH", "").strip()
    if explicit:
        return Path(explicit)
    cfg = os.getenv("AGENT_CONFIG_PATH", "").strip()
    return Path(cfg).parent / "support-state.json" if cfg else None


def _load_state() -> None:
    global _state_loaded
    if _state_loaded:
        return
    _state_loaded = True
    path = _state_path()
    if path is None or not path.exists():
        return
    try:
        raw = json.loads(path.read_text())
        _state.update({k: v for k, v in raw.get("threads", {}).items() if isinstance(v, dict)})
    except (OSError, ValueError) as exc:
        logger.warning(f"Ignoring unreadable support state at {path}: {exc}")


def _save_state() -> None:
    path = _state_path()
    if path is None:
        return
    with _state_lock:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"version": 1, "threads": _state}))
            tmp.replace(path)
        except OSError as exc:
            logger.error(f"Could not persist support state to {path}: {exc}")


# ── Gmail client (blocking; call from a worker thread) ────

def _credentials():
    """One Credentials object per process, so the access token is reused until it expires.

    No scopes are passed: the refresh then returns a token with every scope the
    refresh token was granted, so a token minted with gmail.send can send.
    """
    global _creds
    if _creds is None:
        from google.oauth2.credentials import Credentials
        _creds = Credentials(
            token=None,
            refresh_token=os.getenv("GMAIL_REFRESH_TOKEN"),
            client_id=os.getenv("GMAIL_CLIENT_ID"),
            client_secret=os.getenv("GMAIL_CLIENT_SECRET"),
            token_uri="https://oauth2.googleapis.com/token",
        )
    return _creds


def _build_service():
    from googleapiclient.discovery import build
    return build("gmail", "v1", credentials=_credentials(), cache_discovery=False)


def _granted_scopes() -> Optional[set]:
    """Ask Google which scopes the current access token carries (None if unknown)."""
    try:
        import requests
        token = _credentials().token
        if not token:
            return None
        resp = requests.post("https://oauth2.googleapis.com/tokeninfo", data={"access_token": token}, timeout=10)
        if resp.ok:
            return set(resp.json().get("scope", "").split())
    except Exception as exc:  # informational only
        logger.info(f"Could not read Gmail token scopes: {exc}")
    return None


# ── Parsing ───────────────────────────────────────────────

def _b64decode(data: str) -> str:
    raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
    return raw.decode("utf-8", errors="replace")


def _html_to_text(body: str) -> str:
    body = re.sub(r"(?is)<(script|style|head).*?</\1>", "", body)
    body = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>", "\n", body)
    body = re.sub(r"(?i)<blockquote.*", "", body, flags=re.S)  # quoted history in HTML replies
    return html.unescape(re.sub(r"<[^>]+>", "", body))


def _extract_body(payload: Dict[str, Any]) -> str:
    plain: List[str] = []
    rich: List[str] = []

    def walk(part: Dict[str, Any]) -> None:
        mime = part.get("mimeType", "")
        data = (part.get("body") or {}).get("data")
        if part.get("filename"):
            return  # attachment
        if data and mime == "text/plain":
            plain.append(_b64decode(data))
        elif data and mime == "text/html":
            rich.append(_html_to_text(_b64decode(data)))
        for child in part.get("parts") or []:
            walk(child)

    walk(payload)
    return "\n".join(plain) if plain else "\n".join(rich)


_QUOTE_MARKERS = [
    re.compile(r"^On [^\n]{4,200}(\n[^\n]{0,120})?wrote:\s*$", re.M),  # Gmail / Apple Mail (may wrap once)
    re.compile(r"^-{2,}\s*Original Message\s*-{2,}", re.M | re.I),
    re.compile(r"^_{10,}\s*$", re.M),                        # Outlook separator
    re.compile(r"^From: .+\n(Sent|Date): ", re.M),           # Outlook header block
]


def strip_quoted(text: str) -> str:
    """Keep what the sender wrote in this message, not the history it quotes."""
    text = text.replace("\r\n", "\n")
    cut = len(text)
    for marker in _QUOTE_MARKERS:
        m = marker.search(text)
        if m and m.start() < cut:
            cut = m.start()
    lines = [ln for ln in text[:cut].split("\n") if not ln.lstrip().startswith(">")]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if len(out) > MAX_MESSAGE_CHARS:
        out = out[:MAX_MESSAGE_CHARS].rstrip() + "\n[…trimmed]"
    return out


def _stamp(ms: int) -> str:
    ts = dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc)
    if ts.date() == store.now().date():
        return store.clock(ts)
    return f"{ts.strftime('%b')} {ts.day}, {store.clock(ts)}"


def parse_thread(thread: Dict[str, Any], own: set) -> Optional[Dict[str, Any]]:
    """Gmail thread (format=full) -> the fields a conversation needs. None if nothing to show."""
    msgs = []
    for m in thread.get("messages", []):
        headers = {h["name"].lower(): h["value"] for h in (m.get("payload") or {}).get("headers", [])}
        name, addr = parseaddr(headers.get("from", ""))
        labels = m.get("labelIds") or []
        if "DRAFT" in labels:
            continue
        ours = "SENT" in labels or addr.lower() in own
        body = strip_quoted(_extract_body(m.get("payload") or {})) or html.unescape(m.get("snippet", ""))
        msgs.append({
            "id": m["id"],
            "ours": ours,
            "name": name or addr,
            "addr": addr.lower(),
            "replyTo": parseaddr(headers.get("reply-to", ""))[1].lower(),
            "to": [a.lower() for _, a in getaddresses([headers.get("to", "")]) if a],
            "subject": headers.get("subject", ""),
            "messageId": headers.get("message-id", ""),
            "references": headers.get("references", ""),
            "ms": int(m.get("internalDate", "0")),
            "body": body,
        })
    msgs.sort(key=lambda x: x["ms"])
    customer_msgs = [m for m in msgs if not m["ours"]]
    if not customer_msgs:
        return None
    first = customer_msgs[0]
    return {
        "threadId": thread["id"],
        "historyId": thread.get("historyId"),
        "subject": next((m["subject"] for m in msgs if m["subject"]), "(no subject)"),
        "customerName": first["name"],
        "customerEmail": first["replyTo"] or first["addr"],
        "messages": msgs,
    }


def fetch(known_history: Dict[str, Optional[str]]) -> Dict[str, Any]:
    """Blocking. List matching threads and fetch the ones that changed since the last sync."""
    service = _build_service()
    account = service.users().getProfile(userId="me").execute().get("emailAddress", "")
    own = {account.lower()} | {a.strip().lower() for a in os.getenv("GMAIL_SUPPORT_ADDRESSES", "").split(",") if a.strip()}
    listed = service.users().threads().list(userId="me", q=query(), maxResults=_max_threads()).execute()
    order: List[str] = []
    changed: Dict[str, Optional[Dict[str, Any]]] = {}
    for item in listed.get("threads", []):
        tid = item["id"]
        order.append(tid)
        if tid in known_history and known_history[tid] == item.get("historyId"):
            continue
        thread = service.users().threads().get(userId="me", id=tid, format="full").execute()
        changed[tid] = parse_thread(thread, own)
    # The token's scopes only change when someone re-mints it; check hourly, not every sync.
    global _scopes_checked
    scopes = None
    if STATUS["canSend"] is None or time.monotonic() - _scopes_checked > 3600:
        scopes = _granted_scopes()
        _scopes_checked = time.monotonic()
    return {"account": account, "order": order, "changed": changed, "scopes": scopes}


# ── Applying a sync to the store (event loop only) ────────

def _priority(meta: Dict[str, Any]) -> str:
    text = meta["subject"] + " " + " ".join(m["body"][:500] for m in meta["messages"] if not m["ours"])
    return "high" if _URGENT.search(text) else "medium"


def _carry_notes(old: List[Dict[str, Any]], new: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep console notes (escalations, agent flags) that Gmail doesn't know about, in place."""
    gmail_ids = {m["id"] for m in new}
    anchor, notes = None, []
    for m in old:
        if m["id"] in gmail_ids:
            anchor = m["id"]
        elif m.get("type") == "system":
            notes.append((anchor, m))
    if not notes:
        return new
    out: List[Dict[str, Any]] = []
    for anchor_id, note in notes:
        if anchor_id is None:
            out.append(note)
    for m in new:
        out.append(m)
        out.extend(note for anchor_id, note in notes if anchor_id == m["id"])
    return out


def build_conversation(meta: Dict[str, Any], current_status: Optional[str] = None,
                       old_messages: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    tid = meta["threadId"]
    msgs = meta["messages"]
    last_customer_ms = max(m["ms"] for m in msgs if not m["ours"])
    last_ours_ms = max((m["ms"] for m in msgs if m["ours"]), default=0)

    # Statuses set elsewhere (the runtime's auto-escalation) become durable overrides.
    if current_status in ("escalated", "resolved") and tid not in _state:
        _state[tid] = {"status": current_status, "since": last_customer_ms}
        _save_state()
    override = _state.get(tid)
    if override and override.get("status") == "resolved" and last_customer_ms > override.get("since", 0):
        _state.pop(tid, None)  # the customer wrote again: reopen
        _save_state()
        override = None
    status = override["status"] if override else ("waiting" if msgs[-1]["ours"] else "active")
    unread = 0 if status == "resolved" else sum(1 for m in msgs if not m["ours"] and m["ms"] > last_ours_ms)

    messages = [{
        "id": f"{tid}-subject",
        "type": "system",
        "content": f"Email · {meta['subject']}",
        "timestamp": _stamp(msgs[0]["ms"]),
    }]
    for m in msgs:
        entry = {"id": m["id"], "type": "agent" if m["ours"] else "customer", "content": m["body"],
                 "timestamp": _stamp(m["ms"]),
                 "at": dt.datetime.fromtimestamp(m["ms"] / 1000, tz=dt.timezone.utc).isoformat()}
        if m["ours"]:
            entry["agentName"] = _SENT_BY.get(m["id"], m["name"] or "Support")
        messages.append(entry)

    last = msgs[-1]
    return {
        "id": ID_PREFIX + tid,
        "userName": meta["customerName"] or meta["customerEmail"],
        "email": meta["customerEmail"],
        "plan": "Unknown",
        "status": status,
        "priority": _priority(meta),
        "tags": ["Email"],
        "unread": unread,
        "ticketNumber": "#" + tid[-6:].upper(),
        "subject": meta["subject"],
        "lastMessage": (last["body"] or "").replace("\n", " ")[:80],
        "updatedAt": dt.datetime.fromtimestamp(last["ms"] / 1000, tz=dt.timezone.utc),
        "messages": _carry_notes(old_messages or [], messages),
        "source": "gmail",
    }


def apply(result: Dict[str, Any]) -> None:
    _load_state()
    for tid, meta in result["changed"].items():
        if meta is None:
            _META.pop(tid, None)
        else:
            _META[tid] = meta
    keep = {tid for tid in result["order"] if tid in _META and tid not in outreach_threads}
    for tid in list(_META):
        if tid not in keep:
            _META.pop(tid)

    # Threads that left the query leave the console.
    for cid in [cid for cid in store.CONVERSATIONS if is_gmail(cid)]:
        if not (is_gmail(cid) and _thread_id(cid) in keep):
            store.CONVERSATIONS.pop(cid)
    for tid in keep:
        cid = ID_PREFIX + tid
        existing = store.CONVERSATIONS.get(cid)
        if existing is not None and tid not in result["changed"]:
            continue  # unchanged in Gmail: keep the console's view (status, notes) as is
        store.CONVERSATIONS[cid] = build_conversation(
            _META[tid], existing and existing.get("status"), existing and existing.get("messages"))

    scopes = result.get("scopes")
    STATUS.update(
        connected=True,
        account=result["account"],
        lastSyncAt=store.now().isoformat(),
        lastError=None,
        threadCount=len(keep),
        canSend=(bool(scopes & SEND_SCOPES) if scopes is not None else STATUS["canSend"]),
    )


async def sync(force: bool = False) -> Dict[str, Any]:
    """Refresh conversations from Gmail if due. Never raises: errors land in STATUS."""
    global _sync_lock, _last_sync
    STATUS.update(configured=configured(), query=query() if configured() else None)
    if not configured():
        return STATUS
    if _sync_lock is None:
        _sync_lock = asyncio.Lock()
    async with _sync_lock:
        if not force and time.monotonic() - _last_sync < _sync_interval():
            return STATUS
        _last_sync = time.monotonic()
        known = {tid: meta.get("historyId") for tid, meta in _META.items()}
        try:
            result = await asyncio.to_thread(fetch, known)
        except Exception as exc:
            logger.warning(f"Gmail ticket sync failed: {exc}")
            STATUS.update(lastError=f"{type(exc).__name__}: {str(exc)[:200]}")
            return STATUS
        apply(result)
    return STATUS


def source_status() -> Dict[str, Any]:
    live = STATUS["configured"] and STATUS["connected"]
    return {**STATUS, "source": "gmail" if live else "none"}


# ── Status changes from the console ───────────────────────

def set_status(conv: Dict[str, Any], status: str) -> None:
    conv["status"] = status
    if status == "resolved":
        conv["unread"] = 0
    if not is_gmail(conv["id"]):
        return
    _load_state()
    tid = _thread_id(conv["id"])
    meta = _META.get(tid)
    if status in ("escalated", "resolved"):
        since = max((m["ms"] for m in meta["messages"] if not m["ours"]), default=0) if meta else 0
        _state[tid] = {"status": status, "since": since}
    else:
        _state.pop(tid, None)
    _save_state()


# ── Replying ──────────────────────────────────────────────

class GmailSendError(Exception):
    """`ambiguous`: Gmail may have accepted the message anyway (timeout, dropped connection, 5xx)."""

    def __init__(self, message: str, status_code: int = 502, ambiguous: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.ambiguous = ambiguous


def _reply_headers(meta: Dict[str, Any]) -> Tuple[str, str, str, str]:
    last = meta["messages"][-1]
    last_customer = [m for m in meta["messages"] if not m["ours"]][-1]
    to = last_customer["replyTo"] or last_customer["addr"]
    subject = meta["subject"] if meta["subject"].lower().startswith("re:") else f"Re: {meta['subject']}"
    references = " ".join(x for x in (last["references"], last["messageId"]) if x).strip()
    return to, subject, last["messageId"], references


def build_reply(meta: Dict[str, Any], content: str) -> Dict[str, Any]:
    to, subject, in_reply_to, references = _reply_headers(meta)
    msg = EmailMessage()
    msg["To"] = to
    msg["Subject"] = subject
    if os.getenv("GMAIL_SUPPORT_FROM"):
        msg["From"] = os.getenv("GMAIL_SUPPORT_FROM")
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if references:
        msg["References"] = references
    msg.set_content(content)
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    return {"raw": raw, "threadId": meta["threadId"]}


def _send_blocking(body: Dict[str, Any]) -> Dict[str, Any]:
    from googleapiclient.errors import HttpError
    try:
        return _build_service().users().messages().send(userId="me", body=body).execute()
    except HttpError as exc:
        status = getattr(exc.resp, "status", 502)
        if status == 403:
            raise GmailSendError(
                "Gmail refused to send: the connected token can only read mail. Re-authorize "
                "GMAIL_REFRESH_TOKEN with the gmail.send scope.", 403) from exc
        raise GmailSendError(f"Gmail send failed ({status}): {str(exc)[:200]}",
                             ambiguous=not isinstance(status, int) or status >= 500) from exc
    except Exception as exc:
        raise GmailSendError(f"Gmail send failed: {type(exc).__name__}: {str(exc)[:200]}", ambiguous=True) from exc


async def send_reply(conv: Dict[str, Any], content: str, agent_name: str) -> Dict[str, Any]:
    """Email the reply on the customer's thread. The message is recorded only after Gmail accepts it."""
    if not configured():
        raise GmailSendError("Gmail is not connected.", 503)
    tid = _thread_id(conv["id"])
    meta = _META.get(tid)
    if meta is None:
        raise GmailSendError("This thread is no longer in the support inbox. Refresh and try again.", 404)
    try:
        sent = await asyncio.to_thread(_send_blocking, build_reply(meta, content))
    except GmailSendError as exc:
        if exc.status_code == 403:
            STATUS["canSend"] = False
        raise
    STATUS["canSend"] = True
    _SENT_BY[sent["id"]] = agent_name
    now_ms = int(time.time() * 1000)
    meta["messages"].append({
        "id": sent["id"], "ours": True, "name": agent_name, "addr": (STATUS["account"] or "").lower(),
        "replyTo": "", "to": [], "subject": meta["subject"], "messageId": "", "references": "",
        "ms": now_ms, "body": content,
    })
    meta["historyId"] = None  # refetch next sync for the real Message-ID header
    rebuilt = build_conversation(meta, conv.get("status"), conv.get("messages"))
    conv.update(rebuilt)
    return next(m for m in conv["messages"] if m["id"] == sent["id"])
