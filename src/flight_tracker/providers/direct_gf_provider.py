"""Zero-API-key Google Flights direct provider using `fast-flights` v3+ with multi-origin batching."""

from __future__ import annotations

import base64
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from ..airports import EGYPTIAN_DESTINATIONS, RED_SEA_HUBS, canonical_airport, normalize_airport_for_provider
from ..models import RawFlightOffer
from ..quota_guard import QuotaGuard
from .base import FlightProvider, SearchRequest
from .serpapi_provider import _extract_airline_code

logger = logging.getLogger(__name__)

GOOGLE_FLIGHTS_URL = "https://www.google.com/travel/flights"
EGYPT_AIRPORT_CODES = set(EGYPTIAN_DESTINATIONS) | set(RED_SEA_HUBS)


def _encode_varint(value: int) -> bytes:
    """Encode a non-negative integer as a Protobuf base-128 varint."""
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def _wrap_field(field_number: int, payload: bytes) -> bytes:
    tag = _encode_varint((field_number << 3) | 2)
    return tag + _encode_varint(len(payload)) + payload


def _build_multi_airport_tfs(origins: list[str], dests: list[str], request: SearchRequest) -> str:
    """Build a Google Flights `tfs` Protobuf token supporting 1+ origins and 1+ destinations."""
    from fast_flights import FlightQuery, Passengers, create_query
    from fast_flights.pb import flights_pb2

    legs = [
        FlightQuery(
            date=request.outbound_date,
            from_airport=origins[0],
            to_airport=dests[0],
            max_stops=request.max_stops,
        )
    ]
    if request.trip_type == "round_trip" and request.return_date:
        legs.append(
            FlightQuery(
                date=request.return_date,
                from_airport=dests[0],
                to_airport=origins[0],
                max_stops=request.max_stops,
            )
        )

    query = create_query(
        flights=legs,
        trip="round-trip" if request.trip_type == "round_trip" else "one-way",
        seat="economy",
        passengers=Passengers(adults=request.adults),
        currency=request.currency,
        max_stops=request.max_stops,
    )

    if len(origins) <= 1 and len(dests) <= 1:
        return query.to_str()

    info = query.pb()
    extra_outbound_bytes = b"".join(
        _wrap_field(13, flights_pb2.Airport(airport=orig).SerializeToString())
        for orig in origins[1:]
    ) + b"".join(
        _wrap_field(14, flights_pb2.Airport(airport=dest).SerializeToString())
        for dest in dests[1:]
    )
    outbound_fd = info.data[0].SerializeToString() + extra_outbound_bytes
    repeated_fds = _wrap_field(3, outbound_fd)

    if len(info.data) > 1:
        extra_return_bytes = b"".join(
            _wrap_field(13, flights_pb2.Airport(airport=dest).SerializeToString())
            for dest in dests[1:]
        ) + b"".join(
            _wrap_field(14, flights_pb2.Airport(airport=orig).SerializeToString())
            for orig in origins[1:]
        )
        return_fd = info.data[1].SerializeToString() + extra_return_bytes
        repeated_fds += _wrap_field(3, return_fd)

    tail_info = flights_pb2.Info(
        seat=info.seat,
        trip=info.trip,
        passengers=info.passengers,
        max_price=info.max_price if info.HasField("max_price") else None,
    ).SerializeToString()

    return base64.b64encode(repeated_fds + tail_info).decode("utf-8")


def _build_multi_origin_tfs(origins: list[str], dest: str, request: SearchRequest) -> str:
    """Build a Google Flights `tfs` Protobuf token batching all origins into 1 request."""
    return _build_multi_airport_tfs(origins, [dest], request)


def _build_single_origin_multi_dest_tfs(origin: str, dests: list[str], request: SearchRequest) -> str:
    """Build a Google Flights `tfs` Protobuf token batching 1 origin to multiple destinations."""
    return _build_multi_airport_tfs([origin], dests, request)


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
    """Free direct Google Flights wrapper using `fast-flights` + multi-origin Protobuf batching."""

    name = "google_flights_direct"

    def __init__(
        self,
        quota_guard: QuotaGuard | None = None,
        max_workers: int = 2,
    ) -> None:
        self.quota_guard = quota_guard
        self.max_workers = max(1, max_workers)
        self._thread_local = threading.local()

    def _reset_client(self) -> None:
        self._thread_local.client = None

    def _get_client(self) -> Any:
        client = getattr(self._thread_local, "client", None)
        if client is None:
            from primp import Client

            client = Client(
                impersonate="chrome_145",
                impersonate_os="macos",
                referer=True,
                cookie_store=True,
            )
            self._thread_local.client = client
        return client

    def is_configured(self) -> bool:
        try:
            from fast_flights import create_query, get_flights  # noqa: F401
        except ImportError:
            return False
        return True

    def _fetch_tfs_batch(
        self,
        origins: list[str],
        dests: list[str],
        request: SearchRequest,
        reverse_batch: bool = False,
    ) -> list[RawFlightOffer]:
        from fast_flights import FlightsNotFound
        from fast_flights.parser import parse

        norm_origins = list(dict.fromkeys(normalize_airport_for_provider(o, "google_flights") for o in origins))
        norm_dests = list(dict.fromkeys(normalize_airport_for_provider(d, "google_flights") for d in dests))
        cache_params = {
            "v": 3,
            "origins": norm_origins,
            "dests": norm_dests,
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

        allowed_origins = {canonical_airport(o) for o in request.origins}
        allowed_dests = {canonical_airport(d) for d in request.destinations}

        should_cache = False
        parsed: list[RawFlightOffer] = []
        try:
            tfs = _build_multi_airport_tfs(norm_origins, norm_dests, request)
            res = None
            for attempt in range(2):
                res = self._get_client().get(
                    GOOGLE_FLIGHTS_URL,
                    params={"tfs": tfs, "hl": "", "curr": request.currency},
                )
                res_url = str(getattr(res, "url", "")).lower()
                res_head = (getattr(res, "text", "")[:600] or "").lower()
                if "sgsync" in res_url or "sgsync" in res_head:
                    if attempt == 0:
                        self._reset_client()
                        time.sleep(0.4)
                        continue
                    logger.warning(
                        "Direct Google Flights hit sgsync interstitial for %s->%s (%s); skipping cache.",
                        ",".join(norm_origins),
                        ",".join(norm_dests),
                        request.outbound_date,
                    )
                    return []
                break

            result = parse(res.text)
            parsed = [
                offer
                for offer in parse_fast_flights_results(result, norm_origins[0], norm_dests[0], request)
                if offer.origin in allowed_origins and offer.destination in allowed_dests
            ]
            should_cache = len(parsed) > 0
        except FlightsNotFound as exc:
            logger.debug(
                "No direct Google Flights results for %s->%s (%s): %s",
                ",".join(norm_origins),
                ",".join(norm_dests),
                request.outbound_date,
                exc,
            )
            should_cache = True
        except (TypeError, IndexError, AttributeError) as exc:
            logger.debug(
                "No parseable direct Google Flights results for %s->%s (%s): %s",
                ",".join(norm_origins),
                ",".join(norm_dests),
                request.outbound_date,
                exc,
            )
            return []
        except Exception as exc:
            logger.warning(
                "Direct Google Flights query failed for %s->%s (%s): %s",
                ",".join(norm_origins),
                ",".join(norm_dests),
                request.outbound_date,
                exc,
            )
            return []

        if self.quota_guard and should_cache:
            self.quota_guard.put_cache(
                self.name,
                cache_params,
                [offer.model_dump() for offer in parsed],
            )
        return parsed

    def _plan_search_batches(
        self,
        norm_origins: list[str],
        dests: list[str],
        request: SearchRequest,
    ) -> list[tuple[list[str], list[str], bool]]:
        """Plan TFS batches balancing crowding avoidance (single CAI dest / Cairo hubs) with request budget."""
        is_return_direction = bool(norm_origins) and set(norm_origins).issubset(EGYPT_AIRPORT_CODES)
        if is_return_direction:
            dest_chunks = [dests[i : i + 7] for i in range(0, len(dests), 7)]
            primary_cairo = [o for o in norm_origins if o in {"CAI", "SPX"}]
            secondary_egypt = [o for o in norm_origins if o not in {"CAI", "SPX"}]
            sec_chunks = [secondary_egypt[i : i + 3] for i in range(0, len(secondary_egypt), 3)]
            tasks: list[tuple[list[str], list[str], bool]] = [
                ([orig], d_chunk, True) for orig in primary_cairo for d_chunk in dest_chunks
            ]
            tasks.extend((s_chunk, d_chunk, True) for s_chunk in sec_chunks for d_chunk in dest_chunks)
            return tasks

        if request.trip_type == "one_way" and len(dests) == 1 and len(norm_origins) <= 4:
            # Query each Milan origin separately so MXP does not crowd out BGY carriers (e.g. Nile Air).
            return [([orig], dests, False) for orig in norm_origins]

        origin_chunks = [norm_origins[i : i + 7] for i in range(0, len(norm_origins), 7)]
        return [(o_chunk, [dest], False) for o_chunk in origin_chunks for dest in dests]

    def search_flights(self, request: SearchRequest) -> list[RawFlightOffer]:
        if not self.is_configured():
            logger.warning("fast-flights package is not installed; skipping direct Google Flights scan.")
            return []

        dests = list(dict.fromkeys(normalize_airport_for_provider(d, "google_flights") for d in request.destinations))
        norm_origins = list(dict.fromkeys(normalize_airport_for_provider(o, "google_flights") for o in request.origins))
        if not norm_origins or not dests:
            return []

        tasks = self._plan_search_batches(norm_origins, dests, request)

        offers: list[RawFlightOffer] = []
        with ThreadPoolExecutor(max_workers=min(self.max_workers, len(tasks))) as pool:
            futures = [
                pool.submit(self._fetch_tfs_batch, o_list, d_list, request, rev)
                for o_list, d_list, rev in tasks
            ]
            for fut in as_completed(futures):
                offers.extend(fut.result())
        return offers
