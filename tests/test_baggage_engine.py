"""Tests for the Baggage Normalization Engine across all 8 Italy-Egypt carriers."""

from datetime import date
from pathlib import Path

import pytest

from flight_tracker.baggage import get_season_tier, normalize_offer
from flight_tracker.models import BaggageRequirement, RawFlightOffer

RULES_PATH = Path(__file__).resolve().parents[1] / "config" / "airline_baggage_rules.yaml"
STD_REQ = BaggageRequirement(
    personal_item=True,
    carry_on=True,
    carry_on_weight_kg=10,
    checked_bag=True,
    checked_bag_weight_kg=23,
)
SCAN_DATE = date(2026, 12, 10)
SHOULDER_OUTBOUND = "2027-04-15"  # >25 days away, April -> shoulder
LOW_OUTBOUND = "2027-02-10"       # >25 days away, Feb -> low


def _offer(code: str, name: str, base: float, **kwargs) -> RawFlightOffer:
    defaults = dict(
        provider="test",
        airline_code=code,
        airline_name=name,
        flight_numbers=[f"{code} 100"],
        origin="MXP",
        destination="CAI",
        departure_dt=f"{SHOULDER_OUTBOUND} 08:00",
        arrival_dt=f"{SHOULDER_OUTBOUND} 12:30",
        outbound_date=SHOULDER_OUTBOUND,
        trip_type="one_way",
        base_fare_eur=base,
    )
    defaults.update(kwargs)
    return RawFlightOffer(**defaults)


def test_season_tier_classification() -> None:
    assert get_season_tier("2027-02-10", scan_date=SCAN_DATE) == "low"
    assert get_season_tier("2027-04-15", scan_date=SCAN_DATE) == "shoulder"
    assert get_season_tier("2026-12-22", scan_date=SCAN_DATE) == "peak"
    assert get_season_tier("2027-07-20", scan_date=SCAN_DATE) == "peak"


def test_full_service_egyptair_and_nile_air_zero_bag_fees() -> None:
    ms = normalize_offer(_offer("MS", "EgyptAir", 168.0), STD_REQ, RULES_PATH, scan_date=SCAN_DATE)
    assert ms.breakdown.carry_on_fee_eur == 0.0
    assert ms.breakdown.checked_bag_fee_eur == 0.0
    assert ms.true_total_eur == 168.0
    assert ms.is_full_service is True

    req_30kg = STD_REQ.model_copy(update={"checked_bag_weight_kg": 30})
    np = normalize_offer(_offer("NP", "Nile Air", 154.0), req_30kg, RULES_PATH, scan_date=SCAN_DATE)
    assert np.breakdown.carry_on_fee_eur == 0.0
    assert np.breakdown.checked_bag_fee_eur == 0.0
    assert np.true_total_eur == 154.0


def test_wizz_air_malta_adds_priority_and_26kg_tier_plus_gate_warning() -> None:
    w4 = normalize_offer(
        _offer("W4", "Wizz Air Malta", 38.99, origin="BGY", destination="SPX"),
        STD_REQ,
        RULES_PATH,
        scan_date=SCAN_DATE,
    )
    assert w4.canonical_airline_code == "W4"
    assert w4.canonical_airline_name == "Wizz Air"
    assert w4.breakdown.carry_on_fee_eur == 28.0
    assert w4.breakdown.checked_bag_fee_eur == 54.0
    assert w4.true_total_eur == pytest.approx(120.99)
    assert any("gate penalty" in w.lower() for w in w4.breakdown.warnings)


def test_easyjet_23kg_and_overweight_3kg_increment() -> None:
    u2_23 = normalize_offer(_offer("U2", "easyJet", 52.0, destination="SPX"), STD_REQ, RULES_PATH, scan_date=SCAN_DATE)
    assert u2_23.breakdown.carry_on_fee_eur == 32.0
    assert u2_23.breakdown.checked_bag_fee_eur == 42.0
    assert u2_23.true_total_eur == pytest.approx(126.0)

    req_26kg = STD_REQ.model_copy(update={"checked_bag_weight_kg": 26})
    u2_26 = normalize_offer(_offer("U2", "easyJet", 52.0, destination="SPX"), req_26kg, RULES_PATH, scan_date=SCAN_DATE)
    # 23kg shoulder (€42) + 1x 3kg increment (€15) = €57
    assert u2_26.breakdown.checked_bag_fee_eur == 57.0


def test_air_arabia_egypt_free_carry_on_paid_checked_bag() -> None:
    e5 = normalize_offer(
        _offer("E5", "Air Arabia Egypt", 79.0, origin="BGY", destination="ALY"),
        STD_REQ,
        RULES_PATH,
        scan_date=SCAN_DATE,
    )
    assert e5.breakdown.carry_on_fee_eur == 0.0
    assert e5.breakdown.checked_bag_fee_eur == 44.0  # 23kg -> 30kg shoulder tier
    assert e5.true_total_eur == pytest.approx(123.0)


def test_ita_airways_light_vs_classic_and_neos_promo_vs_relax() -> None:
    az_light = normalize_offer(
        _offer("AZ", "ITA Airways", 129.0, fare_brand="Economy Light"),
        STD_REQ,
        RULES_PATH,
        scan_date=SCAN_DATE,
    )
    assert az_light.breakdown.checked_bag_fee_eur == 60.0
    assert az_light.true_total_eur == pytest.approx(189.0)

    az_classic = normalize_offer(
        _offer("AZ", "ITA Airways", 189.0, fare_brand="Economy Classic", included_checked_bags=1),
        STD_REQ,
        RULES_PATH,
        scan_date=SCAN_DATE,
    )
    assert az_classic.breakdown.checked_bag_fee_eur == 0.0
    assert az_classic.true_total_eur == pytest.approx(189.0)

    no_promo = normalize_offer(
        _offer("NO", "Neos", 99.0, destination="SSH", fare_brand="Promo"),
        STD_REQ,
        RULES_PATH,
        scan_date=SCAN_DATE,
    )
    assert no_promo.breakdown.checked_bag_fee_eur == 75.0
    assert no_promo.true_total_eur == pytest.approx(174.0)


def test_air_cairo_standard_vs_promo_excluded() -> None:
    sm_std = normalize_offer(
        _offer("SM", "Air Cairo", 142.0, fare_brand="Standard"),
        STD_REQ,
        RULES_PATH,
        scan_date=SCAN_DATE,
    )
    assert sm_std.breakdown.checked_bag_fee_eur == 0.0

    sm_promo = normalize_offer(
        _offer("SM", "Air Cairo", 110.0, included_checked_bags=0),
        STD_REQ,
        RULES_PATH,
        scan_date=SCAN_DATE,
    )
    assert sm_promo.breakdown.checked_bag_fee_eur == 45.0
    assert sm_promo.true_total_eur == pytest.approx(155.0)


def test_round_trip_doubles_unbundled_fees_and_live_api_fee_takes_precedence() -> None:
    w4_rt = normalize_offer(
        _offer(
            "W4",
            "Wizz Air Malta",
            85.0,
            outbound_date=LOW_OUTBOUND,
            return_date="2027-02-17",
            trip_type="round_trip",
        ),
        STD_REQ,
        RULES_PATH,
        scan_date=SCAN_DATE,
    )
    # Low season: €21 carry-on * 2 = €42; 26kg checked €39 * 2 = €78
    assert w4_rt.breakdown.carry_on_fee_eur == 42.0
    assert w4_rt.breakdown.checked_bag_fee_eur == 78.0
    assert w4_rt.true_total_eur == pytest.approx(205.0)

    live_override = normalize_offer(
        _offer("W4", "Wizz Air Malta", 40.0, api_carry_on_fee_eur=18.5, api_checked_bag_fee_eur=37.5),
        STD_REQ,
        RULES_PATH,
        scan_date=SCAN_DATE,
    )
    assert live_override.breakdown.fee_source == "live_api"
    assert live_override.true_total_eur == pytest.approx(96.0)


def test_all_eight_airlines_populate_size_and_weight_limits() -> None:
    carriers = [
        ("MS", "EgyptAir"),
        ("NP", "Nile Air"),
        ("AZ", "ITA Airways"),
        ("NO", "Neos"),
        ("W4", "Wizz Air"),
        ("U2", "easyJet"),
        ("SM", "Air Cairo"),
        ("E5", "Air Arabia Egypt"),
    ]
    for code, name in carriers:
        norm = normalize_offer(_offer(code, name, 100.0), STD_REQ, RULES_PATH, scan_date=SCAN_DATE)
        b = norm.breakdown
        assert b.personal_item_limit, f"{code} missing personal_item_limit"
        assert "cm" in b.personal_item_limit
        assert b.carry_on_limit, f"{code} missing carry_on_limit"
        assert "cm" in b.carry_on_limit and "kg" in b.carry_on_limit
        assert b.checked_bag_limit, f"{code} missing checked_bag_limit"
        assert "cm" in b.checked_bag_limit and "kg" in b.checked_bag_limit
        assert b.base_only_limit, f"{code} missing base_only_limit"
        assert "cm" in b.base_only_limit and "kg" in b.base_only_limit
