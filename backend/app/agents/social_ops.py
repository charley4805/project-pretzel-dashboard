"""
Social publishing workflow + the marketing autopilot.

Post lifecycle (store.POSTS records):

    draft ─┬─ approve ──▶ scheduled ──(Postiz publishes)──▶ published
           │                 │                                   ▲
    needs_review (flagged words or still too long) └─ cancel ──▶ cancelled        webhook / sync
           │                 └─ Postiz error ──▶ failed
           └─ approve (human only; autopilot never auto-publishes a flagged post)

    Direct LinkedIn (no remote scheduler): scheduled posts wait here.
    scheduled ──(due; publish_due)──▶ publishing ──▶ published | failed
    "publishing" is saved before the API call. If the process dies mid-call the
    post comes back as failed ("check LinkedIn before retrying"), never re-sent.

Autopilot (the "marketing agent"): on each tick, if the weekly quota allows, it
takes the next topic from Settings, has the social agent write it, tags links
with UTM params, and either queues it for approval or schedules it into the
next free posting slot (publishMode = "auto").
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from app.agents import capabilities, runtime, social_state, spend, store
from app.agents.config import SocialConfig
from app.agents.config import store as config_store
from app.agents.llm import AgentRuntimeError
from app.agents.publisher import PublishError, get_publisher

logger = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
X_URL_WEIGHT = 23  # X counts every link as 23 characters (t.co)

OPEN_STATES = {"draft", "needs_review", "failed"}


def persist() -> None:
    """Write the queue + autopilot state to the volume (no-op without one)."""
    social_state.save(AUTOPILOT_STATE)


def _parse_ts(value: Any) -> Optional[dt.datetime]:
    if not value:
        return None
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)
    try:
        ts = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


# ════════════════════════════════════════════════════════════
# LINK TRACKING
# ════════════════════════════════════════════════════════════

def _tracked(host: str, domains: List[str]) -> bool:
    host = host.lower().split(":")[0]
    return any(host == d.lower() or host.endswith("." + d.lower()) for d in domains)


def tag_links(text: str, *, platform: str, post_id: str, campaign: str, domains: List[str]) -> str:
    """Add utm_* to links on our own domains. Idempotent; leaves other links alone."""
    def repl(m: re.Match) -> str:
        url = m.group(0)
        trail = ""
        while url and url[-1] in ".,;:!?":
            trail, url = url[-1] + trail, url[:-1]
        parts = urlsplit(url)
        if not _tracked(parts.netloc, domains):
            return m.group(0)
        query = dict(parse_qsl(parts.query, keep_blank_values=True))
        if "utm_source" in query:
            return m.group(0)
        query.update({"utm_source": platform, "utm_medium": "social",
                      "utm_campaign": campaign or "always-on", "utm_content": post_id})
        return urlunsplit(parts._replace(query=urlencode(query))) + trail
    return URL_RE.sub(repl, text)


def counted_length(platform: str, text: str) -> int:
    if platform == "twitter":
        return len(URL_RE.sub("x" * X_URL_WEIGHT, text))
    return len(text)


# Bare domains X turns into links on its own (projectpretzel.org, pretzelknot.com/pricing).
BARE_DOMAIN_RE = re.compile(
    r"(?<![@\w./-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:com|org|net|io|co|app|dev|ai|us|ly|me|so|xyz|biz|info)"
    r"(?:/[^\s<>\"')\]]*)?(?![\w-])", re.IGNORECASE)
# Words left dangling when a link is cut: "Try it free at <link>", "Read more here: <link>".
_LEAD_IN = r"(?:\s*(?:\bat\b|\bhere\b|\bvia\b|\bon\b|→|👉|⬇️|👇|:|-|—|\|))*\s*"


def strip_links(text: str) -> Tuple[str, List[str]]:
    """Remove URLs and bare domains (and the 'at'/'here:' leading into them). Returns (text, removed)."""
    removed: List[str] = []

    def cut(m: re.Match) -> str:
        removed.append(m.group("url").rstrip(".,;:!?"))
        tail = m.group("url")[len(removed[-1]):]
        return tail

    for rx in (URL_RE, BARE_DOMAIN_RE):
        text = re.sub(_LEAD_IN + "(?P<url>" + rx.pattern + ")", cut, text, flags=rx.flags)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"[ \t]+([.,;:!?])", r"\1", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip(), removed


def apply_x_link_rule(post: Dict[str, Any], cfg: SocialConfig) -> Dict[str, Any]:
    """With xNoLinks on, the X variant goes out without links (X bills them at ~13x)."""
    variants = post.get("variants") or {}
    if not getattr(cfg, "xNoLinks", False) or not variants.get("twitter"):
        return post
    text, removed = strip_links(variants["twitter"])
    if removed:
        variants["twitter"] = text
        post["xLinksRemoved"] = sorted(set(post.get("xLinksRemoved") or []) | set(removed))
    return post


def track_post(post: Dict[str, Any], cfg: SocialConfig) -> Dict[str, Any]:
    apply_x_link_rule(post, cfg)
    campaign = post.get("campaignId") or cfg.utmCampaign
    post["variants"] = {
        p: tag_links(v, platform=p, post_id=post["id"], campaign=campaign, domains=cfg.trackedDomains)
        for p, v in post.get("variants", {}).items()
    }
    post["trackedLinks"] = sorted({u for v in post["variants"].values() for u in URL_RE.findall(v) if "utm_source=" in u})
    return post


# ════════════════════════════════════════════════════════════
# APPROVE / SCHEDULE / CANCEL
# ════════════════════════════════════════════════════════════

def get_post(post_id: str) -> Dict[str, Any]:
    post = next((p for p in store.POSTS if p["id"] == post_id), None)
    if post is None:
        raise KeyError(post_id)
    return post


def next_slot(cfg: SocialConfig, after: Optional[dt.datetime] = None) -> dt.datetime:
    """Next posting hour (UTC) that no other scheduled post already occupies."""
    after = after or store.now()
    taken = {_parse_ts(p.get("scheduledFor")) for p in store.POSTS if p.get("status") == "scheduled"}
    day = after.replace(minute=0, second=0, microsecond=0)
    for offset in range(0, 24 * 30):
        candidate = day + dt.timedelta(hours=offset)
        if candidate <= after + dt.timedelta(minutes=5):
            continue
        if candidate.hour in cfg.autopilot.postingHoursUtc and candidate not in taken:
            return candidate
    return after + dt.timedelta(hours=1)


async def approve_post(post_id: str, *, when: Optional[dt.datetime] = None, now: bool = False,
                       variants: Optional[Dict[str, str]] = None, approved_by: str = "Operator") -> Dict[str, Any]:
    from app.agents import autonomy

    cfg: SocialConfig = config_store.get("social")
    post = get_post(post_id)
    if post.get("status") not in OPEN_STATES:
        raise AgentRuntimeError(f"Post is {post.get('status')}; only draft, needs_review or failed posts can be approved", 409)
    if approved_by in autonomy.AGENT_APPROVERS and cfg.publishMode != "auto":
        # Settings are read fresh here: a kill switch pressed while the autopilot was still
        # generating this post must win over the tick that started in auto mode.
        raise AgentRuntimeError("Auto publishing is off; the post waits for a person", 409)
    judged = post.get("status") in autonomy.JUDGEABLE

    chosen = {p: v.strip() for p, v in (variants or {}).items() if p in post.get("platforms", variants or {})}
    if any(v != (post.get("variants") or {}).get(p, "").strip() for p, v in chosen.items()):
        post.update(capability=None, productGap=None)  # a person's words now, as in edit_post
    off_product = capabilities.issues(post)
    if off_product:
        raise AgentRuntimeError("Posts must be about what Pretzel does. Edit this one first: "
                                + "; ".join(off_product), 422)
    if variants:
        post["variants"] = {p: v for p, v in variants.items() if p in post.get("platforms", variants.keys())}
    track_post(post, cfg)

    over = [p for p, v in post["variants"].items() if counted_length(p, v) > runtime.PLATFORM_LIMITS.get(p, 10**6)]
    if over:
        raise AgentRuntimeError(f"Too long for {', '.join(over)}; shorten before publishing", 422)
    post["overLimit"] = []
    if judged:
        autonomy.record(post, autonomy.post_text(post.get("originalVariants")), autonomy.post_text(post["variants"]),
                        outcome="approved", by=approved_by)
    # Re-screen: a human may have edited the text after the agent's check.
    flagged = sorted({w for v in post["variants"].values() for w in runtime.find_prohibited(v, cfg.prohibitedWords)})
    post["flaggedWords"] = flagged

    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone.utc)
    if when is None and not now:
        when = next_slot(cfg)
    publisher = get_publisher()
    agent_id = store.ROUTING["social_post"]

    if not publisher.remote_scheduling and not now and when > store.now():
        # Direct publisher: hold it here; publish_due() sends it when it's due.
        skipped = publisher.skipped_for(post["variants"])
        if set(skipped) >= set(post["variants"]):
            raise AgentRuntimeError("Nothing to publish: " + "; ".join(f"{k}: {v}" for k, v in skipped.items()), 422)
        post.update({
            "status": "scheduled", "scheduledFor": when.isoformat(), "approvedBy": approved_by,
            "approvedAt": store.now().isoformat(), "externalIds": {}, "skippedPlatforms": skipped,
            "dryRun": False, "publisher": publisher.name, "localSchedule": True, "error": None,
        })
        store.log_activity(agent_id, f"Scheduled post for {when:%a %H:%M} UTC",
                           f"{', '.join(p for p in post['variants'] if p not in skipped)} — {post_id}",
                           "Scheduled", "sky")
        persist()
        return post

    if not publisher.remote_scheduling:
        post["status"] = "publishing"
        persist()  # see publish_due: never send twice after a crash
    try:
        result = await publisher.publish(post["variants"], when, now)
    except PublishError as exc:
        _mark_failed(post, exc)
        raise
    except Exception as exc:  # a bug, not a network answer: don't leave it stuck in "publishing"
        _mark_failed(post, PublishError(f"Unexpected error while publishing: {exc}", 500, outcome_unknown=True))
        raise

    if result.get("published"):
        _mark_published(post, result, approved_by=approved_by, publisher=publisher.name)
        return post

    post.update({
        "status": "scheduled",
        "scheduledFor": (when or store.now()).isoformat(),
        "approvedBy": approved_by,
        "approvedAt": store.now().isoformat(),
        "externalIds": result["externalIds"],
        "skippedPlatforms": result["skipped"],
        "dryRun": result["dryRun"],
        "publisher": publisher.name,
        "error": None,
    })
    target = "now" if now else f"for {when:%a %H:%M} UTC"
    store.log_activity(agent_id, f"{'Queued (dry run)' if result['dryRun'] else 'Scheduled'} post {target}",
                       f"{', '.join(result['externalIds'] or post['platforms'])} — {post_id}",
                       "Dry run" if result["dryRun"] else "Scheduled", "amber" if result["dryRun"] else "sky")
    persist()
    return post


def _mark_failed(post: Dict[str, Any], exc: Exception) -> None:
    post["status"], post["error"], post["failedAt"] = "failed", str(exc), store.now().isoformat()
    spend.event("outcome", itemId=post.get("id"), runId=post.get("runId"), result="publish_failed", channel="social")
    if getattr(exc, "outcome_unknown", False):
        post["outcomeUnknown"] = True
    store.log_activity(store.ROUTING["social_post"], "Publish failed", f"{post['id']}: {str(exc)[:80]}", "Failed", "red")
    persist()


def _mark_published(post: Dict[str, Any], result: Dict[str, Any], *, approved_by: Optional[str] = None,
                    publisher: Optional[str] = None) -> None:
    ts = store.now().isoformat()
    spend.event("outcome", itemId=post.get("id"), runId=post.get("runId"), result="published", channel="social")
    post.update({
        "status": "published",
        "scheduledFor": post.get("scheduledFor") or ts,
        "publishedAt": ts,
        "externalIds": result["externalIds"],
        "releaseUrls": result.get("releaseUrls", {}),
        "platformStatus": {p: "published" for p in result["externalIds"]},
        "skippedPlatforms": result.get("skipped", {}),
        "dryRun": False,
        "error": None,
        "outcomeUnknown": False,
    })
    if approved_by:
        post.update({"approvedBy": approved_by, "approvedAt": ts})
    if publisher:
        post["publisher"] = publisher
    links = ", ".join(post["releaseUrls"].values())
    store.log_activity(store.ROUTING["social_post"], "Published post", links or post["id"], "Live", "emerald")
    persist()


def _due_local_posts(at: Optional[dt.datetime] = None) -> List[Dict[str, Any]]:
    at = at or store.now()
    return [p for p in store.POSTS if p.get("status") == "scheduled" and p.get("localSchedule")
            and (_parse_ts(p.get("scheduledFor")) or at) <= at]


async def publish_due() -> int:
    """Send locally scheduled posts whose time has come (direct publishers only). Returns # sent."""
    publisher = get_publisher()
    if publisher.remote_scheduling:
        return 0
    sent = 0
    cfg: SocialConfig = config_store.get("social")
    for post in sorted(_due_local_posts(), key=lambda p: p.get("scheduledFor") or ""):
        if post.get("status") != "scheduled":
            continue  # cancelled while an earlier post in this batch was being sent
        apply_x_link_rule(post, cfg)  # also covers posts scheduled before the setting was turned on
        post["status"] = "publishing"
        persist()  # on disk before the network call: a crash now can't lead to a second send
        try:
            result = await publisher.publish(post["variants"], None, True)
        except PublishError as exc:
            _mark_failed(post, exc)
            continue
        except Exception as exc:
            logger.exception("publishing %s failed", post["id"])
            _mark_failed(post, PublishError(f"Unexpected error while publishing: {exc}", 500, outcome_unknown=True))
            continue
        _mark_published(post, result)
        sent += 1
    return sent


def next_local_due() -> Optional[dt.datetime]:
    times = [_parse_ts(p.get("scheduledFor")) for p in store.POSTS
             if p.get("status") == "scheduled" and p.get("localSchedule")]
    times = [t for t in times if t]
    return min(times) if times else None


def reject_post(post_id: str, *, by: str = "Operator") -> Dict[str, Any]:
    from app.agents import autonomy

    post = get_post(post_id)
    if post.get("status") not in OPEN_STATES:
        raise AgentRuntimeError(f"Post is {post.get('status')}", 409)
    judged = post.get("status") in autonomy.JUDGEABLE
    post["status"] = "rejected"
    if judged:
        autonomy.record(post, None, None, outcome="rejected", by=by)
    store.log_activity(store.ROUTING["social_post"], "Draft rejected", post_id)
    persist()
    return post


def edit_post(post_id: str, variants: Dict[str, str], *, by: str = "Operator") -> Dict[str, Any]:
    """Change a draft's text without approving it. Nothing is stored unless every platform passes."""
    cfg: SocialConfig = config_store.get("social")
    post = get_post(post_id)
    if post.get("status") not in OPEN_STATES:
        raise AgentRuntimeError(f"Post is {post.get('status')}; it can no longer be edited", 409)
    changed = {p: v.strip() for p, v in variants.items() if p in post.get("variants", {})}
    names = {"twitter": "X", "linkedin": "LinkedIn", "instagram": "Instagram", "facebook": "Facebook"}
    for p, v in changed.items():
        if not v:
            raise AgentRuntimeError(f"{names.get(p, p)}: the post can't be empty", 422)

    # Same link rules as approval, applied to a copy, so the length checked is the length sent.
    draft = track_post({**post, "variants": {**post.get("variants", {}), **changed}}, cfg)
    for p, v in draft["variants"].items():
        limit = runtime.PLATFORM_LIMITS.get(p, 10**6)
        if counted_length(p, v) > limit:
            raise AgentRuntimeError(f"{names.get(p, p)}: {counted_length(p, v)} characters, the limit is {limit}", 422)

    post.update({k: draft[k] for k in ("variants", "trackedLinks", "xLinksRemoved") if k in draft})
    post["overLimit"] = []
    post.update(capability=None, productGap=None)  # said about the agent's words, not these
    post["flaggedWords"] = sorted({w for v in post["variants"].values()
                                   for w in runtime.find_prohibited(v, cfg.prohibitedWords)})
    if post["status"] != "failed":  # a failed post keeps its error until it is retried or rejected
        post["status"] = "needs_review" if post["flaggedWords"] else "draft"
    post["editedAt"], post["editedBy"] = store.now().isoformat(), by
    store.log_activity(store.ROUTING["social_post"], "Draft edited", f"{post_id} by {by}")
    persist()
    return post


async def cancel_post(post_id: str) -> Dict[str, Any]:
    post = get_post(post_id)
    if post.get("status") == "published":
        raise AgentRuntimeError("Already published; delete it on the network itself", 409)
    if post.get("status") == "publishing":
        raise AgentRuntimeError("Being published right now; it can't be cancelled", 409)
    if post.get("externalIds"):
        await get_publisher().cancel(post["externalIds"])
    post["status"] = "cancelled"
    store.log_activity(store.ROUTING["social_post"], "Cancelled post", post_id)
    persist()
    return post


# ════════════════════════════════════════════════════════════
# STATE SYNC (webhook + polling)
# ════════════════════════════════════════════════════════════

_STATE_MAP = {"PUBLISHED": "published", "ERROR": "failed", "QUEUE": "scheduled"}


def apply_external_states(records: List[Dict[str, Any]]) -> int:
    """Fold Postiz post rows (webhook payload or GET /posts) into our posts. Returns # changed."""
    index = {ext_id: (post, platform)
             for post in store.POSTS for platform, ext_id in (post.get("externalIds") or {}).items()}
    changed = 0
    for rec in records:
        if not isinstance(rec, dict) or rec.get("id") not in index:
            continue
        post, platform = index[rec["id"]]
        state = _STATE_MAP.get(str(rec.get("state", "")).upper())
        per = post.setdefault("platformStatus", {})
        if state and per.get(platform) != state:
            per[platform] = state
            changed += 1
        if rec.get("releaseURL"):
            post.setdefault("releaseUrls", {})[platform] = rec["releaseURL"]
        if rec.get("error"):
            post["error"] = str(rec["error"])[:500]

        statuses = [per.get(p) for p in post["externalIds"]]
        before = post["status"]
        if all(s == "published" for s in statuses):
            post["status"] = "published"
            post["publishedAt"] = post.get("publishedAt") or store.now().isoformat()
        elif any(s == "failed" for s in statuses):
            post["status"] = "failed"
            if before != "failed":
                post["failedAt"] = store.now().isoformat()
        if post["status"] != before:
            spend.event("outcome", itemId=post.get("id"), runId=post.get("runId"), channel="social",
                        result="published" if post["status"] == "published" else "publish_failed")
            agent_id = store.ROUTING["social_post"]
            if post["status"] == "published":
                links = ", ".join(post.get("releaseUrls", {}).values())
                store.log_activity(agent_id, "Published post", links or post["id"], "Live", "emerald")
            else:
                store.log_activity(agent_id, "Network rejected post", post.get("error") or post["id"], "Failed", "red")
    if changed:
        persist()
    return changed


async def sync_states() -> int:
    pending = [p for p in store.POSTS if p.get("status") == "scheduled" and p.get("externalIds")]
    if not pending:
        return 0
    times = [t for t in (_parse_ts(p.get("scheduledFor")) for p in pending) if t]
    start = min(times, default=store.now()) - dt.timedelta(days=1)
    end = max(times, default=store.now()) + dt.timedelta(days=1)
    return apply_external_states(await get_publisher().fetch_states(start, end))


# ════════════════════════════════════════════════════════════
# AUTOPILOT
# ════════════════════════════════════════════════════════════

AUTOPILOT_STATE: Dict[str, Any] = {"topicIndex": 0, "topicPosts": {}, "hookIndex": 0, "lastRunAt": None,
                                   "lastResult": None, "loop": False}
# One in five asks readers about something Pretzel doesn't do yet; the rest are about what it does.
_POST_TYPES = ["educational", "educational", "engagement", "promotional", capabilities.FEATURE_QUESTION]


def _rotate_hook() -> str:
    names = list(runtime.HOOKS)
    i = int(AUTOPILOT_STATE.get("hookIndex") or 0)
    AUTOPILOT_STATE["hookIndex"] = i + 1
    return names[i % len(names)]


def next_hook() -> str:
    """The next opening style (runtime.HOOKS): learned from results, or plain rotation when learning is off."""
    from app.agents import learning

    return learning.choose("social_hook", list(runtime.HOOKS), _rotate_hook)


def _next_topic(topics: List[str]) -> str:
    """The next autopilot topic: learned from results, or the operator's order in rotation."""
    from app.agents import learning

    def rotate() -> str:
        idx = int(AUTOPILOT_STATE.get("topicIndex") or 0) % len(topics)
        AUTOPILOT_STATE["topicIndex"] = idx + 1
        return topics[idx]

    return learning.choose("social_topic", topics, rotate)


def _recent_autopilot_posts(days: int = 7) -> List[Dict[str, Any]]:
    cutoff = store.now() - dt.timedelta(days=days)
    return [p for p in store.POSTS if p.get("origin") == "autopilot"
            and (_parse_ts(p.get("createdAt")) or store.now()) >= cutoff and p.get("status") != "cancelled"]


def autopilot_status() -> Dict[str, Any]:
    cfg: SocialConfig = config_store.get("social")
    recent = _recent_autopilot_posts()
    return {
        **{k: v for k, v in AUTOPILOT_STATE.items()},
        "enabled": cfg.enabled and cfg.autopilot.enabled,
        "publishMode": cfg.publishMode,
        "postsThisWeek": len(recent),
        "postsPerWeek": cfg.autopilot.postsPerWeek,
        "awaitingApproval": sum(1 for p in store.POSTS if p.get("status") in ("draft", "needs_review")),
        "nextSlot": next_slot(cfg).isoformat(),
        "persistent": social_state.persistent(),
    }


async def autopilot_tick(force: bool = False) -> Dict[str, Any]:
    """One planning step. `force` skips the enabled/quota/spacing checks (the "Run now" button)."""
    cfg: SocialConfig = config_store.get("social")
    ap = cfg.autopilot
    AUTOPILOT_STATE["lastRunAt"] = store.now().isoformat()

    def done(result: Dict[str, Any]) -> Dict[str, Any]:
        AUTOPILOT_STATE["lastResult"] = result
        if result.get("action") != "skipped":  # skips change nothing worth a disk write
            persist()
        return result

    if not force:
        if not (cfg.enabled and ap.enabled):
            return done({"action": "skipped", "reason": "autopilot is off"})
        recent = _recent_autopilot_posts()
        if len(recent) >= ap.postsPerWeek:
            return done({"action": "skipped", "reason": f"weekly quota reached ({ap.postsPerWeek})"})
        gap = dt.timedelta(hours=7 * 24 / ap.postsPerWeek)
        last = max((_parse_ts(p.get("createdAt")) for p in recent), default=None)
        if last and store.now() - last < gap * 0.9:
            return done({"action": "skipped", "reason": "too soon since the last autopilot post"})
        # Don't pile up an approval queue nobody is reading (in auto mode: drafts the review held).
        waiting = sum(1 for p in recent if p.get("status") in ("draft", "needs_review"))
        if waiting >= 3:
            return done({"action": "skipped", "reason": "3 autopilot drafts already waiting for approval"
                         if cfg.publishMode == "approval" else "3 drafts held by the quality review are waiting for you"})
    # Active campaigns come first: one that is under its weekly cadence gets the next post.
    from app.agents import campaigns as campaigns_mod
    today = store.now().date().isoformat()
    for camp in store.CAMPAIGNS:
        if camp.get("status") != "active":
            continue
        if (camp.get("startDate") and camp["startDate"] > today) or (camp.get("endDate") and camp["endDate"] < today):
            continue
        week = [p for p in _recent_autopilot_posts() if p.get("campaignId") == camp["id"]]
        if len(week) < camp.get("postsPerWeek", 3):
            posts = await campaigns_mod.generate(camp["id"], 1, origin="autopilot")
            post = posts[0]
            if cfg.publishMode == "auto" and post["status"] == "draft" and post.get("source") == "claude":
                return done({**await _auto_publish(post, cfg), "campaign": camp["name"]})
            return done({"action": "queued", "postId": post["id"], "campaign": camp["name"],
                         "reason": "approval mode" if post.get("source") == "claude" else "template output"})

    if not ap.topics:
        return done({"action": "skipped", "reason": "no topics configured"})

    topic = _next_topic(list(ap.topics))
    idx = ap.topics.index(topic)
    # Each topic rotates through the post types: keying the type to the topic's position alone
    # would give a topic the same type forever (5 topics, 5 types: topic 0 is always educational).
    counts = AUTOPILOT_STATE.setdefault("topicPosts", {})
    times_posted = int(counts.get(topic, 0))
    post_type = _POST_TYPES[(idx + times_posted) % len(_POST_TYPES)]
    counts[topic] = times_posted + 1
    AUTOPILOT_STATE["topicPosts"] = {t: n for t, n in counts.items() if t in ap.topics}  # drop retired topics
    hook = next_hook()
    post = await runtime.generate_post(topic, list(ap.platforms), post_type, None, origin="autopilot", hook=hook)

    asks = post_type == capabilities.FEATURE_QUESTION  # says publicly what we lack: always a person's call
    if cfg.publishMode == "auto" and post["status"] == "draft" and post.get("source") == "claude" and not asks:
        return done({**await _auto_publish(post, cfg), "topic": topic})
    off_product = capabilities.issues(post)
    why = ("too long for " + ", ".join(post["overLimit"]) + " after a rewrite" if post.get("overLimit")
           else "not about what Pretzel does: " + "; ".join(off_product) if off_product
           else "flagged words" if post["status"] == "needs_review"
           else "template output is never auto-published" if post.get("source") != "claude"
           else "feature questions always wait for a person" if asks and cfg.publishMode == "auto"
           else "approval mode")
    return done({"action": "queued", "postId": post["id"], "topic": topic, "reason": why})


async def _auto_publish(post: Dict[str, Any], cfg: SocialConfig) -> Dict[str, Any]:
    """Auto mode: schedule the post only if it passes the quality review; otherwise hold it for a person."""
    from app.agents import review

    result = await review.review_post(post, cfg, critic_on=True)
    if not result["passed"]:
        store.log_activity(store.ROUTING["social_post"], "Held by quality review",
                           f"{post['id']}: {'; '.join(result['issues'][:2])[:100]}", "Held", "amber")
        persist()
        return {"action": "held", "postId": post["id"], "reason": "quality review: " + "; ".join(result["issues"][:3])}
    try:
        await approve_post(post["id"], approved_by="Autopilot")
        return {"action": "scheduled", "postId": post["id"], "scheduledFor": post.get("scheduledFor")}
    except AgentRuntimeError as exc:
        return {"action": "failed", "postId": post["id"], "reason": str(exc)}


def restore() -> int:
    """Load the persisted queue on startup (see social_state)."""
    count = social_state.load(AUTOPILOT_STATE)
    stuck = [p for p in store.POSTS if p.get("status") == "publishing"]
    for post in stuck:  # the process died mid-send: LinkedIn may or may not have it
        post.update({"status": "failed", "outcomeUnknown": True,
                     "error": "Interrupted while publishing; check the network before retrying so it isn't posted twice"})
    if stuck:
        persist()
    return count


async def _loop(interval: int) -> None:
    AUTOPILOT_STATE["loop"] = True
    while True:
        try:
            await publish_due()
            await autopilot_tick()
            await sync_states()
            from app.agents import engagement, linkedin_comments
            await engagement.sync()  # new mentions show up even when nobody has the page open
            await linkedin_comments.sync()
            await engagement.auto_draft()  # slack_engagement then asks for a decision in the channel
        except Exception:  # keep the loop alive; errors land in logs and lastResult
            logger.exception("social autopilot tick failed")
        # Wake for the next locally scheduled post instead of up to `interval` late.
        delay = float(interval)
        due = next_local_due()
        if due is not None:
            delay = min(delay, max(5.0, (due - store.now()).total_seconds()))
        await asyncio.sleep(delay)


_task: Optional[asyncio.Task] = None


def start_loop() -> None:
    """Run the autopilot in-process. Off with SOCIAL_AUTOPILOT_LOOP=false (e.g. >1 replica: use the cron endpoint)."""
    global _task
    if os.getenv("SOCIAL_AUTOPILOT_LOOP", "true").lower() == "false" or _task is not None:
        return
    interval = max(60, int(os.getenv("SOCIAL_AUTOPILOT_INTERVAL", "900")))
    _task = asyncio.get_event_loop().create_task(_loop(interval))


async def stop_loop() -> None:
    global _task
    if _task:
        _task.cancel()
        _task = None
        AUTOPILOT_STATE["loop"] = False
