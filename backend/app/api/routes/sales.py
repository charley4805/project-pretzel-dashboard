import datetime
import logging
from typing import Optional

from fastapi import APIRouter, Query
from sqlalchemy import func, select, case, text

from app import pricing  # plan prices and the "is this row revenue?" rule
from app.knot import knot_get
from app.metrics import pct_delta
from app.models.database import AsyncSessionLocal
from app.models.pretzel import (
    PretzelContract,
    PretzelContractPaymentEvent,
    PretzelUser,
    PretzelUserSubscription,
)

router = APIRouter()
logger = logging.getLogger(__name__)

# ── Contract pipeline stage mapping ───────────────────────────────────────────
# Maps contracts.status → ordered pipeline stage
CONTRACT_STAGES = ["draft", "sent", "active", "signed", "completed"]
STAGE_LABELS = {
    "draft":     "Draft",
    "sent":      "Sent",
    "active":    "Negotiating",
    "signed":    "Signed",
    "completed": "Paid",
}


def _month_start() -> datetime.datetime:
    now = datetime.datetime.utcnow()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

def _prev_month_start() -> datetime.datetime:
    ms = _month_start()
    return (ms - datetime.timedelta(days=1)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def _current_subscription_rows(db):
    """Active and trialing subscriptions, grouped by plan code, status and provider."""
    rows = await db.execute(
        select(
            PretzelUserSubscription.tier,
            PretzelUserSubscription.status,
            PretzelUserSubscription.provider,
            func.count().label("n"),
        )
        .where(PretzelUserSubscription.status.in_(pricing.CURRENT_STATUSES))
        .group_by(
            PretzelUserSubscription.tier,
            PretzelUserSubscription.status,
            PretzelUserSubscription.provider,
        )
    )
    return rows.fetchall()


def _classify(status, provider) -> str:
    if pricing.is_paying(status, provider):
        return "paying"
    if status == "trialing":
        return "trialing"
    if (provider or "").lower() == "free":
        return "free"
    return "comped"  # beta access, manual grants, legacy rows without a provider


_PAYING = (
    PretzelUserSubscription.status == pricing.PAID_STATUS,
    func.lower(PretzelUserSubscription.provider) == pricing.PAID_PROVIDER,
)


@router.get("/overview")
async def get_sales_overview():
    try:
        async with AsyncSessionLocal() as db:
            month_start = _month_start()

            buckets = {"paying": 0, "trialing": 0, "free": 0, "comped": 0}
            mrr = 0.0
            unpriced: set[str] = set()
            for row in await _current_subscription_rows(db):
                kind = _classify(row.status, row.provider)
                buckets[kind] += row.n
                if kind == "paying":
                    if pricing.plan(row.tier) is None:
                        unpriced.add(row.tier)
                    mrr += row.n * pricing.monthly_price(row.tier)
            mrr = round(mrr, 2)
            arr = round(mrr * 12)
            paying = buckets["paying"]

            # Paying subscriptions that existed before this month (for delta)
            active_prev_q = await db.execute(
                select(func.count()).select_from(PretzelUserSubscription)
                .where(*_PAYING, PretzelUserSubscription.created_at < month_start)
            )
            active_prev = active_prev_q.scalar() or 0
            active_subs_delta = pct_delta(paying, active_prev)

            # MRR last month needs a snapshot table to reconstruct; no delta yet
            mrr_delta = None

            # Trials that converted to paid this month
            trial_conv_q = await db.execute(
                select(func.count()).select_from(PretzelUserSubscription)
                .where(
                    *_PAYING,
                    PretzelUserSubscription.trial_used == True,  # noqa: E712
                    PretzelUserSubscription.subscription_started_at >= month_start,
                )
            )
            trial_conversions_this_month = trial_conv_q.scalar() or 0

            # Churn: paid subscriptions canceled this month / paying at month start
            churn_q = await db.execute(
                select(func.count()).select_from(PretzelUserSubscription)
                .where(
                    PretzelUserSubscription.status == "canceled",
                    func.lower(PretzelUserSubscription.provider) == pricing.PAID_PROVIDER,
                    PretzelUserSubscription.updated_at >= month_start,
                )
            )
            churned = churn_q.scalar() or 0
            churn_rate = round(churned / max(active_prev, 1) * 100, 2)

            arpu = round(mrr / paying, 2) if paying else 0.0

        return {
            "mrr": mrr,
            "mrr_delta": mrr_delta,
            "arr": arr,
            "arr_delta": mrr_delta,
            # Paying = active Stripe subscriptions; the rest are broken out below
            "active_subscriptions": paying,
            "active_subs_delta": active_subs_delta,
            "trialing": buckets["trialing"],
            "free_accounts": buckets["free"],
            "comped_accounts": buckets["comped"],
            "unpriced_tiers": sorted(unpriced),
            "trial_conversions_this_month": trial_conversions_this_month,
            "trial_conv_delta": None,  # no prior-month baseline yet
            "churn_rate": churn_rate,
            "churn_delta": None,  # no prior-month baseline yet
            "avg_revenue_per_user": arpu,
        }
    except Exception:
        logger.exception("sales overview query failed")
        return {"available": False, "reason": "Sales metrics query failed"}


@router.get("/revenue")
async def get_revenue_chart():
    try:
        async with AsyncSessionLocal() as db:
            six_months_ago = datetime.datetime.utcnow() - datetime.timedelta(days=180)
            rows = await db.execute(
                select(
                    func.date_trunc("month", PretzelContractPaymentEvent.created_at).label("month"),
                    func.sum(PretzelContractPaymentEvent.amount).label("total"),
                )
                .where(
                    PretzelContractPaymentEvent.event_type == "funding_succeeded",
                    PretzelContractPaymentEvent.status == "succeeded",
                    PretzelContractPaymentEvent.created_at >= six_months_ago,
                )
                .group_by("month")
                .order_by("month")
            )
            monthly = [
                {
                    "month": str(r.month)[:7],
                    "pretzel": float(r.total or 0),
                    "knot": 0,  # populated from Knot API if available
                }
                for r in rows.fetchall()
            ]
        return {"monthly": monthly}
    except Exception:
        logger.exception("revenue chart query failed")
        return {"monthly": []}


@router.get("/subscriptions")
async def get_subscription_tiers():
    try:
        async with AsyncSessionLocal() as db:
            raw = await _current_subscription_rows(db)

        aggregated: dict[str, dict] = {}
        unpriced: set[str] = set()
        for row in raw:
            if pricing.plan(row.tier) is None:
                unpriced.add(row.tier)
            label = pricing.family(row.tier)
            entry = aggregated.setdefault(label, {"tier": label, "count": 0, "paying": 0, "mrr": 0.0})
            entry["count"] += row.n
            if pricing.is_paying(row.status, row.provider):
                entry["paying"] += row.n
                entry["mrr"] += row.n * pricing.monthly_price(row.tier)

        tiers = sorted(aggregated.values(), key=lambda t: (-t["mrr"], -t["count"]))
        for t in tiers:
            t["mrr"] = round(t["mrr"], 2)
        return {"tiers": tiers, "unpriced_tiers": sorted(unpriced)}
    except Exception:
        logger.exception("subscriptions query failed")
        return {"tiers": []}


@router.get("/transactions")
async def get_recent_transactions(limit: int = Query(10)):
    try:
        async with AsyncSessionLocal() as db:
            rows = await db.execute(
                select(
                    PretzelContractPaymentEvent.id,
                    PretzelContractPaymentEvent.contract_id,
                    PretzelContractPaymentEvent.event_type,
                    PretzelContractPaymentEvent.status,
                    PretzelContractPaymentEvent.amount,
                    PretzelContractPaymentEvent.created_at,
                    PretzelContract.title,
                )
                .join(PretzelContract, PretzelContract.id == PretzelContractPaymentEvent.contract_id)
                .where(
                    PretzelContractPaymentEvent.event_type.in_(
                        ["funding_succeeded", "funding_failed", "refund_created"]
                    )
                )
                .order_by(PretzelContractPaymentEvent.created_at.desc())
                .limit(limit)
            )
            txs = rows.fetchall()

            def _tx_status(event_type: str, status: str) -> str:
                if event_type == "refund_created":
                    return "refunded"
                if status == "succeeded":
                    return "paid"
                if status == "failed":
                    return "failed"
                return status

            return {
                "transactions": [
                    {
                        "id": str(tx.id),
                        "contract": tx.title or "Untitled contract",
                        "plan": "—",
                        "amount": float(tx.amount or 0),
                        "status": _tx_status(tx.event_type, tx.status),
                        "date": _fmt_dt(tx.created_at),
                        "source": "pretzel",
                    }
                    for tx in txs
                ]
            }
    except Exception:
        logger.exception("transactions query failed")
        return {"transactions": []}


@router.get("/pipeline")
async def get_contract_pipeline():
    try:
        async with AsyncSessionLocal() as db:
            rows = await db.execute(
                select(
                    PretzelContract.status,
                    func.count().label("count"),
                    func.coalesce(func.sum(PretzelContract.total_amount), 0).label("value"),
                )
                .group_by(PretzelContract.status)
            )
            by_status = {row.status: row for row in rows.fetchall()}

            stages = []
            for status in CONTRACT_STAGES:
                row = by_status.get(status)
                stages.append({
                    "stage": STAGE_LABELS.get(status, status.capitalize()),
                    "count": row.count if row else 0,
                    "value": int(row.value) if row else 0,
                })

        return {"stages": stages}
    except Exception:
        logger.exception("pipeline query failed")
        return {"stages": []}


@router.get("/knot-billing")
async def get_knot_billing_events(limit: int = Query(20)):
    d, reason = await knot_get("/api/admin/billing/recent", params={"limit": limit})
    if d is None:
        return {"events": [], "available": False, "reason": reason}
    return {**d, "available": True}


# ── Utilities ──────────────────────────────────────────────────────────────────

def _fmt_dt(dt: datetime.datetime) -> str:
    if dt is None:
        return "—"
    dt = dt.replace(tzinfo=None)
    now = datetime.datetime.utcnow()
    diff = now - dt
    if diff.days == 0:
        return f"Today, {dt.strftime('%-I:%M %p')}"
    if diff.days == 1:
        return f"Yesterday, {dt.strftime('%-I:%M %p')}"
    return dt.strftime("%b %d, %Y")
