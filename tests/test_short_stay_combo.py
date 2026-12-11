"""Tests for Milan <-> Egypt short-stay (1-7d) combo engine with outbound-only baggage."""

from datetime import date
from pathlib import Path

import pytest

from flight_tracker.combo import build_short_stay_offers_by_date
from flight_tracker.config import Settings
from flight_tracker.models import DealAlert, RawFlightOffer
from flight_tracker.notifiers import NotificationDispatcher, NtfyNotifier, format_plain_text, format_telegram_html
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

    assert "SPECIAL DEAL: UNDER €200" in html_msg
    assert "1 DAY STAY" in html_msg
    assert "1. Outbound (With Carry-on + Checked Bag)" in html_msg
    assert "2. Return (No Extra Baggage)" in html_msg
    assert "Combined True Total: €" in html_msg
    assert "BOOK OUTBOUND" in html_msg and "BOOK RETURN" in html_msg
    assert "Combined True Total: EUR" in plain_msg
    for emoji in ("🔥", "✈️", "📍", "🕒", "🔄", "💶", "💰", "⚠️", "🔗"):
        assert emoji not in html_msg


def test_catchy_highlight_shape_for_under_200_and_heavy_checked_bag() -> None:
    ntfy = NtfyNotifier("Italy-Egypt-Deals")

    # 1. Under €200 combo -> catchy highlight card + ntfy priority 5
    s_std = Settings(_env_file=None, origins="MXP,BGY,LIN", destinations="CAI,SPX,ALY", trip_type="short_stay_combo")
    cheap_out = [_ow("W4", "Wizz Air", "MXP", "SPX", "2027-01-22", "16:40", "21:40", 35.0)]  # +21 +39 = €95
    cheap_ret = [_ow("W4", "Wizz Air", "SPX", "MXP", "2027-01-29", "22:20", "01:30", 79.0)]  # €79 -> €174 total
    under200_offer = build_short_stay_offers_by_date(cheap_out, cheap_ret, [], s_std, scan_date=SCAN_DATE)["2027-01-22"][0]
    under200_alert = DealAlert(
        deal_key="short_stay:2027-01-22",
        winner=under200_offer,
        trigger_reasons=["below_target_budget"],
    )
    html_under200 = format_telegram_html(under200_alert)
    assert "====================================" in html_under200
    assert "SPECIAL DEAL: UNDER €200" in html_under200
    assert "<blockquote>" in html_under200
    assert "[ <a href=" in html_under200
    payload_under200 = ntfy.build_payload(under200_alert)
    assert payload_under200["priority"] == 5
    assert "[UNDER €200]" in payload_under200["title"]

    # 2. >= €200 combo with <=30kg bag (26kg tier, €206) -> standard calm layout, priority 3
    norm_out = [_ow("U2", "easyJet", "MXP", "SPX", "2027-01-19", "06:35", "11:30", 52.0)]  # +26 +33 = €111
    norm_ret = [_ow("W4", "Wizz Air", "SPX", "MXP", "2027-01-21", "22:20", "01:30", 95.0)]  # €95 -> €206 total
    std_offer = build_short_stay_offers_by_date(norm_out, norm_ret, [], s_std, scan_date=SCAN_DATE)["2027-01-19"][0]
    std_alert = DealAlert(
        deal_key="short_stay:2027-01-19",
        winner=std_offer,
        trigger_reasons=["below_target_budget"],
    )
    html_std = format_telegram_html(std_alert)
    assert "SPECIAL DEAL" not in html_std
    assert "<blockquote>" not in html_std
    assert ntfy.build_payload(std_alert)["priority"] == 3

    # 3. > 30 kg checked bag (32 kg tier) at €216 (>= €200) -> triggers catchy highlight card!
    s_heavy = Settings(
        _env_file=None,
        origins="MXP,BGY,LIN",
        destinations="CAI,SPX,ALY",
        trip_type="short_stay_combo",
        checked_bag_weight_kg=32,
    )
    heavy_out = [_ow("W4", "Wizz Air", "MXP", "SPX", "2027-01-19", "06:25", "11:15", 50.0)]  # +21 +49(32kg) = €120
    heavy_ret = [_ow("W4", "Wizz Air", "SPX", "MXP", "2027-01-21", "22:20", "01:30", 96.0)]  # €96 -> €216 total
    heavy_offer = build_short_stay_offers_by_date(heavy_out, heavy_ret, [], s_heavy, scan_date=SCAN_DATE)["2027-01-19"][0]
    assert heavy_offer.breakdown.checked_allowance_kg == 32
    heavy_alert = DealAlert(
        deal_key="short_stay:2027-01-19",
        winner=heavy_offer,
        trigger_reasons=["below_target_budget"],
    )
    html_heavy = format_telegram_html(heavy_alert)
    assert "SPECIAL DEAL: 32KG CHECKED BAG" in html_heavy
    assert "<blockquote>" in html_heavy
    assert ntfy.build_payload(heavy_alert)["priority"] == 5


def test_cai_only_outbound_with_any_egypt_airport_return_and_limits_formatting() -> None:
    settings = Settings(_env_file=None)
    assert settings.destination_list == ["CAI"]
    assert settings.return_origin_list == ["CAI", "SPX", "ALY", "SSH", "HRG"]

    outbound_raw = [
        _ow("W4", "Wizz Air", "MXP", "SPX", "2027-01-19", "06:25", "11:15", 35.0),
        _ow("E5", "Air Arabia Egypt", "BGY", "ALY", "2027-01-19", "13:45", "18:20", 65.0),
        _ow("NP", "Nile Air", "BGY", "CAI", "2027-01-19", "15:50", "20:35", 127.0),
    ]
    return_raw = [
        _ow("W4", "Wizz Air", "SPX", "MXP", "2027-01-21", "18:10", "21:25", 70.0),
        _ow("E5", "Air Arabia Egypt", "ALY", "BGY", "2027-01-21", "19:15", "22:15", 82.0),
        _ow("NO", "Neos", "SSH", "MXP", "2027-01-21", "14:00", "17:50", 92.0),
        _ow("U2", "easyJet", "HRG", "MXP", "2027-01-21", "15:00", "19:00", 88.0),
        _ow("MS", "EgyptAir", "CAI", "MXP", "2027-01-21", "09:40", "13:05", 150.0),
    ]

    ranked = build_short_stay_offers_by_date(outbound_raw, return_raw, [], settings, scan_date=SCAN_DATE)["2027-01-19"]
    assert len(ranked) == 5
    assert all(item.offer.destination == "CAI" for item in ranked)
    ret_origins_seen = {item.return_leg.offer.origin for item in ranked if item.return_leg}
    assert ret_origins_seen == {"SPX", "ALY", "SSH", "HRG", "CAI"}

    winner = ranked[0]
    assert winner.offer.origin == "BGY"
    assert winner.offer.destination == "CAI"
    assert winner.return_leg is not None
    assert winner.return_leg.offer.origin == "SPX"
    assert winner.true_total_eur == pytest.approx(197.0)

    alert = DealAlert(
        deal_key="short_stay:2027-01-19",
        winner=winner,
        trigger_reasons=["below_target_budget"],
    )
    html_msg = format_telegram_html(alert)
    plain_msg = format_plain_text(alert)

    assert "BGY (Milan Bergamo) → CAI (Cairo Intl)" in html_msg
    assert "56x36x23 cm, max 7 kg" in html_msg
    assert "158 cm (L+W+H), max 30 kg" in html_msg
    assert "Size &amp; Weight Limits (Wizz Air - Free Base Fare):" in html_msg
    assert "40x30x20 cm, max 10 kg" in html_msg
    assert "56x36x23 cm, max 7 kg" in plain_msg
    assert "40x30x20 cm, max 10 kg" in plain_msg
    for emoji in ("🔥", "✈️", "📍", "🕒", "🔄", "💶", "💰", "⚠️", "🔗"):
        assert emoji not in html_msg
        assert emoji not in plain_msg
