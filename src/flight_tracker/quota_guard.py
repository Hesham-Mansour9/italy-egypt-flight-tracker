"""Rate-limit and API quota guard preventing free-tier overages."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .storage import FlightTrackerStorage


class QuotaExceededError(RuntimeError):
    """Raised when a provider exceeds its configured daily or monthly call budget."""


class QuotaGuard:
    """Tracks per-provider daily/monthly API request limits and response TTL caching."""

    def __init__(
        self,
        storage: FlightTrackerStorage,
        limits: dict[str, tuple[int, int]],
        cache_ttl_minutes: int = 25,
    ) -> None:
        """Initialize with `limits` mapping provider -> (daily_limit, monthly_limit)."""
        self.storage = storage
        self.limits = limits
        self.cache_ttl_minutes = cache_ttl_minutes

    @staticmethod
    def _period_keys(now: datetime | None = None) -> tuple[str, str]:
        current = now or datetime.now(timezone.utc)
        return current.strftime("%Y-%m-%d"), current.strftime("%Y-%m")

    def can_spend(self, provider: str, cost: int = 1, now: datetime | None = None) -> bool:
        if provider not in self.limits:
            return True
        daily_limit, monthly_limit = self.limits[provider]
        day_key, month_key = self._period_keys(now)
        day_used, month_used = self.storage.get_quota_usage(provider, day_key, month_key)
        return (day_used + cost) <= daily_limit and (month_used + cost) <= monthly_limit

    def spend(self, provider: str, cost: int = 1, now: datetime | None = None) -> None:
        if not self.can_spend(provider, cost=cost, now=now):
            day_key, month_key = self._period_keys(now)
            day_used, month_used = self.storage.get_quota_usage(provider, day_key, month_key)
            daily_limit, monthly_limit = self.limits.get(provider, (0, 0))
            raise QuotaExceededError(
                f"Quota exceeded for '{provider}': daily {day_used}/{daily_limit}, monthly {month_used}/{monthly_limit}."
            )
        day_key, month_key = self._period_keys(now)
        self.storage.increment_quota_usage(provider, day_key, month_key, cost=cost)

    def get_usage_summary(self, now: datetime | None = None) -> dict[str, dict[str, int]]:
        day_key, month_key = self._period_keys(now)
        summary: dict[str, dict[str, int]] = {}
        for provider, (daily_limit, monthly_limit) in self.limits.items():
            day_used, month_used = self.storage.get_quota_usage(provider, day_key, month_key)
            summary[provider] = {
                "daily_used": day_used,
                "daily_limit": daily_limit,
                "monthly_used": month_used,
                "monthly_limit": monthly_limit,
            }
        return summary

    def get_cached(
        self,
        provider: str,
        params: dict[str, Any],
        ttl_override_minutes: int | None = None,
    ) -> Any | None:
        key = self.storage.build_cache_key(provider, params)
        ttl = self.cache_ttl_minutes if ttl_override_minutes is None else ttl_override_minutes
        return self.storage.get_cached_response(key, ttl)

    def put_cache(self, provider: str, params: dict[str, Any], payload: Any) -> None:
        key = self.storage.build_cache_key(provider, params)
        self.storage.set_cached_response(key, provider, payload)
