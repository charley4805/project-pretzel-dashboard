"""Small helpers shared by the metric routes."""
from typing import Optional


def pct_delta(current: float, previous: float, ndigits: int = 1) -> Optional[float]:
    """Percent change from previous to current, or None when there's no baseline.

    The routes used to substitute 1 for a zero baseline, so 0 → 1 signups read
    as "↓0%" and 0 → 5 as "+400%". None tells the card to show no delta.
    """
    if not previous:
        return None
    return round((current - previous) / previous * 100, ndigits)
