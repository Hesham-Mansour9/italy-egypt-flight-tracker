"""Zero-API-key Google Flights direct provider using `fast-flights` v3+."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from ..airports import canonical_airport, normalize_airport_for_provider
from ..models import RawFlightOffer
from ..quota_guard import QuotaGuard
from .base import FlightProvider, SearchRequest
from .serpapi_provider import _extract_airline_code

logger = logging.getLogger(__name__)


def _format_simple_dt(dt_obj: Any, fallback_date: str) -> str:
    if dt_obj is None:
        return fallback_date
    d = getattr(dt_obj, "date", None)
    t = getattr(dt_obj, "time", None)
    if d and len(d) == 3 and t and len(t) == 2:
        return f"{d[0]:04d}-{d[1]:02d}-{d[2]:02d} {t[0]:02d}:{t[1]:02d}"
    return fallback_date


def parse_fast_flights_results(
    result: Any,
    origin: str,
    dest: str,
    request: SearchRequest,
) -> list[RawFlightOffer]:
    """Convert fast-flights v3 ResultList / Flights objects into RawFlightOffer items."""
    offers: list[RawFlightOffer] = []
    items = list(result) if result is not None else []
    for item in items:
        price_val = getattr(item, "price", None)
        if price_val is None or float(price_val) <= 0:
            continue
        legs = getattr(item, "flights", None) or []
        if not legs:
            continue
        stops = max(0, len(legs) - 1)
        if stops > request.max_stops:
            continue

        airlines = getattr(item, "airlines", None) or ["Unknown"]
        airline_name = str(airlines[0])
        item_type = str(getattr(item, "type", "") or "").strip().upper()
        if len(item_type) == 2 and item_type.isalnum():
            airline_code = item_type
        else:
            airline_code = _extract_airline_code("", airline_name)

        first_leg = legs[0]
        last_leg = legs[-1]
        total_duration = sum(int(getattr(leg, "duration", 0) or 0) for leg in legs)
        dep_code = canonical_airport(getattr(getattr(first_leg, "from_airport", None), "code", origin))
        arr_code = canonical_airport(getattr(getattr(last_leg, "to_airport", None), "code", dest))

        offers.append(
            RawFlightOffer(
                provider="google_flights_direct",
                airline_code=airline_code,
                airline_name=airline_name,
                flight_numbers=[],
                origin=dep_code,
                destination=arr_code,
                origin_name=str(getattr(getattr(first_leg, "from_airport", None), "name", dep_code)),
                destination_name=str(getattr(getattr(last_leg, "to_airport", None), "name", arr_code)),
                departure_dt=_format_simple_dt(getattr(first_leg, "departure", None), request.outbound_date),
                arrival_dt=_format_simple_dt(getattr(last_leg, "arrival", None), request.outbound_date),
                outbound_date=request.outbound_date,
                return_date=request.return_date,
                trip_type=request.trip_type,
                stops=stops,
                duration_minutes=total_duration,
                base_fare_eur=float(price_val),
            )
        )
    return offers


class DirectGoogleFlightsProvider(FlightProvider):
    """Free direct Google Flights wrapper using `fast-flights` (zero paid API credits)."""

    name = "google_flights_direct"

    def __init__(
        self,
        quota_guard: QuotaGuard | None = None,
        max_workers: int = 5,
    ) -> None:
        self.quota_guard = quota_guard
        self.max_workers = max(1, max_workers)

    def is_configured(self) -> bool:
        try:
            from fast_flights import create_query, get_flights  # noqa: F401
        except ImportError:
            return False
        return True

    def _fetch_pair(
        self,
        origin: str,
        dest: str,
        request: SearchRequest,
    ) -> list[RawFlightOffer]:
        from fast_flights import FlightQuery, FlightsNotFound, Passengers, create_query, get_flights

        norm_o = normalize_airport_for_provider(origin, "google_flights")
        norm_d = normalize_airport_for_provider(dest, "google_flights")
        cache_params = {
            "origin": norm_o,
            "dest": norm_d,
            "outbound_date": request.outbound_date,
            "return_date": request.return_date,
            "trip_type": request.trip_type,
            "currency": request.currency,
            "max_stops": request.max_stops,
            "adults": request.adults,
        }
        if self.quota_guard:
            cached = self.quota_guard.get_cached(self.name, cache_params)
            if cached is not None:
                return [RawFlightOffer(**item) for item in cached]

        legs = [
            FlightQuery(
                date=request.outbound_date,
                from_airport=norm_o,
                to_airport=norm_d,
                max_stops=request.max_stops,
            )
        ]
        if request.trip_type == "round_trip" and request.return_date:
            legs.append(
                FlightQuery(
                    date=request.return_date,
                    from_airport=norm_d,
                    to_airport=norm_o,
                    max_stops=request.max_stops,
                )
            )

        try:
            query = create_query(
                flights=legs,
                trip="round-trip" if request.trip_type == "round_trip" else "one-way",
                seat="economy",
                passengers=Passengers(adults=request.adults),
                currency=request.currency,
                max_stops=request.max_stops,
            )
            result = get_flights(query)
        except (FlightsNotFound, TypeError, IndexError, AttributeError) as exc:
            # fast-flights raises TypeError/IndexError/AttributeError when a route has 0 flights on a date
            logger.debug("No direct Google Flights results for %s->%s (%s): %s", norm_o, norm_d, request.outbound_date, exc)
            parsed: list[RawFlightOffer] = []
        except Exception as exc:
            logger.warning("Direct Google Flights query failed for %s->%s: %s", norm_o, norm_d, exc)
            return []
        else:
            parsed = parse_fast_flights_results(result, norm_o, norm_d, request)

        if self.quota_guard:
            self.quota_guard.put_cache(
                self.name,
                cache_params,
                [offer.model_dump() for offer in parsed],
            )
        return parsed

    def search_flights(self, request: SearchRequest) -> list[RawFlightOffer]:
        if not self.is_configured():
            logger.warning("fast-flights package is not installed; skipping direct Google Flights scan.")
            return []

        pairs = [
            (origin, dest)
            for origin in request.origins
            for dest in request.destinations
        ]
        if not pairs:
            return []

        offers: list[RawFlightOffer] = []
        with ThreadPoolExecutor(max_workers=min(self.max_workers, len(pairs))) as pool:
            futures = [pool.submit(self._fetch_pair, origin, dest, request) for origin, dest in pairs]
            for fut in as_completed(futures):
                offers.extend(fut.result())
        return offers
