from pydantic import BaseModel
from typing import Optional, List


class OverviewMetrics(BaseModel):
    available: bool = True
    reason: str = ""
    total_users: int
    total_users_delta: Optional[float] = None
    new_users_today: int
    new_users_delta: Optional[float] = None
    daily_active: int
    daily_active_delta: Optional[float] = None
    profiles_created: int
    total_searches_today: int
    ai_requests_today: int
    api_requests_today: int
    avg_api_latency_ms: int
    error_rate: float
    health_status: str
    # project-pretzel specific
    active_projects: int = 0
    contracts_this_month: int = 0


class KnotMetrics(BaseModel):
    """PretzelKnot contractor directory aggregate metrics.

    available=False means the numbers are not real (Knot unreachable or the
    endpoint missing); `reason` says why and the dashboard shows it instead.
    """
    available: bool = True
    reason: str = ""
    total_contractors: int = 0
    verified_contractors: int = 0
    active_listings: int = 0
    avg_rating: float = 0.0
    new_contractors_today: int = 0
    synced_projects: int = 0


# Stubs — expand as real DB queries are wired in
class UsersMetrics(BaseModel):
    pass


class UsageMetrics(BaseModel):
    pass


class AIMetrics(BaseModel):
    pass


class SearchMetrics(BaseModel):
    pass


class ApiMetrics(BaseModel):
    pass


class HealthMetrics(BaseModel):
    pass
