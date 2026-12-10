"""Alert message formatters for Telegram HTML, Email HTML, and plain text."""

from __future__ import annotations

import html

from ..airports import airport_display_name
from ..models import DealAlert, NormalizedFlightOffer


def _trigger_badge(alert: DealAlert) -> str:
    parts: list[str] = []
    if "below_target_budget" in alert.trigger_reasons:
        parts.append("Below Target Budget")
    if "beats_previous_lowest" in alert.trigger_reasons and alert.price_drop_eur is not None:
        parts.append(f"Dropped €{alert.price_drop_eur:.2f} vs Previous Low")
    return " | ".join(parts) or "Price Deal"


def _format_schedule(departure_dt: str, arrival_dt: str, fallback_date: str) -> tuple[str, str]:
    """Split departure/arrival timestamps into clean (date_str, time_range_str)."""
    dep_parts = departure_dt.strip().split()
    arr_parts = arrival_dt.strip().split()

    dep_date = dep_parts[0] if dep_parts else fallback_date
    dep_time = dep_parts[1] if len(dep_parts) > 1 else ""
    arr_date = arr_parts[0] if arr_parts else dep_date
    arr_time = arr_parts[1] if len(arr_parts) > 1 else ""

    if dep_time and arr_time:
        next_day = " (+1d)" if arr_date and dep_date and arr_date != dep_date else ""
        return dep_date, f"{dep_time} → {arr_time}{next_day}"
    if dep_time:
        return dep_date, dep_time
    return dep_date, "See link for times"


def _flight_meta(item: NormalizedFlightOffer) -> str:
    o = item.offer
    stops_str = "Direct" if o.stops == 0 else f"{o.stops} stop(s)"
    dur_str = f"{o.duration_minutes // 60}h {o.duration_minutes % 60:02d}m" if o.duration_minutes else ""
    return f"{stops_str}, {dur_str}" if dur_str else stops_str


def _savings_lines(alert: DealAlert) -> list[str]:
    lines: list[str] = []
    if alert.next_cheapest_airline_offer and alert.savings_vs_next_airline_eur is not None:
        nxt = alert.next_cheapest_airline_offer
        ret_suffix = f" + {nxt.return_leg.offer.origin} → {nxt.return_leg.offer.destination}" if nxt.return_leg else ""
        lines.append(
            f"€{alert.savings_vs_next_airline_eur:.2f} cheaper than "
            f"{nxt.canonical_airline_name} ({nxt.offer.origin} → {nxt.offer.destination}{ret_suffix}, €{nxt.true_total_eur:.2f})"
        )
    if (
        alert.cheapest_full_service_offer
        and alert.savings_vs_full_service_eur is not None
        and (
            not alert.next_cheapest_airline_offer
            or alert.cheapest_full_service_offer.canonical_airline_code
            != alert.next_cheapest_airline_offer.canonical_airline_code
        )
    ):
        fs = alert.cheapest_full_service_offer
        lines.append(
            f"€{alert.savings_vs_full_service_eur:.2f} cheaper than full-service "
            f"{fs.canonical_airline_name} ({fs.offer.origin} → {fs.offer.destination}, €{fs.true_total_eur:.2f})"
        )
    return lines


def _format_combo_telegram_html(alert: DealAlert) -> str:
    w = alert.winner
    o = w.offer
    b = w.breakdown
    stay_label = f" ({w.stay_days} Day Stay)" if w.stay_days else ""
    strategy_label = (
        "2 Separate One-Way Tickets"
        if w.booking_strategy == "two_one_ways"
        else "Same-Airline Round-Trip"
    )

    out_date, out_time = _format_schedule(o.departure_dt, o.arrival_dt, o.outbound_date)
    out_meta = _flight_meta(w)
    out_airline = w.canonical_airline_name if w.return_leg is None else o.airline_name
    out_flights = ", ".join(o.flight_numbers) if o.flight_numbers else o.airline_code

    lines = [
        f"<b>MILAN ↔ EGYPT TRIP DEAL{html.escape(stay_label)}</b>",
        f"<i>{html.escape(_trigger_badge(alert))} | {html.escape(strategy_label)}</i>",
        "",
        "",
    ]

    if w.return_leg is not None:
        ret = w.return_leg
        ro = ret.offer
        rb = ret.breakdown
        out_base = round(b.base_fare_eur - rb.base_fare_eur, 2)
        out_sub = round(out_base + b.carry_on_fee_eur + b.checked_bag_fee_eur, 2)
        ret_flights = ", ".join(ro.flight_numbers) if ro.flight_numbers else ret.canonical_airline_code
        ret_date, ret_time = _format_schedule(ro.departure_dt, ro.arrival_dt, ro.outbound_date)

        carry_str = "€0.00 (Included)" if b.carry_on_fee_eur == 0 else f"€{b.carry_on_fee_eur:.2f}"
        checked_str = "€0.00 (Included)" if b.checked_bag_fee_eur == 0 else f"€{b.checked_bag_fee_eur:.2f}"

        lines.extend(
            [
                "<b>1. Outbound (With Carry-on + Checked Bag)</b>",
                f"Airline: {html.escape(out_airline)} ({html.escape(out_flights)})",
                f"Route: {html.escape(o.origin)} ({html.escape(airport_display_name(o.origin))}) → {html.escape(o.destination)} ({html.escape(airport_display_name(o.destination))})",
                f"Date: {html.escape(out_date)}  |  {html.escape(out_time)} ({html.escape(out_meta)})",
                f"Base €{out_base:.2f} + Carry-on {carry_str} + Checked {checked_str} = €{out_sub:.2f}",
                "",
                "",
                "<b>2. Return (No Extra Baggage)</b>",
                f"Airline: {html.escape(ret.canonical_airline_name)} ({html.escape(ret_flights)})",
                f"Route: {html.escape(ro.origin)} ({html.escape(airport_display_name(ro.origin))}) → {html.escape(ro.destination)} ({html.escape(airport_display_name(ro.destination))})",
                f"Date: {html.escape(ret_date)}  |  {html.escape(ret_time)} ({html.escape(_flight_meta(ret))})",
                f"Base €{rb.base_fare_eur:.2f} + Extra Bags €0.00 = €{rb.true_total_eur:.2f}",
                "",
                "",
                f"<b>Combined True Total: €{b.true_total_eur:.2f}</b>",
            ]
        )
    else:
        carry_str = "€0.00 (Included)" if b.carry_on_fee_eur == 0 else f"€{b.carry_on_fee_eur:.2f}"
        checked_str = "€0.00 (Included)" if b.checked_bag_fee_eur == 0 else f"€{b.checked_bag_fee_eur:.2f}"
        ret_date, ret_time = _format_schedule(
            o.return_departure_dt or o.return_date or "",
            o.return_arrival_dt or o.return_date or "",
            o.return_date or "",
        )
        lines.extend(
            [
                "<b>1. Outbound (With Carry-on + Checked Bag)</b>",
                f"Airline: {html.escape(w.canonical_airline_name)} ({html.escape(out_flights)})",
                f"Route: {html.escape(o.origin)} ({html.escape(airport_display_name(o.origin))}) → {html.escape(o.destination)} ({html.escape(airport_display_name(o.destination))})",
                f"Date: {html.escape(out_date)}  |  {html.escape(out_time)} ({html.escape(out_meta)})",
                "",
                "<b>2. Return (No Extra Baggage)</b>",
                f"Route: {html.escape(o.destination)} → {html.escape(o.origin)}",
                f"Date: {html.escape(ret_date)}  |  {html.escape(ret_time)}",
                "",
                "",
                "<b>Price Breakdown</b>",
                f"Round-Trip Base Fare: €{b.base_fare_eur:.2f}",
                f"Outbound Carry-on: {carry_str}",
                f"Outbound Checked Bag: {checked_str}",
                "Return Extra Bags: €0.00",
                "",
                f"<b>Combined True Total: €{b.true_total_eur:.2f}</b>",
            ]
        )

    savings = _savings_lines(alert)
    if savings:
        lines.extend(["", "", "<b>Savings</b>"])
        for s in savings:
            lines.append(html.escape(s))

    if w.shorter_stay_alternative:
        lines.extend(["", "", "<b>Shorter Stay Option</b>", html.escape(w.shorter_stay_alternative)])

    if b.warnings:
        lines.extend(["", "", "<b>Baggage Note</b>"])
        for warn in b.warnings:
            lines.append(html.escape(warn))

    if w.return_leg is not None:
        lines.extend(
            [
                "",
                "",
                f"<a href=\"{html.escape(o.booking_url, quote=True)}\">Outbound Flight</a>  |  "
                f"<a href=\"{html.escape(w.return_leg.offer.booking_url, quote=True)}\">Return Flight</a>",
            ]
        )
    else:
        lines.extend(["", "", f"<a href=\"{html.escape(o.booking_url, quote=True)}\">View Round-Trip Deal</a>"])

    return "\n".join(lines)


def format_telegram_html(alert: DealAlert) -> str:
    """Render clean, emoji-free, generously spaced Telegram HTML flight deal alert."""
    w = alert.winner
    if w.return_leg is not None or w.booking_strategy == "round_trip_same_airline":
        return _format_combo_telegram_html(alert)

    o = w.offer
    b = w.breakdown
    flights_str = ", ".join(o.flight_numbers) if o.flight_numbers else w.canonical_airline_code
    origin_desc = f"{o.origin} ({airport_display_name(o.origin)})"
    dest_desc = f"{o.destination} ({airport_display_name(o.destination)})"
    flight_meta = _flight_meta(w)

    travel_date, travel_time = _format_schedule(o.departure_dt, o.arrival_dt, o.outbound_date)
    carry_line = "Carry-on: €0.00 (Included)" if b.carry_on_fee_eur == 0 else f"Carry-on: €{b.carry_on_fee_eur:.2f}"
    checked_line = "Checked Bag: €0.00 (Included)" if b.checked_bag_fee_eur == 0 else f"Checked Bag: €{b.checked_bag_fee_eur:.2f}"

    lines = [
        "<b>MILAN → EGYPT FLIGHT DEAL</b>",
        f"<i>{html.escape(_trigger_badge(alert))}</i>",
        "",
        "",
        f"<b>Airline:</b> {html.escape(w.canonical_airline_name)} ({html.escape(flights_str)})",
        f"<b>Route:</b> {html.escape(origin_desc)} → {html.escape(dest_desc)}",
        "",
        f"<b>Date:</b> {html.escape(travel_date)}",
        f"<b>Time:</b> {html.escape(travel_time)}  |  {html.escape(flight_meta)}",
    ]

    if o.trip_type == "round_trip" and o.return_date:
        ret_date, ret_time = _format_schedule(
            o.return_departure_dt or o.return_date,
            o.return_arrival_dt or o.return_date,
            o.return_date,
        )
        lines.append(f"<b>Return:</b> {html.escape(ret_date)}  |  {html.escape(ret_time)}")

    lines.extend(
        [
            "",
            "",
            "<b>Price Breakdown</b>",
            f"Base Fare: €{b.base_fare_eur:.2f}",
            carry_line,
            checked_line,
            "",
            f"<b>True Total: €{b.true_total_eur:.2f}</b>",
        ]
    )

    savings = _savings_lines(alert)
    if savings:
        lines.extend(["", "", "<b>Savings</b>"])
        for s in savings:
            lines.append(html.escape(s))

    if b.warnings:
        lines.extend(["", "", "<b>Baggage Note</b>"])
        for warn in b.warnings:
            lines.append(html.escape(warn))

    lines.extend(["", "", f"<a href=\"{html.escape(o.booking_url, quote=True)}\">View Flight Deal</a>"])
    return "\n".join(lines)


def format_plain_text(alert: DealAlert) -> str:
    """Render clean, emoji-free plain-text alert for ntfy.sh, Email fallback, and logs."""
    w = alert.winner
    o = w.offer
    b = w.breakdown
    flights_str = ", ".join(o.flight_numbers) if o.flight_numbers else w.canonical_airline_code
    travel_date, travel_time = _format_schedule(o.departure_dt, o.arrival_dt, o.outbound_date)

    if w.return_leg is not None:
        ret = w.return_leg
        ro = ret.offer
        rb = ret.breakdown
        out_base = round(b.base_fare_eur - rb.base_fare_eur, 2)
        out_sub = round(out_base + b.carry_on_fee_eur + b.checked_bag_fee_eur, 2)
        ret_date, ret_time = _format_schedule(ro.departure_dt, ro.arrival_dt, ro.outbound_date)
        stay_str = f" ({w.stay_days} Day Stay)" if w.stay_days else ""

        out_flights = ", ".join(o.flight_numbers) if o.flight_numbers else o.airline_code
        lines = [
            f"MILAN <-> EGYPT TRIP DEAL{stay_str} ({_trigger_badge(alert)} | 2 One-Way Tickets)",
            "",
            "1. Outbound (With Carry-on + Checked Bag)",
            f"Airline: {o.airline_name} ({out_flights})",
            f"Route: {o.origin} -> {o.destination} | Date: {travel_date} | {travel_time}",
            f"Subtotal: EUR {out_sub:.2f} (Base EUR {out_base:.2f} + Carry-on EUR {b.carry_on_fee_eur:.2f} + Checked EUR {b.checked_bag_fee_eur:.2f})",
            "",
            "2. Return (No Extra Baggage)",
            f"Airline: {ret.canonical_airline_name}",
            f"Route: {ro.origin} -> {ro.destination} | Date: {ret_date} | {ret_time}",
            f"Subtotal: EUR {rb.true_total_eur:.2f} (Base EUR {rb.base_fare_eur:.2f} + Extra Bags EUR 0.00)",
            "",
            f"Combined True Total: EUR {b.true_total_eur:.2f}",
        ]
        savings = _savings_lines(alert)
        if savings:
            lines.extend(["", "Savings", *savings])
        if w.shorter_stay_alternative:
            lines.extend(["", "Shorter Stay Option", w.shorter_stay_alternative])
        if b.warnings:
            lines.extend(["", "Baggage Note", *b.warnings])
        lines.extend(["", f"Outbound Link: {o.booking_url}", f"Return Link: {ro.booking_url}"])
        return "\n".join(lines)

    flight_meta = _flight_meta(w)
    carry_line = "Carry-on: EUR 0.00 (Included)" if b.carry_on_fee_eur == 0 else f"Carry-on: EUR {b.carry_on_fee_eur:.2f}"
    checked_line = "Checked Bag: EUR 0.00 (Included)" if b.checked_bag_fee_eur == 0 else f"Checked Bag: EUR {b.checked_bag_fee_eur:.2f}"
    header_label = "MILAN <-> EGYPT ROUND-TRIP DEAL" if w.booking_strategy == "round_trip_same_airline" else "MILAN -> EGYPT FLIGHT DEAL"

    lines = [
        f"{header_label} ({_trigger_badge(alert)})",
        "",
        f"Airline: {w.canonical_airline_name} ({flights_str})",
        f"Route: {o.origin} ({airport_display_name(o.origin)}) -> {o.destination} ({airport_display_name(o.destination)})",
        "",
        f"Date: {travel_date}",
        f"Time: {travel_time} | {flight_meta}",
    ]
    if o.return_date:
        ret_date, ret_time = _format_schedule(
            o.return_departure_dt or o.return_date,
            o.return_arrival_dt or o.return_date,
            o.return_date,
        )
        lines.append(f"Return: {ret_date} | {ret_time}")

    lines.extend(
        [
            "",
            "Price Breakdown",
            f"Base Fare: EUR {b.base_fare_eur:.2f}",
            carry_line,
            checked_line,
            "",
            f"True Total: EUR {b.true_total_eur:.2f}",
        ]
    )

    savings = _savings_lines(alert)
    if savings:
        lines.extend(["", "Savings", *savings])
    if b.warnings:
        lines.extend(["", "Baggage Note", *b.warnings])

    lines.extend(["", f"Link: {o.booking_url}"])
    return "\n".join(lines)


def format_email_html(alert: DealAlert) -> str:
    """Render clean HTML body for SMTP fallback notifications."""
    tg_html = format_telegram_html(alert).replace("\n", "<br>\n")
    return f"<html><body style='font-family: Arial, sans-serif; line-height: 1.6;'>{tg_html}</body></html>"
