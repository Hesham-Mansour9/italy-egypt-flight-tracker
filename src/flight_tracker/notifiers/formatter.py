"""Alert message formatters for Telegram HTML, Email HTML, and plain text."""

from __future__ import annotations

import html

from ..airports import airport_display_name
from ..models import DealAlert, NormalizedFlightOffer, PriceBreakdown


def _format_full_limits_html(airline_name: str, breakdown: PriceBreakdown) -> list[str]:
    if not (breakdown.personal_item_limit or breakdown.carry_on_limit or breakdown.checked_bag_limit):
        return []
    lines = [f"<b>Size &amp; Weight Limits ({html.escape(airline_name)}):</b>"]
    if breakdown.personal_item_limit:
        lines.append(f"  - Personal: {html.escape(breakdown.personal_item_limit)}")
    if breakdown.carry_on_limit:
        lines.append(f"  - Carry-on: {html.escape(breakdown.carry_on_limit)}")
    if breakdown.checked_bag_limit:
        lines.append(f"  - Checked: {html.escape(breakdown.checked_bag_limit)}")
    return lines


def _format_return_free_limits_html(airline_name: str, breakdown: PriceBreakdown) -> list[str]:
    if not breakdown.base_only_limit:
        return _format_full_limits_html(airline_name, breakdown)
    return [
        f"<b>Size &amp; Weight Limits ({html.escape(airline_name)} - Free Base Fare):</b>",
        f"  - Allowed: {html.escape(breakdown.base_only_limit)}",
    ]


def _format_full_limits_text(airline_name: str, breakdown: PriceBreakdown) -> list[str]:
    if not (breakdown.personal_item_limit or breakdown.carry_on_limit or breakdown.checked_bag_limit):
        return []
    lines = [f"Size & Weight Limits ({airline_name}):"]
    if breakdown.personal_item_limit:
        lines.append(f"  - Personal: {breakdown.personal_item_limit}")
    if breakdown.carry_on_limit:
        lines.append(f"  - Carry-on: {breakdown.carry_on_limit}")
    if breakdown.checked_bag_limit:
        lines.append(f"  - Checked: {breakdown.checked_bag_limit}")
    return lines


def _format_return_free_limits_text(airline_name: str, breakdown: PriceBreakdown) -> list[str]:
    if not breakdown.base_only_limit:
        return _format_full_limits_text(airline_name, breakdown)
    return [
        f"Size & Weight Limits ({airline_name} - Free Base Fare):",
        f"  - Allowed: {breakdown.base_only_limit}",
    ]


def get_highlight_badges(alert: DealAlert) -> list[str]:
    """Return priority highlight badges when Combined True Total < €200 or checked bag > 30 kg."""
    w = alert.winner
    badges: list[str] = []
    is_combo_or_rt = (
        (w.return_leg is not None)
        or (w.booking_strategy == "round_trip_same_airline")
        or (w.offer.trip_type in {"short_stay_combo", "round_trip"})
    )
    if is_combo_or_rt and w.true_total_eur < 200.0:
        badges.append("UNDER €200")
    if w.breakdown.checked_allowance_kg > 30:
        badges.append(f"{w.breakdown.checked_allowance_kg}KG CHECKED BAG")
    return badges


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


def _render_highlight_header(alert: DealAlert, badges: list[str]) -> list[str]:
    w = alert.winner
    o = w.offer
    badge_text = " + ".join(badges)
    bag_chip = f"  |  {w.breakdown.checked_allowance_kg}KG BAG" if w.breakdown.checked_allowance_kg else ""

    if w.return_leg is not None:
        ro = w.return_leg.offer
        stay_chip = f"  |  {w.stay_days} DAY STAY" if w.stay_days else ""
        summary_top = f"TOTAL: €{w.true_total_eur:.2f}{stay_chip}{bag_chip}"
        summary_sub = f"{o.origin} → {o.destination} ({o.airline_name})  +  {ro.origin} → {ro.destination} ({w.return_leg.canonical_airline_name})"
    elif w.booking_strategy == "round_trip_same_airline":
        stay_chip = f"  |  {w.stay_days} DAY STAY" if w.stay_days else ""
        summary_top = f"TOTAL: €{w.true_total_eur:.2f}{stay_chip}{bag_chip}"
        summary_sub = f"{o.origin} ↔ {o.destination} ({w.canonical_airline_name})"
    else:
        summary_top = f"TOTAL: €{w.true_total_eur:.2f}{bag_chip}"
        summary_sub = f"{o.origin} → {o.destination} ({w.canonical_airline_name})"

    return [
        "<b>====================================</b>",
        f"<b>★  SPECIAL DEAL: {html.escape(badge_text)}  ★</b>",
        "<b>====================================</b>",
        "",
        f"<blockquote><b>{html.escape(summary_top)}</b>\n<i>{html.escape(summary_sub)}</i></blockquote>",
        f"<i>{html.escape(_trigger_badge(alert))}</i>",
        "",
        "",
    ]


def _format_combo_telegram_html(alert: DealAlert, badges: list[str]) -> str:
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

    if badges:
        lines = _render_highlight_header(alert, badges)
    else:
        lines = [
            f"<b>MILAN ↔ EGYPT TRIP DEAL{html.escape(stay_label)}</b>",
            f"<i>{html.escape(_trigger_badge(alert))} | {html.escape(strategy_label)}</i>",
            "",
            "",
        ]

    carry_str = "€0.00 (Included)" if b.carry_on_fee_eur == 0 else f"€{b.carry_on_fee_eur:.2f}"
    checked_str = "€0.00 (Included)" if b.checked_bag_fee_eur == 0 else f"€{b.checked_bag_fee_eur:.2f}"

    if w.return_leg is not None:
        ret = w.return_leg
        ro = ret.offer
        rb = ret.breakdown
        out_base = round(b.base_fare_eur - rb.base_fare_eur, 2)
        out_sub = round(out_base + b.carry_on_fee_eur + b.checked_bag_fee_eur, 2)
        ret_flights = ", ".join(ro.flight_numbers) if ro.flight_numbers else ret.canonical_airline_code
        ret_date, ret_time = _format_schedule(ro.departure_dt, ro.arrival_dt, ro.outbound_date)

        lines.extend(
            [
                "<b>1. Outbound (With Carry-on + Checked Bag)</b>",
                f"Airline: {html.escape(out_airline)} ({html.escape(out_flights)})",
                f"Route: {html.escape(o.origin)} ({html.escape(airport_display_name(o.origin))}) → {html.escape(o.destination)} ({html.escape(airport_display_name(o.destination))})",
                f"Date: {html.escape(out_date)}  |  {html.escape(out_time)} ({html.escape(out_meta)})",
                f"Base €{out_base:.2f} + Carry-on {carry_str} + Checked {checked_str} = €{out_sub:.2f}",
                *_format_full_limits_html(out_airline, b),
                "",
                "",
                "<b>2. Return (No Extra Baggage)</b>",
                f"Airline: {html.escape(ret.canonical_airline_name)} ({html.escape(ret_flights)})",
                f"Route: {html.escape(ro.origin)} ({html.escape(airport_display_name(ro.origin))}) → {html.escape(ro.destination)} ({html.escape(airport_display_name(ro.destination))})",
                f"Date: {html.escape(ret_date)}  |  {html.escape(ret_time)} ({html.escape(_flight_meta(ret))})",
                f"Base €{rb.base_fare_eur:.2f} + Extra Bags €0.00 = €{rb.true_total_eur:.2f}",
                *(
                    _format_return_free_limits_html(ret.canonical_airline_name, rb)
                    if (rb.carry_on_fee_eur == 0 and rb.checked_bag_fee_eur == 0)
                    else _format_full_limits_html(ret.canonical_airline_name, rb)
                ),
            ]
        )
    else:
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
                *_format_full_limits_html(w.canonical_airline_name, b),
                "",
                "<b>2. Return (No Extra Baggage)</b>",
                f"Route: {html.escape(o.destination)} → {html.escape(o.origin)}",
                f"Date: {html.escape(ret_date)}  |  {html.escape(ret_time)}",
                *_format_return_free_limits_html(w.canonical_airline_name, b),
                "",
                "",
                "<b>Price Breakdown</b>",
                f"Round-Trip Base Fare: €{b.base_fare_eur:.2f}",
                f"Outbound Carry-on: {carry_str}",
                f"Outbound Checked Bag: {checked_str}",
                "Return Extra Bags: €0.00",
            ]
        )

    savings = _savings_lines(alert)

    if badges:
        summary_lines = [f"<b>Combined True Total: €{b.true_total_eur:.2f}</b>"]
        if savings:
            summary_lines.append(f"<i>{html.escape(savings[0])}</i>")
        lines.extend(["", "", f"<blockquote>{'\n'.join(summary_lines)}</blockquote>"])
        if len(savings) > 1:
            lines.extend(["", "<b>More Savings</b>", *[html.escape(s) for s in savings[1:]]])
    else:
        lines.extend(["", "", f"<b>Combined True Total: €{b.true_total_eur:.2f}</b>"])
        if savings:
            lines.extend(["", "", "<b>Savings</b>", *[html.escape(s) for s in savings]])

    if w.shorter_stay_alternative:
        lines.extend(["", "", "<b>Shorter Stay Option</b>", html.escape(w.shorter_stay_alternative)])

    if b.warnings:
        lines.extend(["", "", "<b>Baggage Note</b>", *[html.escape(warn) for warn in b.warnings]])

    if badges:
        if w.return_leg is not None:
            cta = (
                f"<b>[ <a href=\"{html.escape(o.booking_url, quote=True)}\">BOOK OUTBOUND</a> ]     "
                f"[ <a href=\"{html.escape(w.return_leg.offer.booking_url, quote=True)}\">BOOK RETURN</a> ]</b>"
            )
        else:
            cta = f"<b>[ <a href=\"{html.escape(o.booking_url, quote=True)}\">BOOK ROUND-TRIP DEAL</a> ]</b>"
        lines.extend(["", "", cta, "<b>====================================</b>"])
    else:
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
    badges = get_highlight_badges(alert)
    w = alert.winner
    if w.return_leg is not None or w.booking_strategy == "round_trip_same_airline":
        return _format_combo_telegram_html(alert, badges)

    o = w.offer
    b = w.breakdown
    flights_str = ", ".join(o.flight_numbers) if o.flight_numbers else w.canonical_airline_code
    origin_desc = f"{o.origin} ({airport_display_name(o.origin)})"
    dest_desc = f"{o.destination} ({airport_display_name(o.destination)})"
    flight_meta = _flight_meta(w)

    travel_date, travel_time = _format_schedule(o.departure_dt, o.arrival_dt, o.outbound_date)
    carry_line = "Carry-on: €0.00 (Included)" if b.carry_on_fee_eur == 0 else f"Carry-on: €{b.carry_on_fee_eur:.2f}"
    checked_line = "Checked Bag: €0.00 (Included)" if b.checked_bag_fee_eur == 0 else f"Checked Bag: €{b.checked_bag_fee_eur:.2f}"

    if badges:
        lines = _render_highlight_header(alert, badges)
    else:
        lines = [
            "<b>MILAN → EGYPT FLIGHT DEAL</b>",
            f"<i>{html.escape(_trigger_badge(alert))}</i>",
            "",
            "",
        ]

    lines.extend(
        [
            f"<b>Airline:</b> {html.escape(w.canonical_airline_name)} ({html.escape(flights_str)})",
            f"<b>Route:</b> {html.escape(origin_desc)} → {html.escape(dest_desc)}",
            "",
            f"<b>Date:</b> {html.escape(travel_date)}",
            f"<b>Time:</b> {html.escape(travel_time)}  |  {html.escape(flight_meta)}",
        ]
    )

    if o.trip_type == "round_trip" and o.return_date:
        ret_date, ret_time = _format_schedule(
            o.return_departure_dt or o.return_date,
            o.return_arrival_dt or o.return_date,
            o.return_date,
        )
        lines.append(f"<b>Return:</b> {html.escape(ret_date)}  |  {html.escape(ret_time)}")

    savings = _savings_lines(alert)
    lines.extend(
        [
            "",
            "",
            "<b>Price Breakdown</b>",
            f"Base Fare: €{b.base_fare_eur:.2f}",
            carry_line,
            checked_line,
            "",
        ]
    )

    if badges:
        box = [f"<b>True Total: €{b.true_total_eur:.2f}</b>"]
        if savings:
            box.append(f"<i>{html.escape(savings[0])}</i>")
        lines.append(f"<blockquote>{'\n'.join(box)}</blockquote>")
        limit_lines = _format_full_limits_html(w.canonical_airline_name, b)
        if limit_lines:
            lines.extend(["", *limit_lines])
        if len(savings) > 1:
            lines.extend(["", "<b>More Savings</b>", *[html.escape(s) for s in savings[1:]]])
    else:
        lines.append(f"<b>True Total: €{b.true_total_eur:.2f}</b>")
        limit_lines = _format_full_limits_html(w.canonical_airline_name, b)
        if limit_lines:
            lines.extend(["", "", *limit_lines])
        if savings:
            lines.extend(["", "", "<b>Savings</b>", *[html.escape(s) for s in savings]])

    if b.warnings:
        lines.extend(["", "", "<b>Baggage Note</b>", *[html.escape(warn) for warn in b.warnings]])

    if badges:
        lines.extend(
            [
                "",
                "",
                f"<b>[ <a href=\"{html.escape(o.booking_url, quote=True)}\">BOOK FLIGHT DEAL</a> ]</b>",
                "<b>====================================</b>",
            ]
        )
    else:
        lines.extend(["", "", f"<a href=\"{html.escape(o.booking_url, quote=True)}\">View Flight Deal</a>"])

    return "\n".join(lines)


def format_plain_text(alert: DealAlert) -> str:
    """Render clean, emoji-free plain-text alert for ntfy.sh, Email fallback, and logs."""
    badges = get_highlight_badges(alert)
    w = alert.winner
    o = w.offer
    b = w.breakdown
    flights_str = ", ".join(o.flight_numbers) if o.flight_numbers else w.canonical_airline_code
    travel_date, travel_time = _format_schedule(o.departure_dt, o.arrival_dt, o.outbound_date)

    prefix_lines: list[str] = []
    if badges:
        prefix_lines = [
            f"[ ★ SPECIAL DEAL: {' + '.join(badges)} ★ ]",
            "",
        ]

    if w.return_leg is not None:
        ret = w.return_leg
        ro = ret.offer
        rb = ret.breakdown
        out_base = round(b.base_fare_eur - rb.base_fare_eur, 2)
        out_sub = round(out_base + b.carry_on_fee_eur + b.checked_bag_fee_eur, 2)
        ret_date, ret_time = _format_schedule(ro.departure_dt, ro.arrival_dt, ro.outbound_date)
        stay_str = f" ({w.stay_days} Day Stay)" if w.stay_days else ""
        out_flights = ", ".join(o.flight_numbers) if o.flight_numbers else o.airline_code

        out_airline = w.canonical_airline_name if w.return_leg is None else o.airline_name
        ret_limit_lines = (
            _format_return_free_limits_text(ret.canonical_airline_name, rb)
            if (rb.carry_on_fee_eur == 0 and rb.checked_bag_fee_eur == 0)
            else _format_full_limits_text(ret.canonical_airline_name, rb)
        )

        lines = [
            *prefix_lines,
            f"MILAN <-> EGYPT TRIP DEAL{stay_str} ({_trigger_badge(alert)} | 2 One-Way Tickets)",
            "",
            "1. Outbound (With Carry-on + Checked Bag)",
            f"Airline: {out_airline} ({out_flights})",
            f"Route: {o.origin} -> {o.destination} | Date: {travel_date} | {travel_time}",
            f"Subtotal: EUR {out_sub:.2f} (Base EUR {out_base:.2f} + Carry-on EUR {b.carry_on_fee_eur:.2f} + Checked EUR {b.checked_bag_fee_eur:.2f})",
            *_format_full_limits_text(out_airline, b),
            "",
            "2. Return (No Extra Baggage)",
            f"Airline: {ret.canonical_airline_name}",
            f"Route: {ro.origin} -> {ro.destination} | Date: {ret_date} | {ret_time}",
            f"Subtotal: EUR {rb.true_total_eur:.2f} (Base EUR {rb.base_fare_eur:.2f} + Extra Bags EUR 0.00)",
            *ret_limit_lines,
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
        *prefix_lines,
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
    limit_lines = _format_full_limits_text(w.canonical_airline_name, b)
    if limit_lines:
        lines.extend(["", *limit_lines])
        if w.booking_strategy == "round_trip_same_airline" and b.base_only_limit:
            lines.append(f"  - Return Free Base Fare: {b.base_only_limit}")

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


def format_heartbeat_telegram_html(
    dates_count: int,
    raw_offer_count: int,
    alerts_count: int,
    top_deals: list[tuple[str, NormalizedFlightOffer]],
    target_budget_eur: float,
    max_drop_cap_eur: float,
    interval_hours: int = 6,
) -> str:
    """Render clean, emoji-free periodic status heartbeat confirming 24/7 automatic scans are healthy."""
    drop_label = f"€{max_drop_cap_eur:.2f}" if max_drop_cap_eur > 0 else "No Cap"
    lines = [
        "<b>TRACKER STATUS — ACTIVE</b>",
        f"<i>Automatic scanner is running normally (every 15m | {interval_hours}h status check-in)</i>",
        "",
        "<b>Last Scan Summary</b>",
        f"Dates Checked: {dates_count} upcoming days",
        f"Live Offers Scanned: {raw_offer_count}",
        f"New Deal Alerts Fired: {alerts_count}",
        f"Target Budget: €{target_budget_eur:.2f}  |  Drop Alert Cap: {drop_label}",
        "Routes: Milan (MXP, BGY, LIN) → CAI  |  Any Egypt Airport → Milan",
    ]
    if top_deals:
        lines.extend(["", f"<b>Top {len(top_deals)} Live Options Right Now</b>"])
        for idx, (_, item) in enumerate(top_deals, start=1):
            o = item.offer
            if item.return_leg is not None:
                ro = item.return_leg.offer
                stay_txt = f"{item.stay_days}d stay" if item.stay_days else "combo"
                lines.append(
                    f"{idx}. <b>€{item.true_total_eur:.2f}</b> ({html.escape(stay_txt)}) — "
                    f"{html.escape(o.origin)}→{html.escape(o.destination)} ({html.escape(o.airline_name)}, {html.escape(o.outbound_date)}) + "
                    f"{html.escape(ro.origin)}→{html.escape(ro.destination)} ({html.escape(item.return_leg.canonical_airline_name)}, {html.escape(ro.outbound_date)})"
                )
            else:
                lines.append(
                    f"{idx}. <b>€{item.true_total_eur:.2f}</b> — "
                    f"{html.escape(o.origin)}→{html.escape(o.destination)} ({html.escape(item.canonical_airline_name)}, {html.escape(o.outbound_date)})"
                )
    return "\n".join(lines)


def format_zero_offers_warning_html(provider_name: str, dates_count: int) -> str:
    """Render clean, emoji-free warning card when a live scan unexpectedly returns zero flight offers."""
    return "\n".join(
        [
            "<b>TRACKER WARNING — ZERO FLIGHTS RETURNED</b>",
            f"<i>Provider '{html.escape(provider_name)}' returned 0 offers across {dates_count} dates</i>",
            "",
            "Automatic retry will run on the next 15-minute cycle. If this warning repeats, check GitHub Actions logs.",
        ]
    )
