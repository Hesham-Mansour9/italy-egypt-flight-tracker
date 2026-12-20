"""End-to-end scan orchestrator coordinating providers, quota guard, deal evaluation, and alerts."""

from __future__ import annotations

import logging
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from .combo import build_short_stay_offers_by_date
from .config import Settings
from .deals import build_alert_fingerprint, build_deal_key, evaluate_deals_for_key, rank_and_filter_offers
from .models import DealEvaluation, RawFlightOffer
from .notifiers import (
    NotificationDispatcher,
    NtfyNotifier,
    SmtpEmailNotifier,
    TelegramNotifier,
    format_heartbeat_telegram_html,
    format_zero_offers_warning_html,
)
from .providers import (
    DirectGoogleFlightsProvider,
    DuffelProvider,
    FlightProvider,
    KiwiProvider,
    MockProvider,
    SearchRequest,
    SerpApiProvider,
)
from .quota_guard import QuotaExceededError, QuotaGuard
from .storage import FlightTrackerStorage

logger = logging.getLogger(__name__)


@dataclass
class ScanSummary:
    """Result summary returned by `run_scan`."""

    provider_used: str
    dates_scanned: list[tuple[str, str | None]]
    raw_offer_count: int
    evaluations: list[DealEvaluation] = field(default_factory=list)
    alerts_sent: list[tuple[str, list[str]]] = field(default_factory=list)
    quota_usage: dict[str, dict[str, int]] = field(default_factory=dict)


def build_quota_guard(settings: Settings, storage: FlightTrackerStorage) -> QuotaGuard:
    """Create QuotaGuard configured from application settings."""
    return QuotaGuard(
        storage=storage,
        limits={
            "serpapi": (settings.serpapi_daily_limit, settings.serpapi_monthly_limit),
            "duffel": (settings.duffel_daily_limit, settings.duffel_monthly_limit),
        },
        cache_ttl_minutes=settings.search_cache_ttl_minutes,
    )


def build_dispatcher(settings: Settings) -> NotificationDispatcher:
    """Create Telegram + ntfy.sh + SMTP fallback dispatcher from settings."""
    tg = TelegramNotifier(settings.telegram_bot_token, settings.telegram_chat_id)
    ntfy = NtfyNotifier(settings.ntfy_topic, base_url=settings.ntfy_base_url)
    smtp = SmtpEmailNotifier(
        host=settings.smtp_host,
        port=settings.smtp_port,
        username=settings.smtp_username,
        password=settings.smtp_password,
        from_email=settings.smtp_from_email,
        to_email=settings.smtp_to_email,
    )
    return NotificationDispatcher(tg, smtp, ntfy=ntfy, always_send_email=settings.always_send_email)


def resolve_provider(
    settings: Settings,
    quota_guard: QuotaGuard,
    provider_override: str | None = None,
    mock_price_delta: float = 0.0,
    mock_wizz_delta: float = 0.0,
) -> FlightProvider:
    """Select an active flight provider honoring mode, credentials, and quota guard."""
    mode = (provider_override or settings.provider_mode).lower()

    serpapi = SerpApiProvider(
        api_key=settings.serpapi_api_key,
        quota_guard=quota_guard,
        fetch_booking_options=settings.serpapi_fetch_booking_options,
        target_budget_eur=settings.target_budget_eur,
    )
    duffel = DuffelProvider(
        access_token=settings.duffel_access_token,
        quota_guard=quota_guard,
    )
    direct = DirectGoogleFlightsProvider(quota_guard=quota_guard)
    kiwi = KiwiProvider(quota_guard=quota_guard)
    mock = MockProvider(price_delta_eur=mock_price_delta, wizz_delta_eur=mock_wizz_delta)

    if mode == "mock":
        return mock
    if mode == "serpapi":
        return serpapi
    if mode == "duffel":
        return duffel
    if mode == "kiwi":
        return kiwi
    if mode == "google_flights_direct":
        return direct

    # Auto waterfall: SerpApi (if key & quota) -> Duffel (if token & quota) -> Kiwi GraphQL -> Direct Google Flights
    if serpapi.is_configured() and quota_guard.can_spend("serpapi"):
        return serpapi
    if duffel.is_configured() and quota_guard.can_spend("duffel"):
        return duffel
    if kiwi.is_configured():
        return kiwi
    if direct.is_configured():
        return direct

    if serpapi.is_configured():
        logger.warning("SerpApi quota exhausted and direct fallback unavailable.")
        return serpapi
    if duffel.is_configured():
        logger.warning("Duffel quota exhausted and direct fallback unavailable.")
        return duffel

    raise RuntimeError(
        "No live provider is configured or available. Set SERPAPI_API_KEY / DUFFEL_ACCESS_TOKEN, "
        "install fast-flights for google_flights_direct, or run with --provider mock."
    )


def _maybe_warn_zero_offers(
    settings: Settings,
    store: FlightTrackerStorage,
    active_dispatcher: NotificationDispatcher,
    provider_name: str,
    dates_count: int,
    raw_offer_count: int,
    dry_run: bool,
) -> None:
    """Send an immediate audible Telegram warning if a scan returns 0 offers (capped once per 2h)."""
    if dry_run or not settings.zero_offers_alert_enabled:
        return
    if dates_count <= 0 or raw_offer_count > 0:
        return
    tg = getattr(active_dispatcher, "telegram", None)
    if tg is None or not tg.is_configured() or not hasattr(tg, "send_raw_message"):
        return

    warn_key = "health_warning:zero_offers"
    if store.has_recent_alert(warn_key, cooldown_hours=2):
        return

    html_msg = format_zero_offers_warning_html(provider_name=provider_name, dates_count=dates_count)
    try:
        tg.send_raw_message(html_msg, disable_notification=False)
        store.record_sent_alert(
            fingerprint=warn_key,
            deal_key=warn_key,
            true_total_eur=0.0,
            trigger_reason="zero_offers_warning",
            channel="telegram",
        )
        logger.warning("Sent zero-offers Telegram health warning (%s).", provider_name)
    except Exception as exc:
        logger.warning("Failed to send zero-offers Telegram health warning: %s", exc)


def _maybe_send_daily_heartbeat(
    settings: Settings,
    store: FlightTrackerStorage,
    active_dispatcher: NotificationDispatcher,
    dates_count: int,
    raw_offer_count: int,
    evaluations: list[DealEvaluation],
    alerts_sent: list[tuple[str, list[str]]],
    dry_run: bool,
    force_heartbeat: bool,
) -> None:
    """Send a silent Telegram status check-in every `heartbeat_interval_hours` (default 6h)."""
    if dry_run:
        return
    if not (force_heartbeat or settings.daily_heartbeat_enabled):
        return
    if raw_offer_count == 0 and not force_heartbeat:
        return
    tg = getattr(active_dispatcher, "telegram", None)
    if tg is None or not tg.is_configured() or not hasattr(tg, "send_raw_message"):
        return

    now_utc = datetime.now(timezone.utc)
    interval_h = settings.heartbeat_interval_hours
    if not force_heartbeat:
        if interval_h >= 24 and now_utc.hour < settings.daily_heartbeat_hour_utc:
            return
        if store.has_recent_heartbeat(interval_hours=interval_h):
            return

    hb_key = f"heartbeat:{now_utc.strftime('%Y-%m-%dT%H')}"

    best_candidates = [
        (ev.deal_key, ev.ranked_offers[0])
        for ev in evaluations
        if ev.ranked_offers
    ]
    best_candidates.sort(key=lambda pair: (pair[1].true_total_eur, pair[1].stay_days or 99))
    top_deals = best_candidates[:3]

    html_msg = format_heartbeat_telegram_html(
        dates_count=dates_count,
        raw_offer_count=raw_offer_count,
        alerts_count=len(alerts_sent),
        top_deals=top_deals,
        target_budget_eur=settings.target_budget_eur,
        max_drop_cap_eur=settings.max_drop_alert_price_eur,
        interval_hours=interval_h,
    )
    try:
        tg.send_raw_message(html_msg, disable_notification=not force_heartbeat)
        store.record_sent_alert(
            fingerprint=hb_key,
            deal_key=hb_key,
            true_total_eur=top_deals[0][1].true_total_eur if top_deals else 0.0,
            trigger_reason="daily_heartbeat",
            channel="telegram",
        )
        logger.info("Sent periodic Telegram status heartbeat (%s, interval=%sh).", hb_key, interval_h)
    except Exception as exc:
        logger.warning("Failed to send periodic Telegram status heartbeat: %s", exc)


def run_scan(
    settings: Settings,
    storage: FlightTrackerStorage | None = None,
    provider: FlightProvider | None = None,
    dispatcher: NotificationDispatcher | None = None,
    dry_run: bool = False,
    provider_override: str | None = None,
    reference_today: date | None = None,
    force_heartbeat: bool = False,
) -> ScanSummary:
    """Execute one full scan across configured Italy -> Egypt routes and dates."""
    store = storage or FlightTrackerStorage(settings.db_path)
    quota_guard = build_quota_guard(settings, store)
    active_provider = provider or resolve_provider(
        settings,
        quota_guard,
        provider_override=provider_override,
    )
    active_dispatcher = dispatcher or build_dispatcher(settings)

    date_pairs = settings.resolve_search_dates(reference_today=reference_today)
    def _run_batch(requests: list[SearchRequest]) -> list[RawFlightOffer]:
        collected: list[RawFlightOffer] = []
        if active_provider.name == "kiwi_graphql" and hasattr(active_provider, "search_batch"):
            return active_provider.search_batch(requests)
        if active_provider.name == "google_flights_direct" and len(requests) > 1:
            with ThreadPoolExecutor(max_workers=min(2, len(requests))) as pool:
                futures = [pool.submit(active_provider.search_flights, r) for r in requests]
                for fut in as_completed(futures):
                    collected.extend(fut.result())
            return collected

        for r in requests:
            try:
                collected.extend(active_provider.search_flights(r))
            except QuotaExceededError as exc:
                logger.warning("Stopping further queries on %s: %s", active_provider.name, exc)
                if (provider_override or settings.provider_mode) == "auto":
                    fallback = DirectGoogleFlightsProvider(quota_guard=quota_guard)
                    if fallback.is_configured():
                        logger.info("Falling back to free DirectGoogleFlightsProvider for %s", r.outbound_date)
                        collected.extend(fallback.search_flights(r))
                break
        return collected

    if settings.trip_type == "short_stay_combo":
        outbound_dates = [out_d for out_d, _ in date_pairs]
        return_dates = sorted(
            {
                (date.fromisoformat(out_d) + timedelta(days=stay)).isoformat()
                for out_d in outbound_dates
                for stay in range(settings.min_stay_days, settings.max_stay_days + 1)
            }
        )
        out_requests = [
            SearchRequest(
                origins=settings.origin_list,
                destinations=settings.destination_list,
                outbound_date=out_d,
                trip_type="one_way",
                currency="EUR",
                max_stops=settings.max_stops,
            )
            for out_d in outbound_dates
        ]
        ret_requests = [
            SearchRequest(
                origins=settings.return_origin_list,
                destinations=settings.origin_list,
                outbound_date=ret_d,
                trip_type="one_way",
                currency="EUR",
                max_stops=settings.max_stops,
            )
            for ret_d in return_dates
        ]
        rt_requests: list[SearchRequest] = []
        if settings.include_same_airline_round_trips and active_provider.name in {"google_flights_direct", "mock"}:
            rt_stays = sorted({s for s in (3, 7) if settings.min_stay_days <= s <= settings.max_stay_days})
            if not rt_stays:
                rt_stays = [settings.min_stay_days]
            rt_dests = ["CAI"] if "CAI" in settings.destination_list else settings.destination_list
            rt_requests = [
                SearchRequest(
                    origins=settings.origin_list,
                    destinations=rt_dests,
                    outbound_date=out_d,
                    return_date=(date.fromisoformat(out_d) + timedelta(days=stay)).isoformat(),
                    trip_type="round_trip",
                    currency="EUR",
                    max_stops=settings.max_stops,
                )
                for out_d in outbound_dates
                for stay in rt_stays
            ]

        outbound_raw = _run_batch(out_requests)
        return_raw = _run_batch(ret_requests)
        round_trip_raw = _run_batch(rt_requests) if rt_requests else []
        provider_label = active_provider.name
        if active_provider.name == "google_flights_direct" and (not outbound_raw or not return_raw):
            kiwi_fallback = KiwiProvider(quota_guard=quota_guard)
            logger.warning(
                "google_flights_direct returned empty leg(s) (out=%d, ret=%d); failing over to kiwi_graphql.",
                len(outbound_raw),
                len(return_raw),
            )
            if not outbound_raw:
                outbound_raw = kiwi_fallback.search_batch(out_requests)
            if not return_raw:
                return_raw = kiwi_fallback.search_batch(ret_requests)
            provider_label = f"{active_provider.name}+kiwi_graphql"
        all_raw = [*outbound_raw, *return_raw, *round_trip_raw]
        if hasattr(active_provider, "get_and_reset_stats"):
            logger.info("DirectGF telemetry: %s", active_provider.get_and_reset_stats())

        ranked_by_date = build_short_stay_offers_by_date(
            outbound_raw=outbound_raw,
            return_raw=return_raw,
            round_trip_raw=round_trip_raw,
            settings=settings,
            scan_date=reference_today,
        )
        evaluations: list[DealEvaluation] = []
        alerts_sent: list[tuple[str, list[str]]] = []
        for out_d in sorted(ranked_by_date):
            deal_key = f"short_stay:{out_d}"
            evaluation = evaluate_deals_for_key(
                deal_key=deal_key,
                ranked_offers=ranked_by_date[out_d],
                settings=settings,
                storage=store,
                dry_run=dry_run,
            )
            evaluations.append(evaluation)
            if evaluation.alert is not None:
                channels = active_dispatcher.dispatch(evaluation.alert, dry_run=dry_run)
                alerts_sent.append((deal_key, channels))
                if not dry_run and channels:
                    fp = build_alert_fingerprint(deal_key, evaluation.alert.winner)
                    store.record_sent_alert(
                        fingerprint=fp,
                        deal_key=deal_key,
                        true_total_eur=evaluation.alert.winner.true_total_eur,
                        trigger_reason=",".join(evaluation.alert.trigger_reasons),
                        channel=",".join(channels),
                    )
        _maybe_warn_zero_offers(
            settings=settings,
            store=store,
            active_dispatcher=active_dispatcher,
            provider_name=provider_label,
            dates_count=len(date_pairs),
            raw_offer_count=len(all_raw),
            dry_run=dry_run,
        )
        _maybe_send_daily_heartbeat(
            settings=settings,
            store=store,
            active_dispatcher=active_dispatcher,
            dates_count=len(date_pairs),
            raw_offer_count=len(all_raw),
            evaluations=evaluations,
            alerts_sent=alerts_sent,
            dry_run=dry_run,
            force_heartbeat=force_heartbeat,
        )
        if not dry_run:
            pruned = store.prune_old_data()
            if pruned:
                logger.info("Pruned %d expired history/cache rows from SQLite.", pruned)
        return ScanSummary(
            provider_used=provider_label,
            dates_scanned=date_pairs,
            raw_offer_count=len(all_raw),
            evaluations=evaluations,
            alerts_sent=alerts_sent,
            quota_usage=quota_guard.get_usage_summary(),
        )

    def _build_req(out_date: str, ret_date: str | None) -> SearchRequest:
        return SearchRequest(
            origins=settings.origin_list,
            destinations=settings.destination_list,
            outbound_date=out_date,
            return_date=ret_date,
            trip_type=settings.trip_type,
            currency="EUR",
            max_stops=settings.max_stops,
        )

    all_raw = _run_batch([_build_req(out_date, ret_date) for out_date, ret_date in date_pairs])

    grouped_raw: dict[str, list[RawFlightOffer]] = defaultdict(list)
    for raw in all_raw:
        key = build_deal_key(raw, granularity=settings.tracking_granularity)
        grouped_raw[key].append(raw)

    evaluations: list[DealEvaluation] = []
    alerts_sent: list[tuple[str, list[str]]] = []

    for deal_key in sorted(grouped_raw):
        ranked = rank_and_filter_offers(grouped_raw[deal_key], settings, scan_date=reference_today)
        evaluation = evaluate_deals_for_key(
            deal_key=deal_key,
            ranked_offers=ranked,
            settings=settings,
            storage=store,
            dry_run=dry_run,
        )
        evaluations.append(evaluation)

        if evaluation.alert is not None:
            channels = active_dispatcher.dispatch(evaluation.alert, dry_run=dry_run)
            alerts_sent.append((deal_key, channels))
            if not dry_run and channels:
                fp = build_alert_fingerprint(deal_key, evaluation.alert.winner)
                store.record_sent_alert(
                    fingerprint=fp,
                    deal_key=deal_key,
                    true_total_eur=evaluation.alert.winner.true_total_eur,
                    trigger_reason=",".join(evaluation.alert.trigger_reasons),
                    channel=",".join(channels),
                )

    _maybe_warn_zero_offers(
        settings=settings,
        store=store,
        active_dispatcher=active_dispatcher,
        provider_name=active_provider.name,
        dates_count=len(date_pairs),
        raw_offer_count=len(all_raw),
        dry_run=dry_run,
    )
    _maybe_send_daily_heartbeat(
        settings=settings,
        store=store,
        active_dispatcher=active_dispatcher,
        dates_count=len(date_pairs),
        raw_offer_count=len(all_raw),
        evaluations=evaluations,
        alerts_sent=alerts_sent,
        dry_run=dry_run,
        force_heartbeat=force_heartbeat,
    )
    return ScanSummary(
        provider_used=active_provider.name,
        dates_scanned=date_pairs,
        raw_offer_count=len(all_raw),
        evaluations=evaluations,
        alerts_sent=alerts_sent,
        quota_usage=quota_guard.get_usage_summary(),
    )
