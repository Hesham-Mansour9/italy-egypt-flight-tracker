"""Duffel Air API v2 provider with NDC baggage allowance and ancillary fee support."""

from __future__ import annotations

from typing import Any

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from ..airports import canonical_airport
from ..models import RawFlightOffer
from ..quota_guard import QuotaGuard
from .base import FlightProvider, SearchRequest

DUFFEL_OFFER_REQUESTS_URL = "https://api.duffel.com/air/offer_requests"
DUFFEL_OFFERS_URL = "https://api.duffel.com/air/offers"


def parse_duffel_response(payload: dict[str, Any], request: SearchRequest) -> list[RawFlightOffer]:
    """Parse Duffel offer_requests JSON payload into RawFlightOffer objects."""
    data = payload.get("data") or {}
    raw_offers = data.get("offers") or []
    results: list[RawFlightOffer] = []

    for item in raw_offers:
        if item.get("total_currency", "EUR") != "EUR":
            # Only compare EUR offers directly to avoid silent FX distortion
            continue
        slices = item.get("slices") or []
        if not slices:
            continue

        outbound_slice = slices[0]
        out_segs = outbound_slice.get("segments") or []
        if not out_segs:
            continue

        first_seg = out_segs[0]
        last_seg = out_segs[-1]
        carrier = first_seg.get("marketing_carrier") or item.get("owner") or {}
        airline_code = str(carrier.get("iata_code") or "UNK").upper()
        airline_name = str(carrier.get("name") or airline_code)

        flight_numbers = [
            f"{seg.get('marketing_carrier', {}).get('iata_code', airline_code)} {seg.get('marketing_carrier_flight_number', '')}".strip()
            for seg in out_segs
        ]

        carry_on_count: int | None = None
        checked_count: int | None = None
        pax_list = first_seg.get("passengers") or []
        if pax_list:
            bags = pax_list[0].get("baggages") or []
            carry_on_count = sum(int(b.get("quantity") or 0) for b in bags if b.get("type") == "carry_on")
            checked_count = sum(int(b.get("quantity") or 0) for b in bags if b.get("type") == "checked")

        return_dep_dt: str | None = None
        return_arr_dt: str | None = None
        if len(slices) > 1 and slices[1].get("segments"):
            ret_segs = slices[1]["segments"]
            return_dep_dt = ret_segs[0].get("departing_at")
            return_arr_dt = ret_segs[-1].get("arriving_at")

        origin_code = canonical_airport(first_seg.get("origin", {}).get("iata_code", ""))
        dest_code = canonical_airport(last_seg.get("destination", {}).get("iata_code", ""))

        results.append(
            RawFlightOffer(
                provider="duffel",
                airline_code=airline_code,
                airline_name=airline_name,
                flight_numbers=flight_numbers,
                origin=origin_code,
                destination=dest_code,
                origin_name=str(first_seg.get("origin", {}).get("name") or origin_code),
                destination_name=str(last_seg.get("destination", {}).get("name") or dest_code),
                departure_dt=str(first_seg.get("departing_at") or request.outbound_date),
                arrival_dt=str(last_seg.get("arriving_at") or request.outbound_date),
                outbound_date=request.outbound_date,
                return_date=request.return_date,
                return_departure_dt=return_dep_dt,
                return_arrival_dt=return_arr_dt,
                trip_type=request.trip_type,
                stops=max(0, len(out_segs) - 1),
                duration_minutes=0,
                base_fare_eur=float(item.get("total_amount") or 0.0),
                fare_brand=outbound_slice.get("fare_brand_name"),
                included_carry_on_bags=carry_on_count,
                included_checked_bags=checked_count,
                booking_token=str(item.get("id") or ""),
            )
        )
    return results


class DuffelProvider(FlightProvider):
    """Fetches NDC/airline flight offers and optional baggage ancillaries via Duffel API."""

    name = "duffel"

    def __init__(
        self,
        access_token: str,
        quota_guard: QuotaGuard | None = None,
        fetch_ancillaries: bool = False,
    ) -> None:
        self.access_token = access_token.strip()
        self.quota_guard = quota_guard
        self.fetch_ancillaries = fetch_ancillaries

    def is_configured(self) -> bool:
        return bool(self.access_token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.access_token}",
            "Duffel-Version": "v2",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.TransportError)),
        reraise=True,
    )
    def _post_offer_request(self, body: dict[str, Any]) -> dict[str, Any]:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                DUFFEL_OFFER_REQUESTS_URL,
                params={"return_offers": "true", "supplier_timeout": "10000"},
                headers=self._headers(),
                json=body,
            )
            resp.raise_for_status()
            return resp.json()

    def search_flights(self, request: SearchRequest) -> list[RawFlightOffer]:
        if not self.is_configured():
            return []

        all_offers: list[RawFlightOffer] = []
        for origin in request.origins:
            for dest in request.destinations:
                slices: list[dict[str, str]] = [
                    {"origin": origin, "destination": dest, "departure_date": request.outbound_date}
                ]
                if request.trip_type == "round_trip" and request.return_date:
                    slices.append(
                        {"origin": dest, "destination": origin, "departure_date": request.return_date}
                    )
                body = {
                    "data": {
                        "slices": slices,
                        "passengers": [{"type": "adult"} for _ in range(request.adults)],
                        "cabin_class": "economy",
                        "max_connections": request.max_stops,
                    }
                }
                cache_params = {"slices": slices, "adults": request.adults, "max_stops": request.max_stops}
                payload = self.quota_guard.get_cached(self.name, cache_params) if self.quota_guard else None
                if payload is None:
                    if self.quota_guard:
                        self.quota_guard.spend(self.name, cost=1)
                    payload = self._post_offer_request(body)
                    if self.quota_guard:
                        self.quota_guard.put_cache(self.name, cache_params, payload)
                all_offers.extend(parse_duffel_response(payload, request))
        return all_offers
