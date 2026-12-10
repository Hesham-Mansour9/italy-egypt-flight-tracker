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
    return " • ".join(parts) or "Price Deal"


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
    """Render Telegram HTML deal alert with exact True Total Price breakdown and warnings."""
    w = alert.winner
    o = w.offer
    b = w.breakdown
    flights_str = ", ".join(o.flight_numbers) if o.flight_numbers else w.canonical_airline_code
    origin_desc = f"{o.origin} ({airport_display_name(o.origin)})"
    dest_desc = f"{o.destination} ({airport_display_name(o.destination)})"
    stops_str = "Direct" if o.stops == 0 else f"{o.stops} stop(s)"
    dur_str = f"{o.duration_minutes // 60}h {o.duration_minutes % 60:02d}m" if o.duration_minutes else "N/A"

    lines = [
        "🔥 <b>ITALY → EGYPT FLIGHT DEAL ALERT</b>",
        f"<i>{html.escape(_trigger_badge(alert))}</i>",
        "",
        f"✈️ <b>{html.escape(w.canonical_airline_name)}</b> ({html.escape(flights_str)})",
        f"📍 <b>{html.escape(origin_desc)} → {html.escape(dest_desc)}</b>",
        f"🕒 Outbound: <code>{html.escape(o.departure_dt)}</code> → <code>{html.escape(o.arrival_dt)}</code> ({stops_str}, {dur_str})",
    ]
    if o.trip_type == "round_trip" and o.return_date:
        ret_str = (
            f"{o.return_departure_dt} → {o.return_arrival_dt}"
            if o.return_departure_dt and o.return_arrival_dt
            else o.return_date
        )
        lines.append(f"🔄 Return: <code>{html.escape(ret_str)}</code>")

    lines.extend(
        [
            "",
            "💶 <b>True Total Price Breakdown:</b>",
            f"  • Base Fare: <code>€{b.base_fare_eur:.2f}</code>",
            f"  • Carry-on Bag: <code>€{b.carry_on_fee_eur:.2f}</code> ({html.escape(b.carry_on_note)})",
            f"  • Checked Bag: <code>€{b.checked_bag_fee_eur:.2f}</code> ({html.escape(b.checked_bag_note)})",
            f"  • <b>TRUE TOTAL PRICE: €{b.true_total_eur:.2f}</b>",
        ]
    )

    savings = _savings_lines(alert)
    if savings:
        lines.append("")
        lines.append("💰 <b>Savings Comparison:</b>")
        for s in savings:
            lines.append(f"  • {html.escape(s)}")

    if b.warnings:
        lines.append("")
        lines.append("⚠️ <b>Baggage Rules & Penalties:</b>")
        for warn in b.warnings:
            lines.append(f"  • {html.escape(warn)}")

    lines.extend(["", f"🔗 <a href=\"{html.escape(o.booking_url, quote=True)}\">Book / Inspect Direct Flight Deal</a>"])
    return "\n".join(lines)


def format_plain_text(alert: DealAlert) -> str:
    """Render clean plain-text alert for Email fallback or logs."""
    w = alert.winner
    o = w.offer
    b = w.breakdown
    flights_str = ", ".join(o.flight_numbers) if o.flight_numbers else w.canonical_airline_code
    lines = [
        f"ITALY -> EGYPT FLIGHT DEAL ALERT ({_trigger_badge(alert)})",
        f"Airline: {w.canonical_airline_name} ({flights_str})",
        f"Route: {o.origin} ({airport_display_name(o.origin)}) -> {o.destination} ({airport_display_name(o.destination)})",
        f"Outbound: {o.departure_dt} -> {o.arrival_dt}",
    ]
    if o.trip_type == "round_trip" and o.return_date:
        lines.append(f"Return: {o.return_departure_dt or o.return_date} -> {o.return_arrival_dt or ''}".strip())
    lines.extend(
        [
            "",
            "True Total Price Breakdown:",
            f"  Base Fare:   EUR {b.base_fare_eur:.2f}",
            f"  Carry-on:    EUR {b.carry_on_fee_eur:.2f} ({b.carry_on_note})",
            f"  Checked Bag: EUR {b.checked_bag_fee_eur:.2f} ({b.checked_bag_note})",
            f"  TRUE TOTAL:  EUR {b.true_total_eur:.2f}",
        ]
    )
    savings = _savings_lines(alert)
    if savings:
        lines.append("")
        lines.append("Savings Comparison:")
        lines.extend(f"  - {s}" for s in savings)
    if b.warnings:
        lines.append("")
        lines.append("Baggage Warnings:")
        lines.extend(f"  ! {warn}" for warn in b.warnings)
    lines.extend(["", f"Direct Link: {o.booking_url}"])
    return "\n".join(lines)


def format_email_html(alert: DealAlert) -> str:
    """Render clean HTML body for SMTP fallback notifications."""
    tg_html = format_telegram_html(alert).replace("\n", "<br>\n")
    return f"<html><body style='font-family: Arial, sans-serif; line-height: 1.5;'>{tg_html}</body></html>"
