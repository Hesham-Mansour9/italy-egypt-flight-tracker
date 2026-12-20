"""Zero-API-key Google Flights direct provider using `fast-flights` v3+ with multi-origin batching."""

from __future__ import annotations

import base64
import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from itertools import chain
from types import SimpleNamespace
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


def _expand_js_time(value: Any) -> tuple[int, int]:
    padded = [*(value or []), None, None]
    return (int(padded[0] or 0), int(padded[1] or 0))


def parse_google_flights_js(js: str) -> list[SimpleNamespace]:
    """Fault-tolerant parser reading both Best Flights (payload[2]) and Other Flights (payload[3])."""
    from fast_flights import FlightsNotFound

    if "data:" not in js:
        raise ValueError("Missing 'data:' marker in Google Flights script payload")

    data_str = js.split("data:", 1)[1].rsplit(",", 1)[0].strip()
    if data_str.endswith("errorHasStatus: true"):
        raise FlightsNotFound("no flights found; received error")

    payload = json.loads(data_str)
    if not isinstance(payload, list) or len(payload) < 4:
        return []

    groups: list[list[Any]] = []
    for section in payload[2:4]:
        if isinstance(section, list) and section and isinstance(section[0], list):
            groups.append(section[0])

    results: list[SimpleNamespace] = []
    for item in chain.from_iterable(groups):
        try:
            if not isinstance(item, list) or len(item) < 2 or not isinstance(item[0], list):
                continue
            flight = item[0]
            fare_block = item[1]
            fare = fare_block[0] if (isinstance(fare_block, list) and fare_block) else None
            price = fare[1] if (isinstance(fare, list) and len(fare) > 1) else None
            if price is None or float(price) <= 0:
                # Skip unpriced itineraries cleanly instead of crashing the whole page
                continue

            typ = flight[0] if len(flight) > 0 else ""
            airlines = flight[1] if (len(flight) > 1 and isinstance(flight[1], list) and flight[1]) else ["Unknown"]
            raw_segments = flight[2] if (len(flight) > 2 and isinstance(flight[2], list)) else []
            if not raw_segments:
                continue

            sg_flights: list[SimpleNamespace] = []
            for seg in raw_segments:
                if not isinstance(seg, list) or len(seg) < 22:
                    continue
                from_airport = SimpleNamespace(code=str(seg[3] or ""), name=str(seg[4] or ""))
                to_airport = SimpleNamespace(code=str(seg[6] or ""), name=str(seg[5] or ""))
                dep_time = _expand_js_time(seg[8])
                dep_date = tuple(seg[20]) if isinstance(seg[20], list) else ()
                arr_time = _expand_js_time(seg[10])
                arr_date = tuple(seg[21]) if isinstance(seg[21], list) else ()
                duration = int(seg[11] or 0)
                sg_flights.append(
                    SimpleNamespace(
                        from_airport=from_airport,
                        to_airport=to_airport,
                        departure=SimpleNamespace(date=dep_date, time=dep_time),
                        arrival=SimpleNamespace(date=arr_date, time=arr_time),
                        duration=duration,
                    )
                )
            if not sg_flights:
                continue

            results.append(
                SimpleNamespace(
                    type=typ,
                    price=price,
                    airlines=airlines,
                    flights=sg_flights,
                )
            )
        except Exception:
            continue

    return results


def parse_google_flights_html(html: str) -> list[SimpleNamespace]:
    """Extract embedded AF_initDataCallback ds:1 flight data from Google Flights HTML."""
    from selectolax.lexbor import LexborHTMLParser

    parser = LexborHTMLParser(html)
    script = parser.css_first(r"script.ds\:1")
    if script is not None:
        return parse_google_flights_js(script.text())

    for node in parser.css("script"):
        txt = node.text() or ""
        if "AF_initDataCallback" in txt and ("'ds:1'" in txt or '"ds:1"' in txt) and "data:" in txt:
            return parse_google_flights_js(txt)

    raise AttributeError("Google Flights ds:1 data script not found in HTML")


def _effective_cache_ttl_minutes(request: SearchRequest, base_ttl: int) -> int:
    """Use staggered 25-35m cache TTL for distant/RT queries to cut burst rate by >50%."""
    if base_ttl <= 0:
        return 0
    if request.trip_type == "round_trip":
        return max(base_ttl, 35)
    try:
        days_out = (date.fromisoformat(request.outbound_date[:10]) - date.today()).days
    except ValueError:
        return base_ttl
    if days_out > 14:
        return max(base_ttl, 25)
    return base_ttl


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
        max_workers: int = 1,
        request_delay_seconds: float = 0.06,
    ) -> None:
        self.quota_guard = quota_guard
        self.max_workers = max(1, max_workers)
        self.request_delay_seconds = max(0.0, request_delay_seconds)
        self._thread_local = threading.local()
        self._stats_lock = threading.Lock()
        self._stats: dict[str, int] = {
            "cache_hits": 0,
            "live_ok": 0,
            "live_empty": 0,
            "sgsync": 0,
            "stale_fallbacks": 0,
            "parse_errors": 0,
        }

    def _inc_stat(self, key: str) -> None:
        with self._stats_lock:
            self._stats[key] = self._stats.get(key, 0) + 1

    def get_and_reset_stats(self) -> dict[str, int]:
        with self._stats_lock:
            snap = dict(self._stats)
            for k in self._stats:
                self._stats[k] = 0
            return snap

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

        norm_origins = list(dict.fromkeys(normalize_airport_for_provider(o, "google_flights") for o in origins))
        norm_dests = list(dict.fromkeys(normalize_airport_for_provider(d, "google_flights") for d in dests))
        cache_params = {
            "v": 4,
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
            eff_ttl = _effective_cache_ttl_minutes(request, self.quota_guard.cache_ttl_minutes)
            cached = self.quota_guard.get_cached(self.name, cache_params, ttl_override_minutes=eff_ttl)
            if cached is not None:
                self._inc_stat("cache_hits")
                return [RawFlightOffer(**item) for item in cached]

        allowed_origins = {canonical_airport(o) for o in request.origins}
        allowed_dests = {canonical_airport(d) for d in request.destinations}

        def _fallback_stale() -> list[RawFlightOffer]:
            if self.quota_guard:
                stale = self.quota_guard.get_cached(self.name, cache_params, ttl_override_minutes=90)
                if stale:
                    self._inc_stat("stale_fallbacks")
                    return [RawFlightOffer(**item) for item in stale]
            return []

        should_cache = False
        parsed: list[RawFlightOffer] = []
        try:
            tfs = _build_multi_airport_tfs(norm_origins, norm_dests, request)
            res = None
            for attempt in range(2):
                if self.request_delay_seconds > 0:
                    time.sleep(self.request_delay_seconds)
                res = self._get_client().get(
                    GOOGLE_FLIGHTS_URL,
                    params={"tfs": tfs, "hl": "en", "curr": request.currency},
                )
                res_url = str(getattr(res, "url", "")).lower()
                res_head = (getattr(res, "text", "")[:1200] or "").lower()
                if "sgsync" in res_url or "sgsync" in res_head:
                    if attempt == 0:
                        self._reset_client()
                        time.sleep(0.5)
                        continue
                    self._inc_stat("sgsync")
                    logger.warning(
                        "Direct Google Flights hit sgsync interstitial for %s->%s (%s); skipping cache.",
                        ",".join(norm_origins),
                        ",".join(norm_dests),
                        request.outbound_date,
                    )
                    return _fallback_stale()
                break

            result = parse_google_flights_html(res.text)
            parsed = [
                offer
                for offer in parse_fast_flights_results(result, norm_origins[0], norm_dests[0], request)
                if offer.origin in allowed_origins and offer.destination in allowed_dests
            ]
            if parsed:
                self._inc_stat("live_ok")
                should_cache = True
            else:
                self._inc_stat("live_empty")
                # Never cache empty results: Azure datacenter throttling can serve empty ds:1 temporarily.
                should_cache = False
        except FlightsNotFound as exc:
            self._inc_stat("live_empty")
            logger.debug(
                "No direct Google Flights results for %s->%s (%s): %s",
                ",".join(norm_origins),
                ",".join(norm_dests),
                request.outbound_date,
                exc,
            )
            should_cache = False
        except (TypeError, IndexError, AttributeError, ValueError) as exc:
            self._inc_stat("parse_errors")
            logger.debug(
                "No parseable direct Google Flights results for %s->%s (%s): %s",
                ",".join(norm_origins),
                ",".join(norm_dests),
                request.outbound_date,
                exc,
            )
            return _fallback_stale()
        except Exception as exc:
            self._inc_stat("parse_errors")
            logger.warning(
                "Direct Google Flights query failed for %s->%s (%s): %s",
                ",".join(norm_origins),
                ",".join(norm_dests),
                request.outbound_date,
                exc,
            )
            return _fallback_stale()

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
        """Plan TFS batches balancing crowding avoidance (BGY LCCs / Cairo hubs) with request budget."""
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
            # Isolate Bergamo (BGY) so MXP/LIN legacy flights never crowd out Nile Air / Air Arabia,
            # while batching MXP+LIN together to reduce outbound HTTP requests by 33%.
            lcc_hubs = [o for o in norm_origins if o == "BGY"]
            other_hubs = [o for o in norm_origins if o != "BGY"]
            batches: list[tuple[list[str], list[str], bool]] = []
            for orig in lcc_hubs:
                batches.append(([orig], dests, False))
            if other_hubs:
                batches.append((other_hubs, dests, False))
            return batches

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
