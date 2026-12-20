"""Tests for SerpApi/Duffel payload parsing and Alexandria HBE<->ALY normalization."""

from types import SimpleNamespace

from flight_tracker.airports import canonical_airport, normalize_airport_for_provider
from flight_tracker.providers.base import SearchRequest
from flight_tracker.providers.direct_gf_provider import (
    DirectGoogleFlightsProvider,
    _build_multi_airport_tfs,
    _build_multi_origin_tfs,
    parse_fast_flights_results,
    parse_google_flights_html,
)
from flight_tracker.providers.kiwi_provider import parse_kiwi_response
from flight_tracker.providers.duffel_provider import parse_duffel_response
from flight_tracker.providers.serpapi_provider import parse_serpapi_response


def test_alexandria_hbe_aly_normalization() -> None:
    assert canonical_airport("HBE") == "ALY"
    assert canonical_airport("hbe") == "ALY"
    assert normalize_airport_for_provider("HBE", "serpapi") == "ALY"
    assert normalize_airport_for_provider("HBE", "google_flights_direct") == "ALY"


def test_parse_serpapi_multi_airport_response() -> None:
    req = SearchRequest(
        origins=["BGY", "MXP"],
        destinations=["SPX", "ALY", "CAI"],
        outbound_date="2027-04-15",
    )
    payload = {
        "search_metadata": {"google_flights_url": "https://www.google.com/travel/flights?hl=en"},
        "best_flights": [
            {
                "flights": [
                    {
                        "departure_airport": {"id": "BGY", "name": "Milan Bergamo", "time": "2027-04-15 06:25"},
                        "arrival_airport": {"id": "SPX", "name": "Sphinx Intl", "time": "2027-04-15 11:15"},
                        "airline": "Wizz Air Malta",
                        "flight_number": "W4 6311",
                    }
                ],
                "total_duration": 230,
                "price": 39,
                "extensions": ["Carry-on bag for a fee", "Checked bag for a fee"],
                "booking_token": "tok_w4",
            }
        ],
        "other_flights": [
            {
                "flights": [
                    {
                        "departure_airport": {"id": "MXP", "name": "Milan Malpensa", "time": "2027-04-15 14:00"},
                        "arrival_airport": {"id": "HBE", "name": "Alexandria", "time": "2027-04-15 18:30"},
                        "airline": "Air Arabia Egypt",
                        "flight_number": "E5 712",
                    }
                ],
                "total_duration": 210,
                "price": 82,
                "extensions": ["Carry-on bag included"],
            }
        ],
    }

    offers = parse_serpapi_response(payload, req)
    assert len(offers) == 2
    assert offers[0].airline_code == "W4"
    assert offers[0].included_carry_on_bags == 0
    assert offers[0].included_checked_bags == 0
    assert offers[0].booking_token == "tok_w4"
    assert offers[1].destination == "ALY"  # HBE auto-normalized to ALY
    assert offers[1].included_carry_on_bags == 1


def test_parse_duffel_response() -> None:
    req = SearchRequest(origins=["FCO"], destinations=["CAI"], outbound_date="2027-04-15")
    payload = {
        "data": {
            "offers": [
                {
                    "id": "off_123",
                    "total_amount": "189.50",
                    "total_currency": "EUR",
                    "slices": [
                        {
                            "fare_brand_name": "Economy Classic",
                            "segments": [
                                {
                                    "origin": {"iata_code": "FCO", "name": "Rome Fiumicino"},
                                    "destination": {"iata_code": "CAI", "name": "Cairo Intl"},
                                    "departing_at": "2027-04-15T12:30:00",
                                    "arriving_at": "2027-04-15T16:55:00",
                                    "marketing_carrier": {"iata_code": "AZ", "name": "ITA Airways"},
                                    "marketing_carrier_flight_number": "896",
                                    "passengers": [
                                        {
                                            "baggages": [
                                                {"type": "carry_on", "quantity": 1},
                                                {"type": "checked", "quantity": 1},
                                            ]
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    }

    offers = parse_duffel_response(payload, req)
    assert len(offers) == 1
    assert offers[0].airline_code == "AZ"
    assert offers[0].fare_brand == "Economy Classic"
    assert offers[0].included_carry_on_bags == 1
    assert offers[0].included_checked_bags == 1
    assert offers[0].base_fare_eur == 189.50


def test_parse_fast_flights_v3_results() -> None:
    req = SearchRequest(origins=["BGY"], destinations=["SPX"], outbound_date="2027-04-15")
    mock_result = [
        SimpleNamespace(
            type="W4",
            price=41,
            airlines=["Wizz Air"],
            flights=[
                SimpleNamespace(
                    from_airport=SimpleNamespace(code="BGY", name="Milan Bergamo"),
                    to_airport=SimpleNamespace(code="SPX", name="Sphinx Intl"),
                    departure=SimpleNamespace(date=(2027, 4, 15), time=(6, 25)),
                    arrival=SimpleNamespace(date=(2027, 4, 15), time=(11, 15)),
                    duration=230,
                )
            ],
        )
    ]
    offers = parse_fast_flights_results(mock_result, "BGY", "SPX", req)
    assert len(offers) == 1
    assert offers[0].airline_code == "W4"
    assert offers[0].departure_dt == "2027-04-15 06:25"
    assert offers[0].base_fare_eur == 41.0


def test_build_multi_origin_tfs_one_way_and_round_trip() -> None:
    import base64
    from fast_flights.pb import flights_pb2

    ow_req = SearchRequest(origins=["MXP", "BGY", "FCO"], destinations=["CAI"], outbound_date="2027-01-22")
    ow_tfs = _build_multi_origin_tfs(["MXP", "BGY", "FCO"], "CAI", ow_req)
    info = flights_pb2.Info()
    info.ParseFromString(base64.b64decode(ow_tfs))
    assert len(info.data) == 1
    assert info.data[0].date == "2027-01-22"
    assert not info.HasField("max_price")

    rt_req = SearchRequest(
        origins=["MXP", "BGY"],
        destinations=["SPX"],
        outbound_date="2027-01-22",
        return_date="2027-01-29",
        trip_type="round_trip",
    )
    rt_tfs = _build_multi_origin_tfs(["MXP", "BGY"], "SPX", rt_req)
    rt_info = flights_pb2.Info()
    rt_info.ParseFromString(base64.b64decode(rt_tfs))
    assert len(rt_info.data) == 2
    assert rt_info.data[0].date == "2027-01-22"
    assert rt_info.data[1].date == "2027-01-29"
    assert not rt_info.HasField("max_price")


def test_build_multi_airport_tfs_and_batch_planning() -> None:
    import base64
    from fast_flights.pb import flights_pb2

    req = SearchRequest(
        origins=["ALY", "SSH", "HRG"],
        destinations=["MXP", "BGY", "LIN"],
        outbound_date="2027-01-22",
    )
    tfs = _build_multi_airport_tfs(["ALY", "SSH", "HRG"], ["MXP", "BGY", "LIN"], req)
    info = flights_pb2.Info()
    info.ParseFromString(base64.b64decode(tfs))
    assert len(info.data) == 1
    assert info.data[0].date == "2027-01-22"

    provider = DirectGoogleFlightsProvider()
    out_req = SearchRequest(origins=["MXP", "BGY", "LIN"], destinations=["CAI"], outbound_date="2027-01-22")
    out_batches = provider._plan_search_batches(["MXP", "BGY", "LIN"], ["CAI"], out_req)
    assert out_batches == [
        (["BGY"], ["CAI"], False),
        (["MXP", "LIN"], ["CAI"], False),
    ]

    ret_req = SearchRequest(
        origins=["CAI", "SPX", "ALY", "SSH", "HRG"],
        destinations=["MXP", "BGY", "LIN"],
        outbound_date="2027-01-24",
    )
    ret_batches = provider._plan_search_batches(["CAI", "SPX", "ALY", "SSH", "HRG"], ["MXP", "BGY", "LIN"], ret_req)
    assert ret_batches == [
        (["CAI"], ["MXP", "BGY", "LIN"], True),
        (["SPX"], ["MXP", "BGY", "LIN"], True),
        (["ALY", "SSH", "HRG"], ["MXP", "BGY", "LIN"], True),
    ]


def test_parse_google_flights_html_handles_best_flights_and_unpriced_itineraries() -> None:
    import json

    def _itinerary(orig: str, dest: str, carrier_code: str, carrier_name: str, fare_entry, include_extras: bool = True):
        seg = [None] * 22
        seg[3], seg[4], seg[5], seg[6] = orig, f"{orig} Airport", f"{dest} Airport", dest
        seg[8], seg[10] = [15, 50], [20, 35]
        seg[11], seg[17] = 225, "A320"
        seg[20] = [2027, 1, 19]
        seg[21] = [2027, 1, 19]
        flight = [carrier_code, [carrier_name], [seg]]
        if include_extras:
            flight.extend([None] * 19 + [None])  # flight[22] = None (missing carbon emissions!)
        return [flight, fare_entry]

    payload = [None] * 8
    # payload[2] = Best Flights (ignored by PyPI fast-flights 3.1.0!)
    payload[2] = [[_itinerary("BGY", "CAI", "NP", "Nile Air", [[None, 127]], include_extras=False)]]
    # payload[3] = Other Flights with unpriced itineraries mixed in (crashed PyPI fast-flights 3.1.0!)
    payload[3] = [[
        _itinerary("MXP", "CAI", "MS", "EgyptAir", None),
        _itinerary("MXP", "CAI", "AZ", "ITA Airways", [[]]),
        _itinerary("MXP", "CAI", "SM", "Air Cairo", [[None, 165]], include_extras=True),
    ]]

    html = f"<html><body><script>AF_initDataCallback({{key: 'ds:1', data:{json.dumps(payload)}, sideChannel: {{}}}});</script></body></html>"
    parsed_items = parse_google_flights_html(html)
    assert len(parsed_items) == 2
    assert [x.price for x in parsed_items] == [127, 165]

    req = SearchRequest(origins=["MXP", "BGY", "LIN"], destinations=["CAI"], outbound_date="2027-01-19")
    offers = parse_fast_flights_results(parsed_items, "BGY", "CAI", req)
    assert len(offers) == 2
    assert offers[0].airline_code == "NP" and offers[0].origin == "BGY" and offers[0].base_fare_eur == 127.0
    assert offers[1].airline_code == "SM" and offers[1].origin == "MXP" and offers[1].base_fare_eur == 165.0


def test_parse_kiwi_graphql_response() -> None:
    req = SearchRequest(
        origins=["MXP", "BGY", "LIN"],
        destinations=["CAI"],
        outbound_date="2027-01-19",
        max_stops=1,
    )
    payload = {
        "data": {
            "onewayItineraries": {
                "itineraries": [
                    {
                        "priceEur": {"amount": "87"},
                        "duration": 13500,
                        "bookingOptions": {
                            "edges": [
                                {"node": {"bookingUrl": "/en/booking/?direct=true&currency=eur"}}
                            ]
                        },
                        "sector": {
                            "sectorSegments": [
                                {
                                    "segment": {
                                        "code": "402",
                                        "duration": 13500,
                                        "source": {
                                            "localTime": "2027-01-19T18:30:00",
                                            "station": {"code": "MXP", "name": "Milan Malpensa"},
                                        },
                                        "destination": {
                                            "localTime": "2027-01-19T23:15:00",
                                            "station": {"code": "CAI", "name": "Cairo Intl"},
                                        },
                                        "carrier": {"code": "SM", "name": "Air Cairo"},
                                    }
                                }
                            ]
                        },
                    }
                ]
            }
        }
    }
    offers = parse_kiwi_response(payload, req)
    assert len(offers) == 1
    assert offers[0].provider == "kiwi_graphql"
    assert offers[0].airline_code == "SM"
    assert offers[0].origin == "MXP"
    assert offers[0].destination == "CAI"
    assert offers[0].departure_dt == "2027-01-19 18:30"
    assert offers[0].arrival_dt == "2027-01-19 23:15"
    assert offers[0].duration_minutes == 225
    assert offers[0].base_fare_eur == 87.0
    assert offers[0].booking_url.startswith("https://www.kiwi.com/en/booking/")
