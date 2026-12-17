"""Plan catalog and the rule for which subscriptions count as revenue."""
from app import pricing
from app.api.routes.sales import _classify


# PretzelKnot checkout PLAN_MAP (frontend/src/app/api/checkout/route.ts), in cents.
KNOT_CHECKOUT_RECURRING_CENTS = {
    "diy_monthly": 1000,
    "base_unlimited": 1499,
    "power_unlimited": 2099,
    "group_base": 4999,
    "group_power": 6499,
}


def test_recurring_prices_match_knot_checkout():
    for code, cents in KNOT_CHECKOUT_RECURRING_CENTS.items():
        assert pricing.monthly_price(code) == cents / 100, code


def test_every_plan_code_pretzel_knows_is_priced():
    # Pretzel.io app/subscription/tier_config.py PLAN_TO_TIER keys
    plan_to_tier = [
        "diy_monthly", "diy", "base_pass", "power_pass", "base_unlimited", "base_pro",
        "power_unlimited", "power_pro", "group_base", "group_power", "group_member",
        "power_trial", "group_trial",
    ]
    for code in plan_to_tier:
        assert pricing.plan(code) is not None, code


def test_project_passes_are_one_time_not_mrr():
    assert pricing.monthly_price("base_pass") == 0
    assert pricing.monthly_price("power_pass") == 0
    assert pricing.plan("power_pass").one_time == 9.99


def test_unknown_plan_is_unpriced_not_free():
    assert pricing.plan("enterprise_2027") is None
    assert pricing.family("enterprise_2027") == "Unpriced"
    assert pricing.monthly_price("enterprise_2027") == 0


def test_only_active_stripe_rows_are_paying():
    assert pricing.is_paying("active", "stripe")
    assert pricing.is_paying("active", "Stripe")
    assert not pricing.is_paying("trialing", "stripe")
    assert not pricing.is_paying("active", "free")
    assert not pricing.is_paying("active", "beta")
    assert not pricing.is_paying("active", None)


def test_classify_buckets():
    assert _classify("active", "stripe") == "paying"
    assert _classify("trialing", "beta") == "trialing"
    assert _classify("active", "free") == "free"
    assert _classify("active", "beta") == "comped"
    assert _classify("active", None) == "comped"


def test_recurring_codes_exclude_passes_and_free():
    codes = pricing.recurring_codes()
    assert "power_unlimited" in codes and "diy_monthly" in codes
    assert "base_pass" not in codes and "base" not in codes
