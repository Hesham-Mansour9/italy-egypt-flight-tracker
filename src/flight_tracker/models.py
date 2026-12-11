"""Domain models for flight offers, baggage normalization, and deal evaluation."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

TripType = Literal["short_stay_combo", "one_way", "round_trip"]
BookingStrategy = Literal["single_ticket", "two_one_ways", "round_trip_same_airline"]
FeeSource = Literal["included", "live_api", "airline_tariff_rulebook"]
TriggerReason = Literal["below_target_budget", "beats_previous_lowest"]


class BaggageRequirement(BaseModel):
    """Traveler baggage configuration used to compute True Total Price."""

    personal_item: bool = True
    carry_on: bool = True
    carry_on_weight_kg: int = Field(default=10, ge=0, le=20)
    checked_bag: bool = True
    checked_bag_weight_kg: int = Field(default=23, ge=0, le=40)


class RawFlightOffer(BaseModel):
    """Normalized provider output prior to baggage normalization."""

    provider: str
    airline_code: str
    airline_name: str
    flight_numbers: list[str] = Field(default_factory=list)
    origin: str
    destination: str
    origin_name: str = ""
    destination_name: str = ""
    departure_dt: str
    arrival_dt: str
    outbound_date: str
    return_date: str | None = None
    return_departure_dt: str | None = None
    return_arrival_dt: str | None = None
    trip_type: TripType = "one_way"
    stops: int = 0
    duration_minutes: int = 0
    base_fare_eur: float
    fare_brand: str | None = None
    included_carry_on_bags: int | None = None
    included_checked_bags: int | None = None
    included_checked_weight_kg: int | None = None
    api_carry_on_fee_eur: float | None = None
    api_checked_bag_fee_eur: float | None = None
    booking_url: str = ""
    booking_token: str | None = None


class PriceBreakdown(BaseModel):
    """Exact breakdown from base fare + baggage fees to True Total Price."""

    base_fare_eur: float
    carry_on_fee_eur: float = 0.0
    carry_on_note: str = "Included"
    checked_bag_fee_eur: float = 0.0
    checked_bag_note: str = "Included"
    checked_allowance_kg: int = 0
    personal_item_limit: str = ""
    carry_on_limit: str = ""
    checked_bag_limit: str = ""
    base_only_limit: str = ""
    true_total_eur: float
    fee_source: FeeSource = "airline_tariff_rulebook"
    season_tier: str = "shoulder"
    warnings: list[str] = Field(default_factory=list)


class NormalizedFlightOffer(BaseModel):
    """A flight offer enriched with canonical airline info and True Total Price."""

    offer: RawFlightOffer
    canonical_airline_code: str
    canonical_airline_name: str
    is_full_service: bool
    is_target_airline: bool
    breakdown: PriceBreakdown
    return_leg: NormalizedFlightOffer | None = None
    stay_days: int | None = None
    booking_strategy: BookingStrategy = "single_ticket"
    shorter_stay_alternative: str | None = None

    @property
    def true_total_eur(self) -> float:
        return self.breakdown.true_total_eur

    @property
    def route_label(self) -> str:
        return f"{self.offer.origin} -> {self.offer.destination}"


class LowestRecord(BaseModel):
    """Persisted lowest-price state for a tracked deal key."""

    deal_key: str
    all_time_low_eur: float
    reference_low_eur: float
    last_alerted_price_eur: float | None = None
    last_alerted_at: datetime | None = None
    best_airline: str
    best_route: str


class DealAlert(BaseModel):
    """Alert payload generated when a deal meets budget or price-drop thresholds."""

    deal_key: str
    winner: NormalizedFlightOffer
    trigger_reasons: list[TriggerReason]
    previous_lowest_eur: float | None = None
    price_drop_eur: float | None = None
    next_cheapest_airline_name: str | None = None
    next_cheapest_airline_offer: NormalizedFlightOffer | None = None
    savings_vs_next_airline_eur: float | None = None
    cheapest_full_service_offer: NormalizedFlightOffer | None = None
    savings_vs_full_service_eur: float | None = None


class DealEvaluation(BaseModel):
    """Complete evaluation outcome for one date/corridor scan."""

    deal_key: str
    ranked_offers: list[NormalizedFlightOffer]
    alert: DealAlert | None = None
    suppressed_reason: str | None = None
