"""Abstract base class and search request schema for flight data providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from ..models import RawFlightOffer, TripType


@dataclass(frozen=True)
class SearchRequest:
    """Normalized flight search query passed to providers."""

    origins: list[str]
    destinations: list[str]
    outbound_date: str
    return_date: str | None = None
    trip_type: TripType = "one_way"
    currency: str = "EUR"
    max_stops: int = 1
    adults: int = 1


class FlightProvider(ABC):
    """Interface implemented by all flight data providers."""

    name: str

    @abstractmethod
    def is_configured(self) -> bool:
        """Return True if required credentials/dependencies are ready."""

    @abstractmethod
    def search_flights(self, request: SearchRequest) -> list[RawFlightOffer]:
        """Query the provider and return normalized RawFlightOffer items."""
