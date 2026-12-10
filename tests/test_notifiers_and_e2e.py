"""Tests for Telegram/SMTP formatting, fallback dispatch, and end-to-end scan flow."""

from datetime import date
from pathlib import Path

from flight_tracker.config import Settings
from flight_tracker.notifiers import NotificationDispatcher, format_telegram_html
from flight_tracker.providers import MockProvider
from flight_tracker.runner import run_scan
from flight_tracker.storage import FlightTrackerStorage


class _FailingTelegram:
    def is_configured(self) -> bool:
        return True

    def send_alert(self, alert):
        raise RuntimeError("Simulated Telegram network timeout")


class _StubEmail:
    def __init__(self) -> None:
        self.sent = []

    def is_configured(self) -> bool:
        return True

    def send_alert(self, alert) -> None:
        self.sent.append(alert)


def test_telegram_html_contains_all_required_fields(tmp_path: Path) -> None:
    db = tmp_path / "e2e.db"
    settings = Settings(
        db_path=str(db),
        date_from="2027-04-15",
        date_to="2027-04-15",
        max_dates_per_run=1,
        target_budget_eur=130.0,
        provider_mode="mock",
    )
    tg = _FailingTelegram()
    smtp = _StubEmail()
    dispatcher = NotificationDispatcher(telegram=tg, email=smtp)  # type: ignore[arg-type]

    summary = run_scan(
        settings=settings,
        storage=FlightTrackerStorage(db),
        provider=MockProvider(),
        dispatcher=dispatcher,
        dry_run=False,
        reference_today=date(2026, 12, 10),
    )

    assert summary.alerts_sent == [("one_way:2027-04-15", ["email_smtp"])]
    assert len(smtp.sent) == 1
    alert = smtp.sent[0]
    rendered = format_telegram_html(alert)

    assert "Wizz Air" in rendered
    assert "BGY" in rendered and "SPX" in rendered
    assert "2027-04-15 06:25" in rendered
    assert "Base Fare: <code>€38.99</code>" in rendered
    assert "Carry-on Bag: <code>€28.00</code>" in rendered
    assert "Checked Bag: <code>€54.00</code>" in rendered
    assert "TRUE TOTAL PRICE: €120.99" in rendered
    assert "cheaper than" in rendered
    assert "GATE PENALTY" in rendered
    assert "https://wizzair.com" in rendered
