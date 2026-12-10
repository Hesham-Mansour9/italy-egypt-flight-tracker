"""SerpApi Google Flights provider with multi-airport batching and optional booking_options lookup."""

from __future__ import annotations

import re
from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from ..airports import canonical_airport, normalize_airport_for_provider
from ..models import RawFlightOffer
from ..quota_guard import QuotaGuard
from .base import FlightProvider, SearchRequest

SERPAPI_SEARCH_URL = "https://serpapi.com/search.json"

AIRLINE_NAME_TO_CODE: dict[str, str] = {
    "wizz air malta": "W4",
    "wizz air": "W6",
    "easyjet": "U2",
    "egyptair": "MS",
    "nile air": "NP",
    "ita airways": "AZ",
    "neos": "NO",
    "air cairo": "SM",
    "air arabia egypt": "E5",
    "air arabia": "E5",
}


def _extract_airline_code(flight_number: str, airline_name: str) -> str:
    if flight_number:
        prefix = flight_number.strip().split()[0][:2].upper()
        if prefix.isalnum() and len(prefix) == 2:
            return prefix
    lower = airline_name.strip().lower()
    for key, code in AIRLINE_NAME_TO_CODE.items():
        if key in lower:
            return code
    return "UNK"


def _parse_baggage_extensions(extensions: list[str] | None) -> tuple[int | None, int | None]:
    if not extensions:
        return None, None
    carry_on: int | None = None
    checked: int | None = None
    for ext in extensions:
        text = str(ext).lower()
        if "carry-on" in text or "cabin bag" in text:
            if "for a fee" in text or "no carry-on" in text or "not included" in text:
                carry_on = 0
            elif "included" in text or "free" in text:
                carry_on = 1
        if "checked bag" in text:
            if "for a fee" in text or "no checked" in text or "not included" in text:
                checked = 0
            elif "included" in text or "free" in text:
                checked = 1
    return carry_on, checked


def _parse_euro_amount(text: str) -> float | None:
    match = re.search(r"(?:€|EUR)\s*(\d+(?:[.,]\d{1,2})?)", text, re.IGNORECASE)
    if not match:
        return None
    return float(match.group(1).replace(",", "."))


def parse_serpapi_response(
    payload: dict[str, Any],
    request: SearchRequest,
) -> list[RawFlightOffer]:
    """Parse SerpApi Google Flights JSON payload into RawFlightOffer objects."""
    offers: list[RawFlightOffer] = []
    search_url = str(payload.get("search_metadata", {}).get("google_flights_url") or "")

    raw_groups = [
        *(payload.get("best_flights") or []),
        *(payload.get("other_flights") or []),
    ]
    for itinerary in raw_groups:
        price_val = itinerary.get("price")
        if price_val is None:
            continue
        legs = itinerary.get("flights") or []
        if not legs:
            continue

        first_leg = legs[0]
        last_leg = legs[-1]
        origin_id = canonical_airport(first_leg.get("departure_airport", {}).get("id", ""))
        dest_id = canonical_airport(last_leg.get("arrival_airport", {}).get("id", ""))

        airline_name = str(first_leg.get("airline") or "Unknown")
        flight_numbers = [str(leg.get("flight_number") or "").strip() for leg in legs if leg.get("flight_number")]
        airline_code = _extract_airline_code(flight_numbers[0] if flight_numbers else "", airline_name)

        carry_inc, checked_inc = _parse_baggage_extensions(itinerary.get("extensions"))

        offers.append(
            RawFlightOffer(
                provider="serpapi",
                airline_code=airline_code,
                airline_name=airline_name,
                flight_numbers=flight_numbers,
                origin=origin_id,
                destination=dest_id,
                origin_name=str(first_leg.get("departure_airport", {}).get("name") or origin_id),
                destination_name=str(last_leg.get("arrival_airport", {}).get("name") or dest_id),
                departure_dt=str(first_leg.get("departure_airport", {}).get("time") or request.outbound_date),
                arrival_dt=str(last_leg.get("arrival_airport", {}).get("time") or request.outbound_date),
                outbound_date=request.outbound_date,
                return_date=request.return_date,
                trip_type=request.trip_type,
                stops=max(0, len(legs) - 1),
                duration_minutes=int(itinerary.get("total_duration") or 0),
                base_fare_eur=float(price_val),
                included_carry_on_bags=carry_inc,
                included_checked_bags=checked_inc,
                booking_url=search_url,
                booking_token=itinerary.get("booking_token"),
            )
        )
    return offers


class SerpApiProvider(FlightProvider):
    """Fetches multi-airport Google Flights results via SerpApi with quota & TTL caching."""

    name = "serpapi"

    def __init__(
        self,
        api_key: str,
        quota_guard: QuotaGuard | None = None,
        fetch_booking_options: bool = False,
        target_budget_eur: float = 130.0,
    ) -> None:
        self.api_key = api_key.strip()
        self.quota_guard = quota_guard
        self.fetch_booking_options = fetch_booking_options
        self.target_budget_eur = target_budget_eur

    def is_configured(self) -> bool:
        return bool(self.api_key)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.TransportError)),
        reraise=True,
    )
    def _http_get(self, params: dict[str, Any]) -> dict[str, Any]:
        with httpx.Client(timeout=30.0) as client:
            resp = client.get(SERPAPI_SEARCH_URL, params=params)
            resp.raise_for_status()
            return resp.json()

    def _enrich_from_booking_options(self, offer: RawFlightOffer) -> RawFlightOffer:
        if not offer.booking_token:
            return offer
        params = {
            "engine": "google_flights",
            "booking_token": offer.booking_token,
            "currency": "EUR",
            "hl": "en",
        }
        if self.quota_guard:
            cached = self.quota_guard.get_cached("serpapi_booking", params)
            if cached is not None:
                data = cached
            elif not self.quota_guard.can_spend("serpapi"):
                return offer
            else:
                self.quota_guard.spend("serpapi")
                data = self._http_get({**params, "api_key": self.api_key})
                self.quota_guard.put_cache("serpapi_booking", params, data)
        else:
            data = self._http_get({**params, "api_key": self.api_key})

        options = data.get("booking_options") or []
        best_opt = next((o for o in options if o.get("airline")), options[0] if options else None)
        if not best_opt:
            return offer

        updates: dict[str, Any] = {}
        baggage_prices = best_opt.get("baggage_prices") or []
        for entry in baggage_prices:
            line = str(entry).lower()
            amt = _parse_euro_amount(line)
            if "carry-on" in line:
                if "free" in line or "included" in line:
                    updates["included_carry_on_bags"] = 1
                    updates["api_carry_on_fee_eur"] = 0.0
                elif amt is not None:
                    updates["included_carry_on_bags"] = 0
                    updates["api_carry_on_fee_eur"] = amt
            elif "checked" in line:
                if "free" in line or "included" in line:
                    updates["included_checked_bags"] = 1
                    updates["api_checked_bag_fee_eur"] = 0.0
                elif amt is not None:
                    updates["included_checked_bags"] = 0
                    updates["api_checked_bag_fee_eur"] = amt

        booking_req = best_opt.get("booking_request", {})
        if isinstance(booking_req, dict) and booking_req.get("url"):
            updates["booking_url"] = str(booking_req["url"])

        return offer.model_copy(update=updates) if updates else offer

    def search_flights(self, request: SearchRequest) -> list[RawFlightOffer]:
        if not self.is_configured():
            return []

        dep_ids = ",".join(dict.fromkeys(normalize_airport_for_provider(o, "serpapi") for o in request.origins))
        arr_ids = ",".join(dict.fromkeys(normalize_airport_for_provider(d, "serpapi") for d in request.destinations))

        cache_params: dict[str, Any] = {
            "engine": "google_flights",
            "departure_id": dep_ids,
            "arrival_id": arr_ids,
            "outbound_date": request.outbound_date,
            "type": "1" if request.trip_type == "round_trip" else "2",
            "currency": request.currency,
            "hl": "en",
            "stops": str(min(request.max_stops + 1, 3)) if request.max_stops <= 1 else "0",
        }
        if request.trip_type == "round_trip" and request.return_date:
            cache_params["return_date"] = request.return_date

        payload: dict[str, Any] | None = None
        if self.quota_guard:
            payload = self.quota_guard.get_cached(self.name, cache_params)

        if payload is None:
            if self.quota_guard:
                self.quota_guard.spend(self.name, cost=1)
            payload = self._http_get({**cache_params, "api_key": self.api_key})
            if self.quota_guard:
                self.quota_guard.put_cache(self.name, cache_params, payload)

        offers = parse_serpapi_response(payload, request)

        if self.fetch_booking_options and offers:
            enriched: list[RawFlightOffer] = []
            candidates_enriched = 0
            for offer in offers:
                if offer.base_fare_eur <= self.target_budget_eur and candidates_enriched < 2:
                    enriched.append(self._enrich_from_booking_options(offer))
                    candidates_enriched += 1
                else:
                    enriched.append(offer)
            return enriched

        return offers
