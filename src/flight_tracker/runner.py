"""End-to-end scan orchestrator coordinating providers, quota guard, deal evaluation, and alerts."""

from __future__ import annotations

import logging
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date

from .config import Settings
from .deals import build_alert_fingerprint, build_deal_key, evaluate_deals_for_key, rank_and_filter_offers
from .models import DealEvaluation, RawFlightOffer
from .notifiers import NotificationDispatcher, NtfyNotifier, SmtpEmailNotifier, TelegramNotifier
from .providers import (
    DirectGoogleFlightsProvider,
    DuffelProvider,
    FlightProvider,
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
    mock = MockProvider(price_delta_eur=mock_price_delta, wizz_delta_eur=mock_wizz_delta)

    if mode == "mock":
        return mock
    if mode == "serpapi":
        return serpapi
    if mode == "duffel":
        return duffel
    if mode == "google_flights_direct":
        return direct

    # Auto waterfall: SerpApi (if key & quota) -> Duffel (if token & quota) -> Direct Google Flights
    if serpapi.is_configured() and quota_guard.can_spend("serpapi"):
        return serpapi
    if duffel.is_configured() and quota_guard.can_spend("duffel"):
        return duffel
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


def run_scan(
    settings: Settings,
    storage: FlightTrackerStorage | None = None,
    provider: FlightProvider | None = None,
    dispatcher: NotificationDispatcher | None = None,
    dry_run: bool = False,
    provider_override: str | None = None,
    reference_today: date | None = None,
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
    all_raw: list[RawFlightOffer] = []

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

    if active_provider.name == "google_flights_direct" and len(date_pairs) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(date_pairs))) as pool:
            futures = [
                pool.submit(active_provider.search_flights, _build_req(out_date, ret_date))
                for out_date, ret_date in date_pairs
            ]
            for fut in as_completed(futures):
                all_raw.extend(fut.result())
    else:
        for out_date, ret_date in date_pairs:
            req = _build_req(out_date, ret_date)
            try:
                offers = active_provider.search_flights(req)
                all_raw.extend(offers)
            except QuotaExceededError as exc:
                logger.warning("Stopping further queries on %s: %s", active_provider.name, exc)
                if (provider_override or settings.provider_mode) == "auto":
                    fallback = DirectGoogleFlightsProvider(quota_guard=quota_guard)
                    if fallback.is_configured():
                        logger.info("Falling back to free DirectGoogleFlightsProvider for %s", out_date)
                        all_raw.extend(fallback.search_flights(req))
                break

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

    return ScanSummary(
        provider_used=active_provider.name,
        dates_scanned=date_pairs,
        raw_offer_count=len(all_raw),
        evaluations=evaluations,
        alerts_sent=alerts_sent,
        quota_usage=quota_guard.get_usage_summary(),
    )
