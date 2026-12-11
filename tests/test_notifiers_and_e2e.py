"""Tests for Telegram/SMTP formatting, fallback dispatch, and end-to-end scan flow."""

from datetime import date
from pathlib import Path

from flight_tracker.config import Settings
from flight_tracker.notifiers import NotificationDispatcher, NtfyNotifier, format_telegram_html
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


def test_telegram_html_contains_all_required_fields(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    db = tmp_path / "e2e.db"
    settings = Settings(
        _env_file=None,
        db_path=str(db),
        destinations="CAI,SPX,ALY",
        trip_type="one_way",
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

    assert "MILAN → EGYPT FLIGHT DEAL" in rendered
    assert "Wizz Air" in rendered
    assert "BGY" in rendered and "SPX" in rendered
    assert "Date:</b> 2027-04-15" in rendered
    assert "06:25 → 11:15" in rendered
    assert "Base Fare: €38.99" in rendered
    assert "Carry-on: €28.00" in rendered
    assert "Checked Bag: €54.00" in rendered
    assert "<b>True Total: €120.99</b>" in rendered
    assert "cheaper than" in rendered
    assert "Size &amp; Weight Limits" in rendered
    assert "40x30x20 cm" in rendered
    assert "gate penalty" in rendered.lower()
    assert "https://wizzair.com" in rendered
    assert "\n\n\n" in rendered
    for emoji in ("🔥", "✈️", "📍", "🕒", "🔄", "💶", "💰", "⚠️", "🔗"):
        assert emoji not in rendered


class _StubTelegram:
    def __init__(self) -> None:
        self.sent = []

    def is_configured(self) -> bool:
        return True

    def send_alert(self, alert) -> None:
        self.sent.append(alert)


class _StubNtfy:
    def __init__(self) -> None:
        self.sent = []

    def is_configured(self) -> bool:
        return True

    def send_alert(self, alert) -> None:
        self.sent.append(alert)


def test_ntfy_notifier_payload_and_url_normalization(tmp_path: Path) -> None:
    plain_topic = NtfyNotifier("italy-egypt-deals")
    assert plain_topic.is_configured() is True
    assert plain_topic.base_url == "https://ntfy.sh"
    assert plain_topic.topic == "italy-egypt-deals"

    full_url = NtfyNotifier("https://ntfy.example.com/my-topic/")
    assert full_url.base_url == "https://ntfy.example.com"
    assert full_url.topic == "my-topic"

    db = tmp_path / "ntfy.db"
    settings = Settings(
        _env_file=None,
        db_path=str(db),
        destinations="CAI,SPX,ALY",
        trip_type="one_way",
        date_from="2027-04-15",
        date_to="2027-04-15",
        max_dates_per_run=1,
        target_budget_eur=130.0,
        provider_mode="mock",
    )
    tg = _StubTelegram()
    ntfy = _StubNtfy()
    smtp = _StubEmail()
    dispatcher = NotificationDispatcher(telegram=tg, email=smtp, ntfy=ntfy)  # type: ignore[arg-type]

    summary = run_scan(
        settings=settings,
        storage=FlightTrackerStorage(db),
        provider=MockProvider(),
        dispatcher=dispatcher,
        dry_run=False,
        reference_today=date(2026, 12, 10),
    )

    assert summary.alerts_sent == [("one_way:2027-04-15", ["telegram", "ntfy"])]
    assert len(tg.sent) == 1
    assert len(ntfy.sent) == 1
    assert len(smtp.sent) == 0

    payload = plain_topic.build_payload(ntfy.sent[0])
    assert payload["topic"] == "italy-egypt-deals"
    assert "€120.99" in payload["title"]
    assert "BGY -> SPX" in payload["title"]
    assert "True Total: EUR 120.99" in payload["message"]
    assert payload["click"].startswith("https://wizzair.com")
    assert payload["actions"][0]["action"] == "view"


def test_dispatcher_reads_ntfy_topic_from_env_when_omitted(monkeypatch) -> None:
    monkeypatch.setenv("NTFY_TOPIC", "env-flight-topic")
    dispatcher = NotificationDispatcher(telegram=_StubTelegram(), email=_StubEmail())  # type: ignore[arg-type]
    assert dispatcher.ntfy.is_configured() is True
    assert dispatcher.ntfy.topic == "env-flight-topic"
