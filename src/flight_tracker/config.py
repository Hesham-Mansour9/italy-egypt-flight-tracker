"""Application settings loaded from environment variables and .env."""

from __future__ import annotations

import time
from datetime import date, timedelta
from math import ceil
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from .airports import RED_SEA_HUBS, canonical_airport
from .models import BaggageRequirement, TripType


def _parse_csv(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


class Settings(BaseSettings):
    """Typed configuration for routes, baggage, thresholds, providers, and alerts."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Route & Airports
    origins: str = "MXP,BGY,LIN"
    destinations: str = "CAI"
    return_origins: str = "CAI,SPX,ALY,SSH,HRG"
    include_red_sea_hubs: bool = False
    trip_type: TripType = "short_stay_combo"
    date_from: str = ""
    date_to: str = ""
    lookahead_days_start: int = Field(default=1, ge=1, le=365)
    lookahead_days_end: int = Field(default=45, ge=1, le=365)
    departure_weekdays: str = ""
    return_stay_days: int = Field(default=7, ge=1, le=90)
    min_stay_days: int = Field(default=1, ge=1, le=30)
    max_stay_days: int = Field(default=7, ge=1, le=60)
    min_turnaround_hours: float = Field(default=4.0, ge=0.0, le=24.0)
    include_same_airline_round_trips: bool = True
    max_stops: int = Field(default=1, ge=0, le=3)
    max_dates_per_run: int = Field(default=45, ge=1, le=90)
    date_sampling_mode: Literal["rotating", "even"] = "rotating"
    target_airlines_only: bool = True

    # Baggage Requirements
    require_personal_item: bool = True
    require_carry_on: bool = True
    carry_on_weight_kg: int = Field(default=10, ge=0, le=20)
    require_checked_bag: bool = True
    checked_bag_weight_kg: int = Field(default=23, ge=0, le=40)
    return_extra_baggage: bool = False

    # Deal Thresholds & Anti-Spam
    target_budget_eur: float = Field(default=300.0, gt=0)
    min_price_drop_eur: float = Field(default=10.0, ge=1.0)
    max_drop_alert_price_eur: float = Field(default=300.0, ge=0.0)
    alert_cooldown_hours: int = Field(default=12, ge=0)
    tracking_granularity: Literal["corridor_date", "route_date"] = "corridor_date"

    # Providers & Quota Guard
    provider_mode: Literal["auto", "serpapi", "duffel", "google_flights_direct", "kiwi", "mock"] = "auto"
    serpapi_api_key: str = ""
    serpapi_fetch_booking_options: bool = False
    serpapi_daily_limit: int = Field(default=8, ge=1)
    serpapi_monthly_limit: int = Field(default=200, ge=1)

    duffel_access_token: str = ""
    duffel_daily_limit: int = Field(default=40, ge=1)
    duffel_monthly_limit: int = Field(default=1200, ge=1)

    search_cache_ttl_minutes: int = Field(default=8, ge=0)

    # Notifications
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    daily_heartbeat_enabled: bool = False
    heartbeat_interval_hours: int = Field(default=6, ge=1, le=24)
    daily_heartbeat_hour_utc: int = Field(default=7, ge=0, le=23)
    zero_offers_alert_enabled: bool = True
    ntfy_topic: str = ""
    ntfy_base_url: str = "https://ntfy.sh"
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from_email: str = ""
    smtp_to_email: str = ""
    always_send_email: bool = False

    # Storage & Rules
    db_path: str = "data/flight_tracker.db"
    baggage_rules_path: str = ""

    @property
    def origin_list(self) -> list[str]:
        return [canonical_airport(code) for code in _parse_csv(self.origins)]

    @property
    def destination_list(self) -> list[str]:
        dests = [canonical_airport(code) for code in _parse_csv(self.destinations)]
        if self.include_red_sea_hubs:
            for hub in RED_SEA_HUBS:
                if hub not in dests:
                    dests.append(hub)
        return list(dict.fromkeys(dests))

    @property
    def return_origin_list(self) -> list[str]:
        raw_codes = _parse_csv(self.return_origins) if self.return_origins.strip() else []
        origins = [canonical_airport(code) for code in raw_codes] if raw_codes else list(self.destination_list)
        if self.include_red_sea_hubs:
            for hub in RED_SEA_HUBS:
                if hub not in origins:
                    origins.append(hub)
        return list(dict.fromkeys(origins))

    @property
    def baggage_requirement(self) -> BaggageRequirement:
        return BaggageRequirement(
            personal_item=self.require_personal_item,
            carry_on=self.require_carry_on,
            carry_on_weight_kg=self.carry_on_weight_kg,
            checked_bag=self.require_checked_bag,
            checked_bag_weight_kg=self.checked_bag_weight_kg,
        )

    @property
    def return_baggage_requirement(self) -> BaggageRequirement:
        if self.return_extra_baggage:
            return self.baggage_requirement
        return BaggageRequirement(
            personal_item=True,
            carry_on=False,
            carry_on_weight_kg=0,
            checked_bag=False,
            checked_bag_weight_kg=0,
        )

    def resolve_rules_path(self) -> Path:
        if self.baggage_rules_path:
            return Path(self.baggage_rules_path)
        return Path(__file__).resolve().parents[2] / "config" / "airline_baggage_rules.yaml"

    def resolve_search_dates(
        self,
        reference_today: date | None = None,
        rotation_slot: int | None = None,
    ) -> list[tuple[str, str | None]]:
        """Build bounded list of (outbound_date, return_date) ISO tuples to query."""
        today = reference_today or date.today()
        start = date.fromisoformat(self.date_from) if self.date_from else today + timedelta(days=self.lookahead_days_start)
        end = date.fromisoformat(self.date_to) if self.date_to else today + timedelta(days=self.lookahead_days_end)
        if end < start:
            end = start

        allowed_weekdays: set[int] | None = None
        if self.departure_weekdays.strip():
            allowed_weekdays = {int(x) for x in _parse_csv(self.departure_weekdays) if x.isdigit()}

        candidates: list[date] = []
        cursor = start
        while cursor <= end:
            if allowed_weekdays is None or cursor.weekday() in allowed_weekdays:
                candidates.append(cursor)
            cursor += timedelta(days=1)

        if not candidates:
            candidates = [start]

        if len(candidates) > self.max_dates_per_run:
            if self.date_sampling_mode == "rotating":
                num_batches = ceil(len(candidates) / self.max_dates_per_run)
                slot = (int(time.time() // 600) if rotation_slot is None else rotation_slot) % num_batches
                candidates = candidates[slot::num_batches][: self.max_dates_per_run]
            else:
                step = (len(candidates) - 1) / max(1, self.max_dates_per_run - 1)
                indices = sorted({round(i * step) for i in range(self.max_dates_per_run)})
                candidates = [candidates[idx] for idx in indices]

        pairs: list[tuple[str, str | None]] = []
        for out_dt in candidates:
            ret_str = (out_dt + timedelta(days=self.return_stay_days)).isoformat() if self.trip_type == "round_trip" else None
            pairs.append((out_dt.isoformat(), ret_str))
        return pairs
