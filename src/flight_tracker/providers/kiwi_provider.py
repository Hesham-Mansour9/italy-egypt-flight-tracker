"""Zero-API-key Kiwi.com (Skypicker) GraphQL flight provider for cloud/CI reliability."""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx

from ..airports import canonical_airport, normalize_airport_for_provider
from ..models import RawFlightOffer
from ..quota_guard import QuotaGuard
from .base import FlightProvider, SearchRequest

logger = logging.getLogger(__name__)

KIWI_GRAPHQL_URL = "https://api.skypicker.com/umbrella/v2/graphql?featureName=SearchOneWayItinerariesQuery"

_ONE_WAY_QUERY = """
query SearchOneWayItinerariesQuery($search: SearchOnewayInput!, $filter: ItinerariesFilterInput, $options: ItinerariesOptionsInput) {
  onewayItineraries(search: $search, filter: $filter, options: $options) {
    __typename
    ... on Itineraries {
      itineraries {
        ... on ItineraryOneWay {
          priceEur { amount }
          duration
          bookingOptions { edges { node { bookingUrl } } }
          sector {
            sectorSegments {
              segment {
                code
                duration
                source { localTime station { code name } }
                destination { localTime station { code name } }
                carrier { code name }
              }
            }
          }
        }
      }
    }
  }
}
"""

_DEFAULT_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "Origin": "https://www.kiwi.com",
    "Referer": "https://www.kiwi.com/",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
}


def _format_kiwi_dt(raw_dt: str | None, fallback_date: str) -> str:
    if not raw_dt:
        return fallback_date
    cleaned = raw_dt.strip().replace("T", " ")
    return cleaned[:16] if len(cleaned) >= 16 else cleaned


def parse_kiwi_response(payload: dict[str, Any], request: SearchRequest) -> list[RawFlightOffer]:
    """Parse Kiwi.com GraphQL SearchOneWayItinerariesQuery JSON into RawFlightOffer items."""
    data = payload.get("data") or {}
    root = data.get("onewayItineraries") or {}
    itineraries = root.get("itineraries") or []

    allowed_origins = {canonical_airport(o) for o in request.origins}
    allowed_dests = {canonical_airport(d) for d in request.destinations}
    offers: list[RawFlightOffer] = []

    for it in itineraries:
        if not isinstance(it, dict):
            continue
        price_obj = it.get("priceEur") or {}
        raw_amount = price_obj.get("amount")
        try:
            price_eur = float(raw_amount)
        except (TypeError, ValueError):
            continue
        if price_eur <= 0:
            continue

        sector = it.get("sector") or {}
        sector_segments = sector.get("sectorSegments") or []
        segments = [ss.get("segment") for ss in sector_segments if isinstance(ss, dict) and isinstance(ss.get("segment"), dict)]
        if not segments:
            continue

        stops = max(0, len(segments) - 1)
        if stops > request.max_stops:
            continue

        first_seg = segments[0]
        last_seg = segments[-1]
        src_station = (first_seg.get("source") or {}).get("station") or {}
        dst_station = (last_seg.get("destination") or {}).get("station") or {}

        origin_code = canonical_airport(str(src_station.get("code") or ""))
        dest_code = canonical_airport(str(dst_station.get("code") or ""))
        if not origin_code or not dest_code:
            continue
        if allowed_origins and origin_code not in allowed_origins:
            continue
        if allowed_dests and dest_code not in allowed_dests:
            continue

        carrier = first_seg.get("carrier") or {}
        airline_code = str(carrier.get("code") or "").strip().upper()
        airline_name = str(carrier.get("name") or airline_code or "Unknown").strip()
        flight_numbers = [
            f"{(seg.get('carrier') or {}).get('code', '')} {seg.get('code', '')}".strip()
            for seg in segments
            if seg.get("code")
        ]

        duration_seconds = it.get("duration") or 0
        try:
            duration_minutes = max(0, int(duration_seconds) // 60)
        except (TypeError, ValueError):
            duration_minutes = sum(int(seg.get("duration") or 0) // 60 for seg in segments)

        booking_edges = (it.get("bookingOptions") or {}).get("edges") or []
        booking_url = ""
        if booking_edges and isinstance(booking_edges[0], dict):
            raw_url = str(((booking_edges[0].get("node") or {}).get("bookingUrl")) or "").strip()
            if raw_url.startswith("/"):
                booking_url = f"https://www.kiwi.com{raw_url}"
            elif raw_url.startswith("http"):
                booking_url = raw_url

        offers.append(
            RawFlightOffer(
                provider="kiwi_graphql",
                airline_code=airline_code,
                airline_name=airline_name,
                flight_numbers=flight_numbers,
                origin=origin_code,
                destination=dest_code,
                origin_name=str(src_station.get("name") or origin_code),
                destination_name=str(dst_station.get("name") or dest_code),
                departure_dt=_format_kiwi_dt((first_seg.get("source") or {}).get("localTime"), request.outbound_date),
                arrival_dt=_format_kiwi_dt((last_seg.get("destination") or {}).get("localTime"), request.outbound_date),
                outbound_date=request.outbound_date,
                return_date=request.return_date,
                trip_type="one_way",
                stops=stops,
                duration_minutes=duration_minutes,
                base_fare_eur=round(price_eur, 2),
                booking_url=booking_url,
            )
        )

    return offers


class KiwiProvider(FlightProvider):
    """Free public Kiwi.com GraphQL provider that works reliably from datacenter/CI IPs."""

    name = "kiwi_graphql"

    def __init__(
        self,
        quota_guard: QuotaGuard | None = None,
        max_workers: int = 4,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.quota_guard = quota_guard
        self.max_workers = max(1, max_workers)
        self.timeout_seconds = timeout_seconds
        self._thread_local = threading.local()

    def _get_client(self) -> httpx.Client:
        client = getattr(self._thread_local, "client", None)
        if client is None:
            client = httpx.Client(headers=_DEFAULT_HEADERS, timeout=self.timeout_seconds)
            self._thread_local.client = client
        return client

    def is_configured(self) -> bool:
        return True

    def search_flights(self, request: SearchRequest) -> list[RawFlightOffer]:
        if request.trip_type == "round_trip":
            return []

        norm_origins = list(dict.fromkeys(normalize_airport_for_provider(o, "google_flights") for o in request.origins))
        norm_dests = list(dict.fromkeys(normalize_airport_for_provider(d, "google_flights") for d in request.destinations))
        if not norm_origins or not norm_dests:
            return []

        cache_params = {
            "v": 1,
            "origins": norm_origins,
            "dests": norm_dests,
            "outbound_date": request.outbound_date,
            "currency": request.currency,
            "max_stops": request.max_stops,
            "adults": request.adults,
        }
        if self.quota_guard:
            cached = self.quota_guard.get_cached(self.name, cache_params)
            if cached is not None:
                return [RawFlightOffer(**item) for item in cached]

        variables = {
            "search": {
                "itinerary": {
                    "source": {"ids": [f"Airport:{code}" for code in norm_origins]},
                    "destination": {"ids": [f"Airport:{code}" for code in norm_dests]},
                    "outboundDepartureDate": {
                        "start": f"{request.outbound_date}T00:00:00",
                        "end": f"{request.outbound_date}T23:59:59",
                    },
                },
                "passengers": {"adults": request.adults},
                "cabinClass": {"cabinClass": "ECONOMY", "applyMixedClasses": False},
            },
            "filter": {"maxStopsCount": request.max_stops},
            "options": {
                "currency": request.currency,
                "locale": "en",
                "partner": "skypicker",
                "sortBy": "PRICE",
            },
        }

        try:
            resp = self._get_client().post(
                KIWI_GRAPHQL_URL,
                json={"query": _ONE_WAY_QUERY, "variables": variables},
            )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("errors"):
                logger.warning("Kiwi GraphQL error for %s: %s", request.outbound_date, payload["errors"][:1])
                return []
            offers = parse_kiwi_response(payload, request)
        except Exception as exc:
            logger.warning(
                "Kiwi GraphQL query failed for %s->%s (%s): %s",
                ",".join(norm_origins),
                ",".join(norm_dests),
                request.outbound_date,
                exc,
            )
            return []

        if self.quota_guard and offers:
            self.quota_guard.put_cache(
                self.name,
                cache_params,
                [offer.model_dump() for offer in offers],
            )
        return offers

    def search_batch(self, requests: list[SearchRequest]) -> list[RawFlightOffer]:
        if len(requests) <= 1:
            out: list[RawFlightOffer] = []
            for req in requests:
                out.extend(self.search_flights(req))
            return out

        collected: list[RawFlightOffer] = []
        with ThreadPoolExecutor(max_workers=min(self.max_workers, len(requests))) as pool:
            futures = [pool.submit(self.search_flights, req) for req in requests]
            for fut in as_completed(futures):
                collected.extend(fut.result())
        return collected
