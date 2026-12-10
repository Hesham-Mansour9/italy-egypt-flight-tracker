"""Alert message formatters for Telegram HTML, Email HTML, and plain text."""

from __future__ import annotations

import html

from ..airports import airport_display_name
from ..models import DealAlert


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


def _savings_lines(alert: DealAlert) -> list[str]:
    lines: list[str] = []
    if alert.next_cheapest_airline_offer and alert.savings_vs_next_airline_eur is not None:
        nxt = alert.next_cheapest_airline_offer
        lines.append(
            f"€{alert.savings_vs_next_airline_eur:.2f} cheaper than "
            f"{nxt.canonical_airline_name} ({nxt.offer.origin} → {nxt.offer.destination}, €{nxt.true_total_eur:.2f})"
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


def format_telegram_html(alert: DealAlert) -> str:
    """Render clean, emoji-free, generously spaced Telegram HTML flight deal alert."""
    w = alert.winner
    o = w.offer
    b = w.breakdown

    flights_str = ", ".join(o.flight_numbers) if o.flight_numbers else w.canonical_airline_code
    origin_desc = f"{o.origin} ({airport_display_name(o.origin)})"
    dest_desc = f"{o.destination} ({airport_display_name(o.destination)})"
    stops_str = "Direct" if o.stops == 0 else f"{o.stops} stop(s)"
    dur_str = f"{o.duration_minutes // 60}h {o.duration_minutes % 60:02d}m" if o.duration_minutes else ""
    flight_meta = f"{stops_str}, {dur_str}" if dur_str else stops_str

    travel_date, travel_time = _format_schedule(o.departure_dt, o.arrival_dt, o.outbound_date)
    carry_label = "Included" if b.carry_on_fee_eur == 0 else f"€{b.carry_on_fee_eur:.2f}"
    if b.carry_on_fee_eur == 0:
        carry_line = "Carry-on: €0.00 (Included)"
    else:
        carry_line = f"Carry-on: {carry_label}"

    if b.checked_bag_fee_eur == 0:
        checked_line = "Checked Bag: €0.00 (Included)"
    else:
        checked_line = f"Checked Bag: €{b.checked_bag_fee_eur:.2f}"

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
    stops_str = "Direct" if o.stops == 0 else f"{o.stops} stop(s)"
    dur_str = f"{o.duration_minutes // 60}h {o.duration_minutes % 60:02d}m" if o.duration_minutes else ""
    flight_meta = f"{stops_str}, {dur_str}" if dur_str else stops_str
    travel_date, travel_time = _format_schedule(o.departure_dt, o.arrival_dt, o.outbound_date)

    carry_line = "Carry-on: EUR 0.00 (Included)" if b.carry_on_fee_eur == 0 else f"Carry-on: EUR {b.carry_on_fee_eur:.2f}"
    checked_line = "Checked Bag: EUR 0.00 (Included)" if b.checked_bag_fee_eur == 0 else f"Checked Bag: EUR {b.checked_bag_fee_eur:.2f}"

    lines = [
        f"MILAN -> EGYPT FLIGHT DEAL ({_trigger_badge(alert)})",
        "",
        f"Airline: {w.canonical_airline_name} ({flights_str})",
        f"Route: {o.origin} ({airport_display_name(o.origin)}) -> {o.destination} ({airport_display_name(o.destination)})",
        "",
        f"Date: {travel_date}",
        f"Time: {travel_time} | {flight_meta}",
    ]
    if o.trip_type == "round_trip" and o.return_date:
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
        lines.extend(["", "Savings"])
        lines.extend(savings)

    if b.warnings:
        lines.extend(["", "Baggage Note"])
        lines.extend(b.warnings)

    lines.extend(["", f"Link: {o.booking_url}"])
    return "\n".join(lines)


def format_email_html(alert: DealAlert) -> str:
    """Render clean HTML body for SMTP fallback notifications."""
    tg_html = format_telegram_html(alert).replace("\n", "<br>\n")
    return f"<html><body style='font-family: Arial, sans-serif; line-height: 1.6;'>{tg_html}</body></html>"
