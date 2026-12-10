"""Airport registry, Alexandria HBE/ALY normalization, and booking deep links."""

from __future__ import annotations

from urllib.parse import quote_plus

from .models import RawFlightOffer

ITALIAN_ORIGINS: dict[str, str] = {
    "MXP": "Milan Malpensa",
    "BGY": "Milan Bergamo",
    "LIN": "Milan Linate",
    "FCO": "Rome Fiumicino",
    "VCE": "Venice Marco Polo",
    "NAP": "Naples Capodichino",
    "BLQ": "Bologna Guglielmo Marconi",
}

EGYPTIAN_DESTINATIONS: dict[str, str] = {
    "CAI": "Cairo Intl",
    "SPX": "Sphinx Intl (Giza/West Cairo)",
    "ALY": "Alexandria Intl (Borg El Arab)",
    "HBE": "Alexandria Borg El Arab",
}

RED_SEA_HUBS: dict[str, str] = {
    "SSH": "Sharm El Sheikh Intl",
    "HRG": "Hurghada Intl",
}

ALL_AIRPORTS: dict[str, str] = {**ITALIAN_ORIGINS, **EGYPTIAN_DESTINATIONS, **RED_SEA_HUBS}

# Borg El Arab (Alexandria) transitioned IATA code from HBE to ALY in GDS/Google Flights.
ALEXANDRIA_ALIASES = {"HBE", "ALY"}


def canonical_airport(code: str) -> str:
    """Return canonical IATA code, unifying Alexandria HBE -> ALY."""
    upper = (code or "").strip().upper()
    if upper == "HBE":
        return "ALY"
    return upper


def normalize_airport_for_provider(code: str, provider: str) -> str:
    """Map airport codes to what a specific provider expects."""
    upper = (code or "").strip().upper()
    if provider in {"serpapi", "google_flights_direct", "google_flights"} and upper == "HBE":
        return "ALY"
    return upper


def airport_display_name(code: str) -> str:
    """Return human-readable airport name."""
    upper = (code or "").strip().upper()
    return ALL_AIRPORTS.get(upper, upper)


def build_direct_booking_url(offer: RawFlightOffer) -> str:
    """Return direct airline/aggregator booking URL or pre-filled Google Flights search URL."""
    if offer.booking_url and offer.booking_url.startswith("http"):
        return offer.booking_url

    origin = normalize_airport_for_provider(offer.origin, "google_flights")
    dest = normalize_airport_for_provider(offer.destination, "google_flights")
    if offer.trip_type == "round_trip" and offer.return_date:
        query = f"Flights to {dest} from {origin} on {offer.outbound_date} through {offer.return_date}"
    else:
        query = f"Flights to {dest} from {origin} on {offer.outbound_date} oneway"
    return f"https://www.google.com/travel/flights?q={quote_plus(query)}&curr=EUR"
