"""Tests for True Total ranking reversal, SQLite persistence, and anti-spam thresholds."""

from datetime import date
from pathlib import Path

import pytest

from flight_tracker.config import Settings
from flight_tracker.deals import build_alert_fingerprint, evaluate_deals_for_key, rank_and_filter_offers
from flight_tracker.models import RawFlightOffer
from flight_tracker.storage import FlightTrackerStorage

SCAN_DATE = date(2026, 12, 10)
OUTBOUND = "2027-04-15"


def _make_offer(code: str, name: str, base: float, origin: str = "MXP", dest: str = "CAI") -> RawFlightOffer:
    return RawFlightOffer(
        provider="test",
        airline_code=code,
        airline_name=name,
        flight_numbers=[f"{code} 111"],
        origin=origin,
        destination=dest,
        departure_dt=f"{OUTBOUND} 09:00",
        arrival_dt=f"{OUTBOUND} 13:30",
        outbound_date=OUTBOUND,
        trip_type="one_way",
        base_fare_eur=base,
    )


def test_true_total_ranking_reverses_naive_base_fare_order(tmp_path: Path) -> None:
    settings = Settings(
        _env_file=None,
        db_path=str(tmp_path / "test.db"),
        destinations="CAI,SPX,ALY",
        target_budget_eur=130.0,
    )
    offers = [
        # Naive cheapest base fare (€95), but Wizz Air adds €28 + €54 = €177 True Total!
        _make_offer("W4", "Wizz Air Malta", 95.0, origin="BGY", dest="SPX"),
        # EgyptAir base €168 includes carry-on + 23kg checked -> €168 True Total beats €177!
        _make_offer("MS", "EgyptAir", 168.0, origin="MXP", dest="CAI"),
    ]
    ranked = rank_and_filter_offers(offers, settings, scan_date=SCAN_DATE)
    assert len(ranked) == 2
    assert ranked[0].canonical_airline_code == "MS"
    assert ranked[0].true_total_eur == pytest.approx(168.0)
    assert ranked[1].canonical_airline_code == "W4"
    assert ranked[1].true_total_eur == pytest.approx(177.0)


def test_budget_alert_deduplication_and_staircase_drop_triggers(tmp_path: Path) -> None:
    db = tmp_path / "deals.db"
    storage = FlightTrackerStorage(db)
    settings = Settings(
        _env_file=None,
        db_path=str(db),
        destinations="CAI,SPX,ALY",
        target_budget_eur=130.0,
        min_price_drop_eur=10.0,
        alert_cooldown_hours=12,
    )
    deal_key = f"one_way:{OUTBOUND}"

    # 1. Initial scan above budget (€168 vs €130) -> NO alert, records baseline ref=168
    r1 = rank_and_filter_offers([_make_offer("MS", "EgyptAir", 168.0)], settings, scan_date=SCAN_DATE)
    ev1 = evaluate_deals_for_key(deal_key, r1, settings, storage)
    assert ev1.alert is None

    # 2. Small €6 drop to €162 -> still > €130 and drop < €10 -> NO alert, ref stays €168
    r2 = rank_and_filter_offers([_make_offer("MS", "EgyptAir", 162.0)], settings, scan_date=SCAN_DATE)
    ev2 = evaluate_deals_for_key(deal_key, r2, settings, storage)
    assert ev2.alert is None
    rec = storage.get_lowest_record(deal_key)
    assert rec is not None and rec.all_time_low_eur == 162.0 and rec.reference_low_eur == 168.0

    # 3. Another €5 drop to €157 -> cumulative drop vs ref (168 - 157 = 11 >= 10) -> TRIGGERS Rule 2!
    r3 = rank_and_filter_offers([_make_offer("MS", "EgyptAir", 157.0)], settings, scan_date=SCAN_DATE)
    ev3 = evaluate_deals_for_key(deal_key, r3, settings, storage)
    assert ev3.alert is not None
    assert "beats_previous_lowest" in ev3.alert.trigger_reasons
    assert ev3.alert.price_drop_eur == pytest.approx(11.0)
    storage.record_sent_alert(build_alert_fingerprint(deal_key, ev3.alert.winner), deal_key, 157.0, "beats_previous_lowest", "telegram")

    # 4. Repeat scan at €157 -> SUPPRESSED within cooldown
    ev4 = evaluate_deals_for_key(deal_key, r3, settings, storage)
    assert ev4.alert is None
    assert ev4.suppressed_reason == "duplicate_within_cooldown"

    # 5. Wizz Air drops to €38.99 base (€120.99 True Total) + EgyptAir €157 -> TRIGGERS Rule 1 & Rule 2 with savings!
    r5 = rank_and_filter_offers(
        [
            _make_offer("W4", "Wizz Air Malta", 38.99, origin="BGY", dest="SPX"),
            _make_offer("MS", "EgyptAir", 157.0, origin="MXP", dest="CAI"),
        ],
        settings,
        scan_date=SCAN_DATE,
    )
    ev5 = evaluate_deals_for_key(deal_key, r5, settings, storage)
    assert ev5.alert is not None
    assert set(ev5.alert.trigger_reasons) == {"below_target_budget", "beats_previous_lowest"}
    assert ev5.alert.savings_vs_next_airline_eur == pytest.approx(157.0 - 120.99)
    storage.record_sent_alert(build_alert_fingerprint(deal_key, ev5.alert.winner), deal_key, 120.99, "below_target_budget", "telegram")

    # 6. Small €3 drop on Wizz Air (€117.99) -> SUPPRESSED (needs >= €10 drop below €120.99)
    r6 = rank_and_filter_offers(
        [_make_offer("W4", "Wizz Air Malta", 35.99, origin="BGY", dest="SPX")],
        settings,
        scan_date=SCAN_DATE,
    )
    ev6 = evaluate_deals_for_key(deal_key, r6, settings, storage)
    assert ev6.alert is None


def test_rolling_date_window_starts_next_day_and_rotates_full_coverage() -> None:
    # Default scans all 45 days (+1..+45) in a single run, CAI-only outbound, any-Egypt return
    settings = Settings(_env_file=None)
    assert settings.origin_list == ["MXP", "BGY", "LIN"]
    assert settings.destination_list == ["CAI"]
    assert settings.return_origin_list == ["CAI", "SPX", "ALY", "SSH", "HRG"]
    assert settings.lookahead_days_start == 1
    assert settings.lookahead_days_end == 45
    assert settings.max_dates_per_run == 45

    ref_today = date(2026, 12, 10)
    full_run = settings.resolve_search_dates(reference_today=ref_today)
    assert len(full_run) == 45
    assert full_run[0][0] == "2026-12-11"   # Starts tomorrow (next day)
    assert full_run[-1][0] == "2027-01-24"

    # When capped (e.g. max_dates_per_run=5), rotating mode still covers all 45 days across 9 slots
    capped = Settings(_env_file=None, max_dates_per_run=5)
    slot0 = capped.resolve_search_dates(reference_today=ref_today, rotation_slot=0)
    assert len(slot0) == 5
    assert slot0[0][0] == "2026-12-11"

    all_covered: set[str] = set()
    for slot in range(9):
        pairs = capped.resolve_search_dates(reference_today=ref_today, rotation_slot=slot)
        all_covered.update(d for d, _ in pairs)

    assert len(all_covered) == 45
    assert min(all_covered) == "2026-12-11"
    assert max(all_covered) == "2027-01-24"


def test_price_drop_cap_suppresses_expensive_drops_until_price_is_reasonable(tmp_path: Path) -> None:
    db = tmp_path / "cap.db"
    storage = FlightTrackerStorage(db)
    settings = Settings(
        _env_file=None,
        db_path=str(db),
        target_budget_eur=230.0,
        min_price_drop_eur=10.0,
        max_drop_alert_price_eur=250.0,
    )
    deal_key = f"short_stay:{OUTBOUND}"

    # 1. Baseline €420 -> no alert
    r1 = rank_and_filter_offers([_make_offer("MS", "EgyptAir", 420.0)], settings, scan_date=SCAN_DATE)
    ev1 = evaluate_deals_for_key(deal_key, r1, settings, storage)
    assert ev1.alert is None

    # 2. Big drop to €350, still above €250 cap -> suppressed!
    r2 = rank_and_filter_offers([_make_offer("MS", "EgyptAir", 350.0)], settings, scan_date=SCAN_DATE)
    ev2 = evaluate_deals_for_key(deal_key, r2, settings, storage)
    assert ev2.alert is None
    assert ev2.suppressed_reason == "above_drop_price_cap"

    # 3. Drops to €245 (<= €250 cap, still > €230 target budget) -> fires Rule 2 drop alert!
    r3 = rank_and_filter_offers([_make_offer("MS", "EgyptAir", 245.0)], settings, scan_date=SCAN_DATE)
    ev3 = evaluate_deals_for_key(deal_key, r3, settings, storage)
    assert ev3.alert is not None
    assert ev3.alert.trigger_reasons == ["beats_previous_lowest"]
    assert ev3.alert.price_drop_eur == pytest.approx(175.0)


def test_storage_prune_old_data_deletes_expired_cache_and_history(tmp_path: Path) -> None:
    db = tmp_path / "prune.db"
    storage = FlightTrackerStorage(db)
    storage.set_cached_response("k_fresh", "google_flights_direct", [{"a": 1}])
    with storage._connect() as conn:
        conn.execute(
            "INSERT INTO query_cache (cache_key, provider, payload_json, created_at) VALUES (?, ?, ?, ?)",
            ("k_old", "google_flights_direct", "[]", "2020-01-01T00:00:00+00:00"),
        )
    deleted = storage.prune_old_data(history_retention_days=7, cache_retention_hours=3)
    assert deleted == 1
    assert storage.get_cached_response("k_fresh", ttl_minutes=60) == [{"a": 1}]
    assert storage.get_cached_response("k_old", ttl_minutes=999999) is None
