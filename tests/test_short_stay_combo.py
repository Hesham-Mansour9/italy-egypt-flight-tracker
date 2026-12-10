"""Tests for Milan <-> Egypt short-stay (1-7d) combo engine with outbound-only baggage."""

from datetime import date
from pathlib import Path

import pytest

from flight_tracker.combo import build_short_stay_offers_by_date
from flight_tracker.config import Settings
from flight_tracker.models import RawFlightOffer
from flight_tracker.notifiers import NotificationDispatcher, format_plain_text, format_telegram_html
from flight_tracker.providers import MockProvider
from flight_tracker.runner import run_scan
from flight_tracker.storage import FlightTrackerStorage

SCAN_DATE = date(2026, 12, 10)


def _ow(code: str, name: str, origin: str, dest: str, dt: str, dep_hm: str, arr_hm: str, base: float) -> RawFlightOffer:
    return RawFlightOffer(
        provider="test",
        airline_code=code,
        airline_name=name,
        flight_numbers=[f"{code} 100"],
        origin=origin,
        destination=dest,
        departure_dt=f"{dt} {dep_hm}",
        arrival_dt=f"{dt} {arr_hm}",
        outbound_date=dt,
        trip_type="one_way",
        base_fare_eur=base,
    )


def test_mix_and_match_outbound_bags_plus_zero_return_bags_beats_round_trip() -> None:
    settings = Settings(
        _env_file=None,
        origins="MXP,BGY,LIN",
        destinations="CAI,SPX,ALY",
        trip_type="short_stay_combo",
        min_stay_days=1,
        max_stay_days=7,
        return_extra_baggage=False,
        target_budget_eur=230.0,
    )

    outbound_raw = [
        # easyJet MXP->SPX on 2027-01-19: €52 base + €26 carry-on + €33 checked = €111
        _ow("U2", "easyJet", "MXP", "SPX", "2027-01-19", "07:10", "12:05", 52.0),
    ]
    return_raw = [
        # Wizz Air SPX->MXP 2 days later on 2027-01-21: €95 base + €0 extra bags = €95
        _ow("W4", "Wizz Air", "SPX", "MXP", "2027-01-21", "18:10", "21:25", 95.0),
    ]
    round_trip_raw = [
        # Same-airline Nile Air RT €240 (1x outbound bags included = €240)
        RawFlightOffer(
            provider="test",
            airline_code="NP",
            airline_name="Nile Air",
            flight_numbers=["NP 124"],
            origin="BGY",
            destination="CAI",
            departure_dt="2027-01-19 15:50",
            arrival_dt="2027-01-19 20:35",
            outbound_date="2027-01-19",
            return_date="2027-01-21",
            trip_type="round_trip",
            base_fare_eur=240.0,
        )
    ]

    ranked_by_date = build_short_stay_offers_by_date(
        outbound_raw, return_raw, round_trip_raw, settings, scan_date=SCAN_DATE
    )
    offers = ranked_by_date["2027-01-19"]
    assert len(offers) == 2

    winner = offers[0]
    assert winner.booking_strategy == "two_one_ways"
    assert winner.canonical_airline_name == "easyJet + Wizz Air"
    assert winner.stay_days == 2
    # Outbound €111 + Return €95 = €206.00 (zero return extra bag fees)
    assert winner.true_total_eur == pytest.approx(206.0)
    assert winner.return_leg is not None
    assert winner.return_leg.breakdown.carry_on_fee_eur == 0.0
    assert winner.return_leg.breakdown.checked_bag_fee_eur == 0.0


def test_same_airline_round_trip_applies_outbound_bags_only_when_return_extra_baggage_false() -> None:
    settings = Settings(
        _env_file=None,
        origins="MXP,BGY,LIN",
        destinations="CAI,SPX,ALY",
        trip_type="short_stay_combo",
        return_extra_baggage=False,
    )
    rt_raw = [
        RawFlightOffer(
            provider="test",
            airline_code="W4",
            airline_name="Wizz Air",
            flight_numbers=["W4 6311"],
            origin="MXP",
            destination="SPX",
            departure_dt="2027-01-19 06:25",
            arrival_dt="2027-01-19 11:15",
            outbound_date="2027-01-19",
            return_date="2027-01-20",
            trip_type="round_trip",
            base_fare_eur=140.0,
        )
    ]

    ranked = build_short_stay_offers_by_date([], [], rt_raw, settings, scan_date=SCAN_DATE)["2027-01-19"]
    # Low season Wizz Air 1x outbound only: €21 carry-on + €39 (26kg) = €60 -> €140 + €60 = €200
    assert ranked[0].booking_strategy == "round_trip_same_airline"
    assert ranked[0].breakdown.carry_on_fee_eur == 21.0
    assert ranked[0].breakdown.checked_bag_fee_eur == 39.0
    assert ranked[0].true_total_eur == pytest.approx(200.0)


def test_turnaround_guard_and_shortest_stay_tiebreaker() -> None:
    settings = Settings(
        _env_file=None,
        origins="MXP,BGY,LIN",
        destinations="CAI,SPX,ALY",
        trip_type="short_stay_combo",
        min_stay_days=1,
        max_stay_days=7,
        min_turnaround_hours=4.0,
    )
    out = [
        # Arrives 2027-01-19 at 22:00
        _ow("W4", "Wizz Air", "MXP", "SPX", "2027-01-19", "17:00", "22:00", 50.0),
    ]
    ret = [
        # Invalid 1-day return: departs 2027-01-20 at 01:00 (only 3h turnaround < 4h)
        _ow("W4", "Wizz Air", "SPX", "MXP", "2027-01-20", "01:00", "04:30", 60.0),
        # Valid 5-day return (€80) and valid 2-day return (€80) -> 2-day tie-breaker must win!
        _ow("W4", "Wizz Air", "SPX", "MXP", "2027-01-24", "18:00", "21:20", 80.0),
        _ow("W4", "Wizz Air", "SPX", "MXP", "2027-01-21", "18:00", "21:20", 80.0),
    ]

    ranked = build_short_stay_offers_by_date(out, ret, [], settings, scan_date=SCAN_DATE)["2027-01-19"]
    assert all(item.offer.return_date != "2027-01-20" for item in ranked)
    assert ranked[0].stay_days == 2


def test_short_stay_combo_end_to_end_and_clean_dual_link_formatting(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    db = tmp_path / "combo.db"
    settings = Settings(
        _env_file=None,
        db_path=str(db),
        origins="MXP,BGY,LIN",
        destinations="CAI,SPX,ALY",
        trip_type="short_stay_combo",
        date_from="2027-01-19",
        date_to="2027-01-19",
        min_stay_days=1,
        max_stay_days=3,
        max_dates_per_run=1,
        target_budget_eur=230.0,
        provider_mode="mock",
    )

    class _CapTg:
        def __init__(self):
            self.alerts = []

        def is_configured(self):
            return True

        def send_alert(self, alert):
            self.alerts.append(alert)

    class _NoEmail:
        def is_configured(self):
            return False

    tg = _CapTg()
    dispatcher = NotificationDispatcher(telegram=tg, email=_NoEmail())  # type: ignore[arg-type]

    summary = run_scan(
        settings=settings,
        storage=FlightTrackerStorage(db),
        provider=MockProvider(),
        dispatcher=dispatcher,
        dry_run=False,
        reference_today=SCAN_DATE,
    )

    assert len(summary.alerts_sent) == 1
    assert len(tg.alerts) == 1
    html_msg = format_telegram_html(tg.alerts[0])
    plain_msg = format_plain_text(tg.alerts[0])

    assert "MILAN ↔ EGYPT TRIP DEAL (1 Day Stay)" in html_msg
    assert "1. Outbound (With Carry-on + Checked Bag)" in html_msg
    assert "2. Return (No Extra Baggage)" in html_msg
    assert "Combined True Total: €" in html_msg
    assert "Outbound Flight" in html_msg and "Return Flight" in html_msg
    assert "Combined True Total: EUR" in plain_msg
    for emoji in ("🔥", "✈️", "📍", "🕒", "🔄", "💶", "💰", "⚠️", "🔗"):
        assert emoji not in html_msg
