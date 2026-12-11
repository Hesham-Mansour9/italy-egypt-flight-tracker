"""Short-stay (1-7 days) Milan <-> Egypt combination & tournament ranking engine."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta

from .baggage import normalize_offer
from .config import Settings
from .models import NormalizedFlightOffer, PriceBreakdown, RawFlightOffer


def _parse_dt(dt_str: str) -> datetime | None:
    raw = (dt_str or "").strip()
    if len(raw) < 16:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(raw[:19], fmt)
        except ValueError:
            continue
    return None


def _turnaround_is_valid(
    out_offer: RawFlightOffer,
    ret_offer: RawFlightOffer,
    min_hours: float,
) -> bool:
    """Ensure return leg departs at least `min_hours` after outbound arrival."""
    if out_offer.outbound_date != ret_offer.outbound_date and (
        date.fromisoformat(ret_offer.outbound_date) - date.fromisoformat(out_offer.outbound_date)
    ).days >= 2:
        return True
    arr_dt = _parse_dt(out_offer.arrival_dt)
    dep_dt = _parse_dt(ret_offer.departure_dt)
    if arr_dt is None or dep_dt is None:
        return True
    return (dep_dt - arr_dt) >= timedelta(hours=min_hours)


def _normalize_pool(
    raw_offers: list[RawFlightOffer],
    settings: Settings,
    allowed_origins: set[str],
    allowed_dests: set[str],
    is_return_leg: bool = False,
    scan_date: date | None = None,
    include_return_bags: bool = True,
) -> list[NormalizedFlightOffer]:
    rules_path = settings.resolve_rules_path()
    req = settings.return_baggage_requirement if is_return_leg else settings.baggage_requirement

    normalized: list[NormalizedFlightOffer] = []
    for raw in raw_offers:
        if raw.stops > settings.max_stops:
            continue
        item = normalize_offer(
            raw,
            req,
            rules_path,
            scan_date=scan_date,
            include_return_bags=include_return_bags,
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


def _prune_per_route_carrier(
    offers: list[NormalizedFlightOffer],
    limit_per_group: int = 4,
) -> dict[str, list[NormalizedFlightOffer]]:
    """Group offers by outbound_date and keep cheapest `limit_per_group` per carrier/route."""
    by_date_group: dict[tuple[str, str, str, str], list[NormalizedFlightOffer]] = defaultdict(list)
    for item in offers:
        key = (
            item.offer.outbound_date,
            item.canonical_airline_code,
            item.offer.origin,
            item.offer.destination,
        )
        if len(by_date_group[key]) < limit_per_group:
            by_date_group[key].append(item)

    by_date: dict[str, list[NormalizedFlightOffer]] = defaultdict(list)
    for (out_date, _, _, _), group in by_date_group.items():
        by_date[out_date].extend(group)
    return by_date


def _combine_two_one_ways(
    out_item: NormalizedFlightOffer,
    ret_item: NormalizedFlightOffer,
    stay_days: int,
) -> NormalizedFlightOffer:
    out_raw = out_item.offer
    ret_raw = ret_item.offer
    out_b = out_item.breakdown
    ret_b = ret_item.breakdown

    combined_warnings = list(dict.fromkeys([*out_b.warnings, *ret_b.warnings]))
    same_airline = out_item.canonical_airline_code == ret_item.canonical_airline_code
    airline_code = (
        out_item.canonical_airline_code
        if same_airline
        else f"{out_item.canonical_airline_code}+{ret_item.canonical_airline_code}"
    )
    airline_name = (
        out_item.canonical_airline_name
        if same_airline
        else f"{out_item.canonical_airline_name} + {ret_item.canonical_airline_name}"
    )

    combined_raw = out_raw.model_copy(
        update={
            "airline_name": out_item.canonical_airline_name,
            "trip_type": "short_stay_combo",
            "return_date": ret_raw.outbound_date,
            "return_departure_dt": ret_raw.departure_dt,
            "return_arrival_dt": ret_raw.arrival_dt,
            "duration_minutes": (out_raw.duration_minutes or 0) + (ret_raw.duration_minutes or 0),
        }
    )

    combined_breakdown = PriceBreakdown(
        base_fare_eur=round(out_b.base_fare_eur + ret_b.base_fare_eur, 2),
        carry_on_fee_eur=round(out_b.carry_on_fee_eur + ret_b.carry_on_fee_eur, 2),
        carry_on_note=out_b.carry_on_note,
        checked_bag_fee_eur=round(out_b.checked_bag_fee_eur + ret_b.checked_bag_fee_eur, 2),
        checked_bag_note=out_b.checked_bag_note,
        checked_allowance_kg=out_b.checked_allowance_kg,
        personal_item_limit=out_b.personal_item_limit,
        carry_on_limit=out_b.carry_on_limit,
        checked_bag_limit=out_b.checked_bag_limit,
        base_only_limit=out_b.base_only_limit,
        true_total_eur=round(out_b.true_total_eur + ret_b.true_total_eur, 2),
        fee_source=out_b.fee_source,
        season_tier=out_b.season_tier,
        warnings=combined_warnings,
    )

    return NormalizedFlightOffer(
        offer=combined_raw,
        canonical_airline_code=airline_code,
        canonical_airline_name=airline_name,
        is_full_service=out_item.is_full_service and ret_item.is_full_service,
        is_target_airline=out_item.is_target_airline and ret_item.is_target_airline,
        breakdown=combined_breakdown,
        return_leg=ret_item,
        stay_days=stay_days,
        booking_strategy="two_one_ways",
    )


def build_short_stay_offers_by_date(
    outbound_raw: list[RawFlightOffer],
    return_raw: list[RawFlightOffer],
    round_trip_raw: list[RawFlightOffer],
    settings: Settings,
    scan_date: date | None = None,
) -> dict[str, list[NormalizedFlightOffer]]:
    """Pair outbound (with bags) + return (no extra bags) across 1-7d stays and rank against RTs."""
    milan_origins = set(settings.origin_list)
    outbound_egypt_dests = set(settings.destination_list)
    return_egypt_origins = set(settings.return_origin_list)

    norm_out = _normalize_pool(
        outbound_raw,
        settings,
        allowed_origins=milan_origins,
        allowed_dests=outbound_egypt_dests,
        is_return_leg=False,
        scan_date=scan_date,
    )
    norm_ret = _normalize_pool(
        return_raw,
        settings,
        allowed_origins=return_egypt_origins,
        allowed_dests=milan_origins,
        is_return_leg=True,
        scan_date=scan_date,
    )
    norm_rt = _normalize_pool(
        round_trip_raw,
        settings,
        allowed_origins=milan_origins,
        allowed_dests=outbound_egypt_dests,
        is_return_leg=False,
        scan_date=scan_date,
        include_return_bags=settings.return_extra_baggage,
    )

    out_by_date = _prune_per_route_carrier(norm_out, limit_per_group=4)
    ret_by_date = _prune_per_route_carrier(norm_ret, limit_per_group=4)

    rt_by_date: dict[str, list[NormalizedFlightOffer]] = defaultdict(list)
    for rt_item in norm_rt:
        if not rt_item.offer.return_date:
            continue
        stay = (
            date.fromisoformat(rt_item.offer.return_date)
            - date.fromisoformat(rt_item.offer.outbound_date)
        ).days
        if settings.min_stay_days <= stay <= settings.max_stay_days:
            rt_by_date[rt_item.offer.outbound_date].append(
                rt_item.model_copy(
                    update={
                        "stay_days": stay,
                        "booking_strategy": "round_trip_same_airline",
                    }
                )
            )

    ranked_by_date: dict[str, list[NormalizedFlightOffer]] = {}
    all_out_dates = sorted(set(out_by_date) | set(rt_by_date))

    for out_date_str in all_out_dates:
        out_dt = date.fromisoformat(out_date_str)
        candidates: list[NormalizedFlightOffer] = list(rt_by_date.get(out_date_str, []))

        for out_item in out_by_date.get(out_date_str, []):
            for stay in range(settings.min_stay_days, settings.max_stay_days + 1):
                ret_date_str = (out_dt + timedelta(days=stay)).isoformat()
                for ret_item in ret_by_date.get(ret_date_str, []):
                    if not _turnaround_is_valid(out_item.offer, ret_item.offer, settings.min_turnaround_hours):
                        continue
                    candidates.append(_combine_two_one_ways(out_item, ret_item, stay))

        if not candidates:
            continue

        # Sort by cheapest combined True Total, then shortest stay (1d preferred), then duration
        candidates.sort(
            key=lambda x: (
                x.true_total_eur,
                x.stay_days if x.stay_days is not None else 99,
                x.offer.duration_minutes or 9999,
                x.offer.stops,
            )
        )

        # Annotate winner with shorter-stay alternative if winner stay > min_stay_days
        winner = candidates[0]
        if winner.stay_days is not None and winner.stay_days > settings.min_stay_days:
            shorter = next(
                (
                    c
                    for c in candidates[1:]
                    if c.stay_days is not None
                    and c.stay_days < winner.stay_days
                    and c.true_total_eur <= max(settings.target_budget_eur, winner.true_total_eur + 30.0)
                ),
                None,
            )
            if shorter is not None:
                ret_info = shorter.offer.return_date or ""
                alt_note = (
                    f"{shorter.stay_days}-day stay (return {ret_info} via {shorter.canonical_airline_name}): "
                    f"€{shorter.true_total_eur:.2f}"
                )
                candidates[0] = winner.model_copy(update={"shorter_stay_alternative": alt_note})

        ranked_by_date[out_date_str] = candidates

    return ranked_by_date
