"""Tests for API Quota Guard daily/monthly limits and TTL query cache."""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from flight_tracker.quota_guard import QuotaExceededError, QuotaGuard
from flight_tracker.storage import FlightTrackerStorage


def test_quota_guard_enforces_daily_and_monthly_caps(tmp_path: Path) -> None:
    storage = FlightTrackerStorage(tmp_path / "quota.db")
    guard = QuotaGuard(storage=storage, limits={"serpapi": (2, 3)}, cache_ttl_minutes=25)

    day1 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    day2 = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)

    assert guard.can_spend("serpapi", now=day1) is True
    guard.spend("serpapi", now=day1)
    guard.spend("serpapi", now=day1)
    assert guard.can_spend("serpapi", now=day1) is False

    with pytest.raises(QuotaExceededError):
        guard.spend("serpapi", now=day1)

    # Next day resets daily count, but monthly limit (3) still allows 1 more
    assert guard.can_spend("serpapi", now=day2) is True
    guard.spend("serpapi", now=day2)
    assert guard.can_spend("serpapi", now=day2) is False

    summary = guard.get_usage_summary(now=day2)
    assert summary["serpapi"]["daily_used"] == 1
    assert summary["serpapi"]["monthly_used"] == 3


def test_query_cache_prevents_duplicate_spend(tmp_path: Path) -> None:
    storage = FlightTrackerStorage(tmp_path / "cache.db")
    guard = QuotaGuard(storage=storage, limits={"serpapi": (5, 20)}, cache_ttl_minutes=25)
    params = {"departure_id": "MXP,BGY", "arrival_id": "CAI,SPX", "outbound_date": "2027-04-15"}

    assert guard.get_cached("serpapi", params) is None
    guard.put_cache("serpapi", params, {"best_flights": [{"price": 45}]})
    cached = guard.get_cached("serpapi", params)
    assert cached == {"best_flights": [{"price": 45}]}
