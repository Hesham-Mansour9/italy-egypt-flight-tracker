"""Rich CLI entrypoint for scanning, local demo verification, history, and quota checks."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, timedelta
from pathlib import Path

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from .config import Settings
from .models import DealAlert, NormalizedFlightOffer
from .notifiers.formatter import format_plain_text
from .providers import MockProvider
from .quota_guard import QuotaGuard
from .runner import build_dispatcher, build_quota_guard, run_scan
from .storage import FlightTrackerStorage


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _render_leaderboard(console: Console, deal_key: str, offers: list[NormalizedFlightOffer]) -> None:
    table = Table(title=f"True Total Price Ranking — {deal_key}", show_lines=False)
    table.add_column("#", justify="right", style="cyan")
    table.add_column("Airline", style="bold")
    table.add_column("Route")
    table.add_column("Base", justify="right")
    table.add_column("Carry-on", justify="right")
    table.add_column("Checked", justify="right")
    table.add_column("True Total", justify="right", style="bold green")
    table.add_column("Notes", overflow="fold")

    for idx, item in enumerate(offers[:15], start=1):
        b = item.breakdown
        if item.return_leg is not None:
            route = f"{item.route_label} | {item.return_leg.route_label}"
            note = f"{item.stay_days}d stay (2x OW)"
        elif item.booking_strategy == "round_trip_same_airline":
            route = f"{item.route_label} (RT)"
            note = f"{item.stay_days}d stay (RT)"
        else:
            route = item.route_label
            note = "Included" if b.fee_source == "included" else b.checked_bag_note
        table.add_row(
            str(idx),
            f"{item.canonical_airline_name} ({item.canonical_airline_code})",
            route,
            f"€{b.base_fare_eur:.2f}",
            f"€{b.carry_on_fee_eur:.2f}",
            f"€{b.checked_bag_fee_eur:.2f}",
            f"€{b.true_total_eur:.2f}",
            note,
        )
    console.print(table)


def _cmd_scan(args: argparse.Namespace, console: Console) -> int:
    overrides: dict = {}
    if args.provider:
        overrides["provider_mode"] = args.provider
    if args.include_red_sea:
        overrides["include_red_sea_hubs"] = True
    if args.trip_type:
        overrides["trip_type"] = args.trip_type
    if args.budget is not None:
        overrides["target_budget_eur"] = args.budget
    if args.date_from:
        overrides["date_from"] = args.date_from
    if args.date_to:
        overrides["date_to"] = args.date_to
    if args.db_path:
        overrides["db_path"] = args.db_path

    settings = Settings(**overrides)
    summary = run_scan(
        settings=settings,
        dry_run=args.dry_run,
        provider_override=args.provider,
        force_heartbeat=args.force_heartbeat,
    )

    console.print(
        f"[bold]Provider:[/bold] {summary.provider_used} | "
        f"[bold]Dates:[/bold] {len(summary.dates_scanned)} | "
        f"[bold]Raw Offers:[/bold] {summary.raw_offer_count} | "
        f"[bold]Dry Run:[/bold] {args.dry_run}"
    )

    for ev in summary.evaluations:
        if ev.ranked_offers:
            _render_leaderboard(console, ev.deal_key, ev.ranked_offers)
        if ev.alert:
            console.print(Panel(format_plain_text(ev.alert), title="ALERT TRIGGERED", border_style="green"))
        elif ev.suppressed_reason:
            console.print(f"[dim]{ev.deal_key}: no alert ({ev.suppressed_reason})[/dim]")

    return 0


def _cmd_demo(args: argparse.Namespace, console: Console) -> int:
    """Run a 3-cycle local simulation demonstrating budget alert, anti-spam, and €10+ drop."""
    from .baggage import get_season_tier

    demo_db = Path(args.db_path or "data/demo_flight_tracker.db")
    if demo_db.exists():
        demo_db.unlink()

    # Pick a representative future date in shoulder/low season so Cycle 1 triggers <= €130
    candidate = date.today() + timedelta(days=35)
    while get_season_tier(candidate.isoformat(), scan_date=date.today()) == "peak":
        candidate += timedelta(days=7)
    target_date = candidate.isoformat()

    settings = Settings(
        db_path=str(demo_db),
        date_from=target_date,
        date_to=target_date,
        max_dates_per_run=1,
        target_budget_eur=130.0,
        min_price_drop_eur=10.0,
        include_red_sea_hubs=args.include_red_sea,
        trip_type=args.trip_type or "one_way",
        provider_mode="mock",
    )
    storage = FlightTrackerStorage(demo_db)

    console.print(Panel(f"Cycle 1 ({target_date}): Initial scan — ranking by True Total Price", style="cyan"))
    s1 = run_scan(settings, storage=storage, provider=MockProvider(), dry_run=False, reference_today=date.today())
    for ev in s1.evaluations:
        _render_leaderboard(console, ev.deal_key, ev.ranked_offers)
        if ev.alert:
            console.print(Panel(format_plain_text(ev.alert), title="Cycle 1 Alert Preview", border_style="green"))

    console.print(Panel("Cycle 2: Repeat scan at identical prices -> anti-spam suppresses duplicate", style="yellow"))
    s2 = run_scan(settings, storage=storage, provider=MockProvider(), dry_run=False, reference_today=date.today())
    for ev in s2.evaluations:
        console.print(f"Cycle 2 ({ev.deal_key}): alert={ev.alert is not None}, reason={ev.suppressed_reason}")

    console.print(Panel("Cycle 3: Wizz Air drops €15 -> beats previous lowest & triggers price-drop alert", style="magenta"))
    s3 = run_scan(
        settings,
        storage=storage,
        provider=MockProvider(wizz_delta_eur=-15.0),
        dry_run=False,
        reference_today=date.today(),
    )
    for ev in s3.evaluations:
        if ev.alert:
            console.print(Panel(format_plain_text(ev.alert), title="Cycle 3 Price-Drop Alert", border_style="green"))

    return 0


def _cmd_history(args: argparse.Namespace, console: Console) -> int:
    settings = Settings(db_path=args.db_path) if args.db_path else Settings()
    storage = FlightTrackerStorage(settings.db_path)
    records = storage.list_lowest_records(limit=args.limit)
    table = Table(title="Tracked Lowest True-Total Records")
    table.add_column("Deal Key")
    table.add_column("All-Time Low", justify="right", style="green")
    table.add_column("Ref Low", justify="right")
    table.add_column("Last Alerted", justify="right")
    table.add_column("Best Airline")
    table.add_column("Route")
    for rec in records:
        table.add_row(
            rec.deal_key,
            f"€{rec.all_time_low_eur:.2f}",
            f"€{rec.reference_low_eur:.2f}",
            f"€{rec.last_alerted_price_eur:.2f}" if rec.last_alerted_price_eur is not None else "-",
            rec.best_airline,
            rec.best_route,
        )
    console.print(table)
    return 0


def _cmd_quota(args: argparse.Namespace, console: Console) -> int:
    settings = Settings(db_path=args.db_path) if args.db_path else Settings()
    storage = FlightTrackerStorage(settings.db_path)
    guard: QuotaGuard = build_quota_guard(settings, storage)
    summary = guard.get_usage_summary()
    table = Table(title="API Quota Guard Usage")
    table.add_column("Provider", style="bold")
    table.add_column("Daily Used / Limit", justify="right")
    table.add_column("Monthly Used / Limit", justify="right")
    for prov, stats in summary.items():
        table.add_row(
            prov,
            f"{stats['daily_used']} / {stats['daily_limit']}",
            f"{stats['monthly_used']} / {stats['monthly_limit']}",
        )
    console.print(table)
    return 0


def _cmd_test_notify(args: argparse.Namespace, console: Console) -> int:
    settings = Settings()
    target_date = (date.today() + timedelta(days=30)).isoformat()
    from .baggage import normalize_offer
    from .providers import SearchRequest

    raws = MockProvider().search_flights(
        SearchRequest(origins=["BGY", "MXP"], destinations=["SPX", "CAI"], outbound_date=target_date)
    )
    rules_path = settings.resolve_rules_path()
    norm = [normalize_offer(r, settings.baggage_requirement, rules_path) for r in raws]
    norm.sort(key=lambda x: x.true_total_eur)
    alert = DealAlert(
        deal_key=f"test:{target_date}",
        winner=norm[0],
        trigger_reasons=["below_target_budget"],
        next_cheapest_airline_name=norm[1].canonical_airline_name if len(norm) > 1 else None,
        next_cheapest_airline_offer=norm[1] if len(norm) > 1 else None,
        savings_vs_next_airline_eur=(
            round(norm[1].true_total_eur - norm[0].true_total_eur, 2) if len(norm) > 1 else None
        ),
    )
    dispatcher = build_dispatcher(settings)
    channels = dispatcher.dispatch(alert, dry_run=args.dry_run)
    console.print(f"Dispatched test notification via channels: {channels}")
    if args.dry_run:
        console.print(Panel(format_plain_text(alert), title="Dry-Run Notification Preview"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="flight-tracker", description="Italy -> Egypt True-Cost Flight Deal Tracker")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="Run a flight scan across configured origins/destinations")
    p_scan.add_argument("--provider", choices=["auto", "serpapi", "duffel", "google_flights_direct", "kiwi", "mock"])
    p_scan.add_argument("--dry-run", action="store_true", help="Do not persist state or send external notifications")
    p_scan.add_argument("--include-red-sea", action="store_true", help="Include SSH & HRG destinations")
    p_scan.add_argument("--trip-type", choices=["short_stay_combo", "one_way", "round_trip"])
    p_scan.add_argument("--budget", type=float, help="Override target budget in EUR")
    p_scan.add_argument("--date-from", help="Start date YYYY-MM-DD")
    p_scan.add_argument("--date-to", help="End date YYYY-MM-DD")
    p_scan.add_argument("--db-path", help="Override SQLite DB path")
    p_scan.add_argument("--force-heartbeat", action="store_true", help="Send Telegram daily status heartbeat on this scan")

    p_demo = sub.add_parser("demo", help="Run 3-cycle mock demo showing True Total ranking & anti-spam")
    p_demo.add_argument("--include-red-sea", action="store_true")
    p_demo.add_argument("--trip-type", choices=["short_stay_combo", "one_way", "round_trip"])
    p_demo.add_argument("--db-path", help="SQLite DB path for demo")

    p_hist = sub.add_parser("history", help="Show tracked lowest True Total Price records")
    p_hist.add_argument("--limit", type=int, default=20)
    p_hist.add_argument("--db-path")

    p_quota = sub.add_parser("quota", help="Show current daily/monthly API quota usage")
    p_quota.add_argument("--db-path")

    p_notify = sub.add_parser("test-notify", help="Send a test deal notification via Telegram/SMTP")
    p_notify.add_argument("--dry-run", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    console = Console(force_terminal=False)

    if args.command == "scan":
        return _cmd_scan(args, console)
    if args.command == "demo":
        return _cmd_demo(args, console)
    if args.command == "history":
        return _cmd_history(args, console)
    if args.command == "quota":
        return _cmd_quota(args, console)
    if args.command == "test-notify":
        return _cmd_test_notify(args, console)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
