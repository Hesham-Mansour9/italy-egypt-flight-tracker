"""Baggage Normalization Engine: computes True Total Price across LCCs and full-service carriers."""

from __future__ import annotations

from datetime import date
from functools import lru_cache
from math import ceil
from pathlib import Path
from typing import Any

import yaml

from .airports import build_direct_booking_url, canonical_airport
from .models import (
    BaggageRequirement,
    FeeSource,
    NormalizedFlightOffer,
    PriceBreakdown,
    RawFlightOffer,
)


@lru_cache(maxsize=4)
def load_baggage_rules(rules_path: str | Path) -> dict[str, Any]:
    """Load and cache YAML airline baggage rules."""
    path = Path(rules_path)
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    return data.get("airlines", {})


def resolve_airline_entry(
    airline_code: str,
    airline_name: str,
    rules: dict[str, Any],
) -> tuple[str, dict[str, Any] | None]:
    """Resolve an offer's airline code/name to a canonical target airline rule entry."""
    code_upper = (airline_code or "").strip().upper()
    name_lower = (airline_name or "").strip().lower()

    if code_upper in rules:
        entry = rules[code_upper]
        if "alias_of" in entry:
            target_code = entry["alias_of"]
            return target_code, rules[target_code]
        return code_upper, entry

    for key, entry in rules.items():
        if "alias_of" in entry:
            continue
        aliases = [str(a).lower() for a in entry.get("aliases", [])]
        if name_lower and any(alias == name_lower or alias in name_lower for alias in aliases):
            return key, entry

    return code_upper or "UNK", None


def get_season_tier(outbound_date_str: str, scan_date: date | None = None) -> str:
    """Classify travel date + booking lead time into low, shoulder, or peak baggage tier."""
    today = scan_date or date.today()
    try:
        dep_date = date.fromisoformat(outbound_date_str[:10])
    except ValueError:
        return "shoulder"

    days_until = (dep_date - today).days
    month, day = dep_date.month, dep_date.day

    is_winter_peak = (month == 12 and day >= 15) or (month == 1 and day <= 10)
    is_summer_peak = (month == 6 and day >= 15) or month in {7, 8} or (month == 9 and day <= 15)
    if is_winter_peak or is_summer_peak or days_until < 10:
        return "peak"

    is_low_months = (month == 11) or (month == 12 and day < 15) or (month == 1 and day > 10) or month in {2, 3}
    if is_low_months and days_until > 25:
        return "low"

    return "shoulder"


def _is_classic_brand(fare_brand: str | None, entry: dict[str, Any]) -> bool | None:
    if not fare_brand:
        return None
    brand_lower = fare_brand.lower()
    if any(kw in brand_lower for kw in entry.get("classic_brand_keywords", [])):
        return True
    if any(kw in brand_lower for kw in entry.get("light_brand_keywords", [])):
        return False
    return None


def _lookup_checked_tier_fee(
    weight_kg: int,
    tiers: list[dict[str, Any]],
    season_tier: str,
) -> tuple[float, str, int]:
    """Select the smallest checked bag weight tier >= requested weight."""
    if not tiers:
        return 0.0, "No tier table", weight_kg

    for tier in tiers:
        max_kg = int(tier["max_kg"])
        if weight_kg <= max_kg:
            if tier.get("base_23kg_tier"):
                base_23_tier = next(t for t in tiers if int(t["max_kg"]) == 23)
                base_fee = float(base_23_tier["fees"][season_tier])
                extra_blocks = max(0, ceil((weight_kg - 23) / 3))
                extra_fee = extra_blocks * float(tier.get("extra_per_3kg_eur", 15.0))
                matched_kg = 23 + extra_blocks * 3
                return round(base_fee + extra_fee, 2), f"23kg + {extra_blocks * 3}kg upgrade ({season_tier})", matched_kg
            fee = float(tier["fees"][season_tier])
            return fee, f"{max_kg}kg tier ({season_tier})", max_kg

    # Exceeds highest tier: return highest tier + excess note
    top = tiers[-1]
    top_kg = int(top["max_kg"])
    if "fees" in top:
        return float(top["fees"][season_tier]), f"Max {top_kg}kg tier + excess risk", top_kg
    return 0.0, "Exceeds max tier", top_kg


def _compute_carry_on_component(
    offer: RawFlightOffer,
    requirement: BaggageRequirement,
    entry: dict[str, Any] | None,
    season_tier: str,
    direction_multiplier: int,
    warnings: list[str],
) -> tuple[float, str, FeeSource]:
    if not requirement.carry_on:
        return 0.0, "Not required", "included"

    if offer.api_carry_on_fee_eur is not None:
        return round(offer.api_carry_on_fee_eur, 2), "Live API carry-on fee", "live_api"

    if offer.included_carry_on_bags is not None and offer.included_carry_on_bags >= 1:
        if entry:
            max_kg = int(entry["included"].get("carry_on_max_kg", 8))
            if requirement.carry_on_weight_kg > max_kg:
                warnings.append(
                    f"Requested {requirement.carry_on_weight_kg}kg carry-on exceeds {entry['canonical_name']} {max_kg}kg cabin limit."
                )
        return 0.0, "Included in fare", "included"

    if entry is None:
        if offer.included_carry_on_bags == 0:
            fee = round(25.0 * direction_multiplier, 2)
            return fee, "Estimated cabin bag fee", "airline_tariff_rulebook"
        return 0.0, "Assumed included", "included"

    included = entry["included"]
    if included.get("carry_on_bags", 0) >= 1 and offer.included_carry_on_bags != 0:
        max_kg = int(included.get("carry_on_max_kg", 8))
        if requirement.carry_on_weight_kg > max_kg:
            warnings.append(
                f"Requested {requirement.carry_on_weight_kg}kg carry-on exceeds {entry['canonical_name']} {max_kg}kg cabin limit."
            )
        return 0.0, f"Included ({max_kg}kg max)", "included"

    per_dir = float(entry["carry_on_fee_eur"][season_tier])
    total = round(per_dir * direction_multiplier, 2)
    label = "WIZZ Priority" if entry["canonical_name"] == "Wizz Air" else "Large cabin bag"
    return total, f"{label} ({season_tier}, x{direction_multiplier})", "airline_tariff_rulebook"


def _compute_checked_component(
    offer: RawFlightOffer,
    requirement: BaggageRequirement,
    entry: dict[str, Any] | None,
    season_tier: str,
    direction_multiplier: int,
    warnings: list[str],
) -> tuple[float, str, FeeSource, int]:
    if not requirement.checked_bag or requirement.checked_bag_weight_kg <= 0:
        if offer.included_checked_bags is not None and offer.included_checked_bags >= 1:
            per_bag = offer.included_checked_weight_kg or (int(entry["included"].get("checked_max_kg", 23)) if entry else 23)
            return 0.0, "Not required", "included", per_bag * offer.included_checked_bags
        return 0.0, "Not required", "included", 0

    req_kg = requirement.checked_bag_weight_kg

    if offer.api_checked_bag_fee_eur is not None:
        return round(offer.api_checked_bag_fee_eur, 2), "Live API checked bag fee", "live_api", req_kg

    # Explicit inclusion reported by API
    if offer.included_checked_bags is not None and offer.included_checked_bags >= 1:
        per_bag_kg = offer.included_checked_weight_kg or (
            int(entry["included"].get("checked_max_kg", 23)) if entry else 23
        )
        total_included_kg = per_bag_kg * offer.included_checked_bags
        if req_kg <= total_included_kg:
            return 0.0, f"Included ({total_included_kg}kg)", "included", total_included_kg
        if entry:
            fee_per_dir, note, tier_kg = _lookup_checked_tier_fee(req_kg, entry.get("checked_tiers_kg", []), season_tier)
            if fee_per_dir > 0:
                return round(fee_per_dir * direction_multiplier, 2), note, "airline_tariff_rulebook", tier_kg
        warnings.append(f"Requested {req_kg}kg exceeds standard {total_included_kg}kg checked bag limit.")
        return 0.0, f"Included ({total_included_kg}kg; overweight warning)", "included", total_included_kg

    if entry is None:
        if offer.included_checked_bags == 0 or offer.included_checked_bags is None:
            return round(45.0 * direction_multiplier, 2), "Estimated checked bag fee", "airline_tariff_rulebook", req_kg
        return 0.0, "Assumed included", "included", req_kg

    # Branded or hybrid carriers (ITA Airways, Neos, Air Cairo)
    brand_is_classic = _is_classic_brand(offer.fare_brand, entry)
    base_included_bags = int(entry["included"].get("checked_bags", 0))
    base_included_kg = int(entry["included"].get("checked_max_kg", 23))
    total_base_kg = base_included_kg * max(1, base_included_bags)

    # Full-service carriers (EgyptAir, Nile Air) or Classic/Relax branded fares
    if offer.included_checked_bags == 0:
        is_excluded = True
    elif brand_is_classic is True:
        is_excluded = False
    elif brand_is_classic is False:
        is_excluded = True
    elif entry.get("assume_light_when_unknown"):
        is_excluded = True
    else:
        is_excluded = base_included_bags == 0

    if not is_excluded and req_kg <= total_base_kg:
        return 0.0, f"Included ({total_base_kg}kg)", "included", total_base_kg

    if not is_excluded and req_kg > total_base_kg:
        fee_per_dir, note, tier_kg = _lookup_checked_tier_fee(req_kg, entry.get("checked_tiers_kg", []), season_tier)
        if fee_per_dir == 0.0 and entry.get("checked_tiers_kg"):
            for t in entry["checked_tiers_kg"]:
                if req_kg <= int(t["max_kg"]) and t.get("overweight_note"):
                    warnings.append(str(t["overweight_note"]))
        return (
            round(fee_per_dir * direction_multiplier, 2),
            f"{note} (x{direction_multiplier})",
            "airline_tariff_rulebook",
            max(tier_kg, total_base_kg),
        )

    if offer.included_checked_bags == 0 and entry.get("explicit_excluded_checked_fee_eur") is not None:
        fee_per_dir = float(entry["explicit_excluded_checked_fee_eur"])
        return round(fee_per_dir * direction_multiplier, 2), f"Promo fare bag add-on (x{direction_multiplier})", "airline_tariff_rulebook", max(req_kg, 23)

    fee_per_dir, note, tier_kg = _lookup_checked_tier_fee(req_kg, entry.get("checked_tiers_kg", []), season_tier)
    return round(fee_per_dir * direction_multiplier, 2), f"{note} (x{direction_multiplier})", "airline_tariff_rulebook", tier_kg


def _resolve_baggage_limits(
    entry: dict[str, Any] | None,
    checked_allowance_kg: int,
) -> tuple[str, str, str, str]:
    """Return (personal_item_limit, carry_on_limit, checked_bag_limit, base_only_limit)."""
    limits = entry.get("limits", {}) if entry else {}
    included = entry.get("included", {}) if entry else {}

    personal_limit = str(limits.get("personal_item") or "Small under-seat personal item")
    default_carry = f"{included.get('carry_on_dims', '55x40x20 cm')}, max {included.get('carry_on_max_kg', 8)} kg"
    carry_limit = str(limits.get("carry_on") or default_carry)
    checked_dims = str(limits.get("checked_dims") or "158 cm (L+W+H)")
    max_per_piece = limits.get("checked_max_per_piece_kg")

    if checked_allowance_kg > 0:
        if max_per_piece and checked_allowance_kg > int(max_per_piece):
            checked_limit = (
                f"{checked_dims}, max {checked_allowance_kg} kg total (max {int(max_per_piece)} kg/bag)"
            )
        else:
            checked_limit = f"{checked_dims}, max {checked_allowance_kg} kg"
    else:
        checked_limit = f"Not included ({checked_dims} if added)"

    base_only_limit = str(
        limits.get("base_only_summary")
        or f"Carry-on {carry_limit} + Personal {personal_limit}"
    )
    return personal_limit, carry_limit, checked_limit, base_only_limit


def normalize_offer(
    offer: RawFlightOffer,
    requirement: BaggageRequirement,
    rules_path: str | Path,
    scan_date: date | None = None,
    include_return_bags: bool = True,
) -> NormalizedFlightOffer:
    """Compute True Total Price and strict rule warnings for a raw flight offer."""
    rules = load_baggage_rules(rules_path)
    canonical_code, entry = resolve_airline_entry(offer.airline_code, offer.airline_name, rules)
    canonical_name = entry["canonical_name"] if entry else (offer.airline_name or canonical_code)
    category = entry.get("category", "unknown") if entry else "unknown"
    is_full_service = category in {"full_service", "full_service_branded", "full_service_leisure"}
    is_target = entry is not None

    season_tier = get_season_tier(offer.outbound_date, scan_date=scan_date)
    direction_multiplier = 2 if (offer.trip_type == "round_trip" and include_return_bags) else 1
    warnings: list[str] = list(entry.get("warnings", [])) if entry else []

    carry_fee, carry_note, carry_src = _compute_carry_on_component(
        offer, requirement, entry, season_tier, direction_multiplier, warnings
    )
    checked_fee, checked_note, checked_src, checked_allowance_kg = _compute_checked_component(
        offer, requirement, entry, season_tier, direction_multiplier, warnings
    )

    if "live_api" in {carry_src, checked_src}:
        fee_source: FeeSource = "live_api"
    elif carry_fee > 0 or checked_fee > 0:
        fee_source = "airline_tariff_rulebook"
    else:
        fee_source = "included"

    true_total = round(offer.base_fare_eur + carry_fee + checked_fee, 2)
    personal_limit, carry_limit, checked_limit, base_only_limit = _resolve_baggage_limits(
        entry, checked_allowance_kg
    )

    normalized_raw = offer.model_copy(
        update={
            "origin": canonical_airport(offer.origin),
            "destination": canonical_airport(offer.destination),
            "booking_url": build_direct_booking_url(offer),
        }
    )

    breakdown = PriceBreakdown(
        base_fare_eur=round(offer.base_fare_eur, 2),
        carry_on_fee_eur=carry_fee,
        carry_on_note=carry_note,
        checked_bag_fee_eur=checked_fee,
        checked_bag_note=checked_note,
        checked_allowance_kg=checked_allowance_kg,
        personal_item_limit=personal_limit,
        carry_on_limit=carry_limit,
        checked_bag_limit=checked_limit,
        base_only_limit=base_only_limit,
        true_total_eur=true_total,
        fee_source=fee_source,
        season_tier=season_tier,
        warnings=warnings,
    )

    return NormalizedFlightOffer(
        offer=normalized_raw,
        canonical_airline_code=canonical_code,
        canonical_airline_name=canonical_name,
        is_full_service=is_full_service,
        is_target_airline=is_target,
        breakdown=breakdown,
    )
