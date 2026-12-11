"""True-total ranking, airline comparison, and anti-spam deal threshold engine."""

from __future__ import annotations

import hashlib
from datetime import date, datetime, timezone

from .baggage import normalize_offer
from .config import Settings
from .models import (
    DealAlert,
    DealEvaluation,
    NormalizedFlightOffer,
    RawFlightOffer,
    TriggerReason,
)
from .storage import FlightTrackerStorage


def build_deal_key(
    offer: RawFlightOffer,
    granularity: str = "corridor_date",
) -> str:
    """Create the tracking key used for historical price comparison."""
    if granularity == "route_date":
        base = f"{offer.trip_type}:{offer.origin}-{offer.destination}:{offer.outbound_date}"
    else:
        base = f"{offer.trip_type}:{offer.outbound_date}"
    if offer.trip_type == "round_trip" and offer.return_date:
        return f"{base}:{offer.return_date}"
    return base


def build_alert_fingerprint(deal_key: str, winner: NormalizedFlightOffer) -> str:
    """Fingerprint identifying an identical deal price to prevent duplicate spam."""
    flight_sig = ",".join(winner.offer.flight_numbers) or winner.canonical_airline_code
    ret_sig = ""
    if winner.return_leg is not None:
        r = winner.return_leg.offer
        ret_sig = f"|{winner.return_leg.canonical_airline_code}|{r.origin}-{r.destination}|{r.outbound_date}"
    elif winner.offer.return_date:
        ret_sig = f"|rt|{winner.offer.return_date}"
    payload = (
        f"{deal_key}|{winner.canonical_airline_code}|{winner.offer.origin}|"
        f"{winner.offer.destination}|{flight_sig}|{winner.true_total_eur:.2f}{ret_sig}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def rank_and_filter_offers(
    raw_offers: list[RawFlightOffer],
    settings: Settings,
    scan_date: date | None = None,
) -> list[NormalizedFlightOffer]:
    """Normalize baggage costs for raw offers, filter by constraints, and sort by True Total Price."""
    rules_path = settings.resolve_rules_path()
    req = settings.baggage_requirement
    allowed_origins = set(settings.origin_list)
    allowed_dests = set(settings.destination_list)

    normalized: list[NormalizedFlightOffer] = []
    for raw in raw_offers:
        if raw.stops > settings.max_stops:
            continue
        item = normalize_offer(
            raw,
            req,
            rules_path,
            scan_date=scan_date,
            include_return_bags=settings.return_extra_baggage,
        )
        if allowed_origins and item.offer.origin not in allowed_origins:
            continue
        if allowed_dests and item.offer.destination not in allowed_dests:
            continue
        if settings.target_airlines_only and not item.is_target_airline:
            continue
        normalized.append(item)

    normalized.sort(
        key=lambda x: (
            x.true_total_eur,
            x.offer.duration_minutes or 9999,
            x.offer.stops,
            x.breakdown.base_fare_eur,
        )
    )
    return normalized


def _find_competitors(
    ranked: list[NormalizedFlightOffer],
) -> tuple[NormalizedFlightOffer | None, NormalizedFlightOffer | None]:
    """Return (next cheapest distinct airline offer, cheapest full-service airline offer)."""
    winner = ranked[0]
    next_distinct: NormalizedFlightOffer | None = None
    cheapest_full_service: NormalizedFlightOffer | None = None

    for item in ranked[1:]:
        if next_distinct is None and item.canonical_airline_code != winner.canonical_airline_code:
            next_distinct = item
        if cheapest_full_service is None and item.is_full_service:
            if item.canonical_airline_code != winner.canonical_airline_code:
                cheapest_full_service = item

    return next_distinct, cheapest_full_service


def evaluate_deals_for_key(
    deal_key: str,
    ranked_offers: list[NormalizedFlightOffer],
    settings: Settings,
    storage: FlightTrackerStorage,
    dry_run: bool = False,
) -> DealEvaluation:
    """Evaluate ranked offers against target budget and historical drop thresholds."""
    if not ranked_offers:
        return DealEvaluation(deal_key=deal_key, ranked_offers=[], suppressed_reason="no_matching_offers")

    if not dry_run:
        storage.record_offers(deal_key, ranked_offers)

    winner = ranked_offers[0]
    record = storage.get_lowest_record(deal_key)
    fingerprint = build_alert_fingerprint(deal_key, winner)

    if storage.has_recent_alert(fingerprint, settings.alert_cooldown_hours):
        if not dry_run and record:
            storage.upsert_lowest_record(
                deal_key=deal_key,
                all_time_low_eur=min(record.all_time_low_eur, winner.true_total_eur),
                reference_low_eur=record.reference_low_eur,
                best_airline=winner.canonical_airline_name if winner.true_total_eur < record.all_time_low_eur else record.best_airline,
                best_route=winner.route_label if winner.true_total_eur < record.all_time_low_eur else record.best_route,
            )
        return DealEvaluation(
            deal_key=deal_key,
            ranked_offers=ranked_offers,
            suppressed_reason="duplicate_within_cooldown",
        )

    trigger_reasons: list[TriggerReason] = []
    previous_lowest = record.reference_low_eur if record else None
    price_drop: float | None = None

    # Rule 1: Drops below target budget (without spamming same/barely-changed price)
    if winner.true_total_eur <= settings.target_budget_eur:
        if record is None or record.last_alerted_price_eur is None:
            trigger_reasons.append("below_target_budget")
        elif record.last_alerted_price_eur > settings.target_budget_eur:
            trigger_reasons.append("below_target_budget")
        elif (record.last_alerted_price_eur - winner.true_total_eur) >= settings.min_price_drop_eur:
            trigger_reasons.append("below_target_budget")

    # Rule 2: Beats previously recorded lowest price by >= min_price_drop_eur (only if within drop cap)
    within_drop_cap = (
        settings.max_drop_alert_price_eur <= 0
        or winner.true_total_eur <= settings.max_drop_alert_price_eur
    )
    would_beat_prev_low = (
        record is not None
        and round(record.reference_low_eur - winner.true_total_eur, 2) >= settings.min_price_drop_eur
    )
    if record is not None and within_drop_cap and would_beat_prev_low:
        delta = round(record.reference_low_eur - winner.true_total_eur, 2)
        trigger_reasons.append("beats_previous_lowest")
        price_drop = delta

    if not trigger_reasons:
        if not dry_run:
            if record is None:
                storage.upsert_lowest_record(
                    deal_key=deal_key,
                    all_time_low_eur=winner.true_total_eur,
                    reference_low_eur=winner.true_total_eur,
                    best_airline=winner.canonical_airline_name,
                    best_route=winner.route_label,
                )
            else:
                new_all_time = min(record.all_time_low_eur, winner.true_total_eur)
                improved = winner.true_total_eur < record.all_time_low_eur
                storage.upsert_lowest_record(
                    deal_key=deal_key,
                    all_time_low_eur=new_all_time,
                    reference_low_eur=record.reference_low_eur,
                    best_airline=winner.canonical_airline_name if improved else record.best_airline,
                    best_route=winner.route_label if improved else record.best_route,
                )
        suppressed = (
            "above_drop_price_cap"
            if (would_beat_prev_low and not within_drop_cap)
            else "above_budget_and_no_significant_drop"
        )
        return DealEvaluation(
            deal_key=deal_key,
            ranked_offers=ranked_offers,
            suppressed_reason=suppressed,
        )

    next_distinct, cheapest_full_service = _find_competitors(ranked_offers)
    savings_next = (
        round(next_distinct.true_total_eur - winner.true_total_eur, 2)
        if next_distinct is not None
        else None
    )
    savings_fs = (
        round(cheapest_full_service.true_total_eur - winner.true_total_eur, 2)
        if cheapest_full_service is not None
        else None
    )

    alert = DealAlert(
        deal_key=deal_key,
        winner=winner,
        trigger_reasons=trigger_reasons,
        previous_lowest_eur=previous_lowest,
        price_drop_eur=price_drop,
        next_cheapest_airline_name=next_distinct.canonical_airline_name if next_distinct else None,
        next_cheapest_airline_offer=next_distinct,
        savings_vs_next_airline_eur=savings_next,
        cheapest_full_service_offer=cheapest_full_service,
        savings_vs_full_service_eur=savings_fs,
    )

    if not dry_run:
        now = datetime.now(timezone.utc)
        new_all_time = min(record.all_time_low_eur, winner.true_total_eur) if record else winner.true_total_eur
        new_ref = min(record.reference_low_eur, winner.true_total_eur) if record else winner.true_total_eur
        storage.upsert_lowest_record(
            deal_key=deal_key,
            all_time_low_eur=new_all_time,
            reference_low_eur=new_ref,
            best_airline=winner.canonical_airline_name,
            best_route=winner.route_label,
            last_alerted_price_eur=winner.true_total_eur,
            last_alerted_at=now,
        )

    return DealEvaluation(deal_key=deal_key, ranked_offers=ranked_offers, alert=alert)
