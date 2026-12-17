"""Pretzel.io plan catalog, as the dashboard prices it.

`user_subscriptions.tier` holds a *billing plan code* (diy_monthly,
power_unlimited, ...), written by PretzelKnot's Stripe checkout and synced
into Pretzel.io. Prices come from PretzelKnot's checkout catalog
(frontend/src/app/api/checkout/route.ts, PLAN_MAP), which is what Stripe
actually charges, and match the public pricing page.

Not every active row is revenue. A row counts toward MRR only when:

- status is "active" (a "trialing" row hasn't paid yet), and
- provider is "stripe" ("free" = the free Lite tier, "beta" = beta and
  manual grants, NULL = legacy or seeded rows).

When PretzelKnot changes a price, update PLANS here. `/sales/subscriptions`
lists any plan code in the database that isn't in this catalog, so a new
plan shows up as "unpriced" instead of silently counting as $0.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

PAID_PROVIDER = "stripe"
PAID_STATUS = "active"
CURRENT_STATUSES = ("active", "trialing")


@dataclass(frozen=True)
class Plan:
    label: str            # display name of the plan
    family: str           # bucket on the Sales tier chart
    monthly: float        # recurring USD per month (0 for one-time or free)
    one_time: float = 0.0  # one-time purchase price (project passes)
    legacy: bool = False  # alias or runtime tier name, not sold today


PLANS: dict[str, Plan] = {
    # Recurring plans (PretzelKnot checkout PLAN_MAP)
    "diy_monthly":     Plan("Lite Renovation", "Lite", 10.00),
    "base_unlimited":  Plan("Base Pro", "Base Pro", 14.99),
    "power_unlimited": Plan("Power Pro", "Power Pro", 20.99),
    "group_base":      Plan("Group Base", "Group", 49.99),
    "group_power":     Plan("Group Power", "Group", 64.99),
    # Trials bill at the parent plan's price once they convert
    "power_trial":     Plan("Power Pro (trial)", "Power Pro", 20.99),
    "group_trial":     Plan("Group Power (trial)", "Group", 64.99),
    # One-time project passes: revenue, but not recurring
    "base_pass":       Plan("Base Project Pass", "Project Pass", 0.0, one_time=4.99),
    "power_pass":      Plan("Power Project Pass", "Project Pass", 0.0, one_time=9.99),
    # Seats covered by a group's subscription (billed on the group's row)
    "group_member":    Plan("Group member", "Group", 0.0),
    # Legacy plan-code aliases (Pretzel.io PLAN_TO_TIER)
    "diy":             Plan("Lite Renovation", "Lite", 10.00, legacy=True),
    "base_pro":        Plan("Base Pro", "Base Pro", 14.99, legacy=True),
    "power_pro":       Plan("Power Pro", "Power Pro", 20.99, legacy=True),
    # Runtime tier names found on old or seeded rows; never billed
    "base":            Plan("Free", "Free", 0.0, legacy=True),
    "observe":         Plan("Observer", "Free", 0.0, legacy=True),
    "trial":           Plan("Trial", "Free", 0.0, legacy=True),
    "pro":             Plan("Pro (legacy)", "Base Pro", 0.0, legacy=True),
    "power":           Plan("Power (legacy)", "Power Pro", 0.0, legacy=True),
    "group":           Plan("Group (legacy)", "Group", 0.0, legacy=True),
}


def plan(code: Optional[str]) -> Optional[Plan]:
    return PLANS.get(code or "")


def monthly_price(code: Optional[str]) -> float:
    p = plan(code)
    return p.monthly if p else 0.0


def family(code: Optional[str]) -> str:
    p = plan(code)
    return p.family if p else "Unpriced"


def is_paying(status: Optional[str], provider: Optional[str]) -> bool:
    return status == PAID_STATUS and (provider or "").lower() == PAID_PROVIDER


def recurring_codes() -> list[str]:
    """Plan codes that bill monthly (used to count new paid subscriptions)."""
    return sorted(c for c, p in PLANS.items() if p.monthly > 0)
