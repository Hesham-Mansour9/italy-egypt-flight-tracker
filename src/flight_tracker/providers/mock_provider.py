"""Deterministic mock flight provider for local testing and CI verification."""

from __future__ import annotations

from ..airports import canonical_airport
from ..models import RawFlightOffer
from .base import FlightProvider, SearchRequest


class MockProvider(FlightProvider):
    """Produces realistic Italy -> Egypt fares across all 8 target carriers."""

    name = "mock"

    def __init__(self, price_delta_eur: float = 0.0, wizz_delta_eur: float = 0.0) -> None:
        self.price_delta_eur = price_delta_eur
        self.wizz_delta_eur = wizz_delta_eur

    def is_configured(self) -> bool:
        return True

    def search_flights(self, request: SearchRequest) -> list[RawFlightOffer]:
        d = request.outbound_date
        ret = request.return_date
        mult = 1.9 if request.trip_type == "round_trip" else 1.0

        catalog = [
            RawFlightOffer(
                provider="mock",
                airline_code="W4",
                airline_name="Wizz Air Malta",
                flight_numbers=["W4 6311"],
                origin="BGY",
                destination="SPX",
                origin_name="Milan Bergamo",
                destination_name="Sphinx Intl",
                departure_dt=f"{d} 06:25",
                arrival_dt=f"{d} 11:15",
                outbound_date=d,
                return_date=ret,
                return_departure_dt=f"{ret} 12:00" if ret else None,
                return_arrival_dt=f"{ret} 15:10" if ret else None,
                trip_type=request.trip_type,
                stops=0,
                duration_minutes=230,
                base_fare_eur=round(max(19.0, 38.99 * mult + self.price_delta_eur + self.wizz_delta_eur), 2),
                included_carry_on_bags=0,
                included_checked_bags=0,
                booking_url=f"https://wizzair.com/en-gb#/booking/select-flight/BGY/SPX/{d}",
            ),
            RawFlightOffer(
                provider="mock",
                airline_code="U2",
                airline_name="easyJet",
                flight_numbers=["U2 3961"],
                origin="MXP",
                destination="SPX",
                origin_name="Milan Malpensa",
                destination_name="Sphinx Intl",
                departure_dt=f"{d} 07:10",
                arrival_dt=f"{d} 12:05",
                outbound_date=d,
                return_date=ret,
                return_departure_dt=f"{ret} 12:50" if ret else None,
                return_arrival_dt=f"{ret} 16:00" if ret else None,
                trip_type=request.trip_type,
                stops=0,
                duration_minutes=235,
                base_fare_eur=round(max(22.0, 52.00 * mult + self.price_delta_eur), 2),
                included_carry_on_bags=0,
                included_checked_bags=0,
            ),
            RawFlightOffer(
                provider="mock",
                airline_code="E5",
                airline_name="Air Arabia Egypt",
                flight_numbers=["E5 712"],
                origin="BGY",
                destination="ALY",
                origin_name="Milan Bergamo",
                destination_name="Alexandria Intl",
                departure_dt=f"{d} 13:45",
                arrival_dt=f"{d} 18:20",
                outbound_date=d,
                return_date=ret,
                trip_type=request.trip_type,
                stops=0,
                duration_minutes=215,
                base_fare_eur=round(max(30.0, 79.00 * mult + self.price_delta_eur), 2),
                included_carry_on_bags=1,
                included_checked_bags=0,
            ),
            RawFlightOffer(
                provider="mock",
                airline_code="NO",
                airline_name="Neos",
                flight_numbers=["NO 412"],
                origin="MXP",
                destination="SSH",
                origin_name="Milan Malpensa",
                destination_name="Sharm El Sheikh Intl",
                departure_dt=f"{d} 08:30",
                arrival_dt=f"{d} 13:40",
                outbound_date=d,
                return_date=ret,
                trip_type=request.trip_type,
                stops=0,
                duration_minutes=250,
                base_fare_eur=round(max(40.0, 99.00 * mult + self.price_delta_eur), 2),
                fare_brand="Promo",
                included_carry_on_bags=1,
                included_checked_bags=0,
            ),
            RawFlightOffer(
                provider="mock",
                airline_code="AZ",
                airline_name="ITA Airways",
                flight_numbers=["AZ 896"],
                origin="FCO",
                destination="CAI",
                origin_name="Rome Fiumicino",
                destination_name="Cairo Intl",
                departure_dt=f"{d} 12:30",
                arrival_dt=f"{d} 16:55",
                outbound_date=d,
                return_date=ret,
                trip_type=request.trip_type,
                stops=0,
                duration_minutes=205,
                base_fare_eur=round(max(50.0, 129.00 * mult + self.price_delta_eur), 2),
                fare_brand="Economy Light",
                included_carry_on_bags=1,
                included_checked_bags=0,
            ),
            RawFlightOffer(
                provider="mock",
                airline_code="SM",
                airline_name="Air Cairo",
                flight_numbers=["SM 402"],
                origin="MXP",
                destination="CAI",
                origin_name="Milan Malpensa",
                destination_name="Cairo Intl",
                departure_dt=f"{d} 14:20",
                arrival_dt=f"{d} 19:10",
                outbound_date=d,
                return_date=ret,
                trip_type=request.trip_type,
                stops=0,
                duration_minutes=230,
                base_fare_eur=round(max(50.0, 142.00 * mult + self.price_delta_eur), 2),
                fare_brand="Standard",
                included_carry_on_bags=1,
                included_checked_bags=1,
                included_checked_weight_kg=23,
            ),
            RawFlightOffer(
                provider="mock",
                airline_code="NP",
                airline_name="Nile Air",
                flight_numbers=["NP 124"],
                origin="BGY",
                destination="CAI",
                origin_name="Milan Bergamo",
                destination_name="Cairo Intl",
                departure_dt=f"{d} 15:50",
                arrival_dt=f"{d} 20:35",
                outbound_date=d,
                return_date=ret,
                trip_type=request.trip_type,
                stops=0,
                duration_minutes=225,
                base_fare_eur=round(max(55.0, 154.00 * mult + self.price_delta_eur), 2),
                included_carry_on_bags=1,
                included_checked_bags=1,
                included_checked_weight_kg=30,
            ),
            RawFlightOffer(
                provider="mock",
                airline_code="MS",
                airline_name="EgyptAir",
                flight_numbers=["MS 704"],
                origin="MXP",
                destination="CAI",
                origin_name="Milan Malpensa",
                destination_name="Cairo Intl",
                departure_dt=f"{d} 14:00",
                arrival_dt=f"{d} 18:50",
                outbound_date=d,
                return_date=ret,
                return_departure_dt=f"{ret} 09:40" if ret else None,
                return_arrival_dt=f"{ret} 12:55" if ret else None,
                trip_type=request.trip_type,
                stops=0,
                duration_minutes=230,
                base_fare_eur=round(max(60.0, 168.00 * mult + self.price_delta_eur), 2),
                included_carry_on_bags=1,
                included_checked_bags=1,
                included_checked_weight_kg=23,
                booking_url=f"https://www.egyptair.com/en/Pages/HomePage.aspx",
            ),
        ]

        allowed_origins = {canonical_airport(o) for o in request.origins}
        allowed_dests = {canonical_airport(d) for d in request.destinations}
        return [
            item
            for item in catalog
            if item.origin in allowed_origins and item.destination in allowed_dests
        ]
