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


def test_daily_heartbeat_sends_silently_once_per_utc_day(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    from datetime import datetime, timezone
    from flight_tracker.notifiers import format_heartbeat_telegram_html

    class _RecordingTelegram:
        def __init__(self) -> None:
            self.sent = []
            self.raw_messages: list[tuple[str, bool]] = []

        def is_configured(self) -> bool:
            return True

        def send_alert(self, alert) -> None:
            self.sent.append(alert)

        def send_raw_message(self, html_text: str, disable_notification: bool = False) -> dict:
            self.raw_messages.append((html_text, disable_notification))
            return {"ok": True}

    db = tmp_path / "hb.db"
    storage = FlightTrackerStorage(db)
    tg = _RecordingTelegram()
    dispatcher = NotificationDispatcher(telegram=tg, email=_StubEmail())  # type: ignore[arg-type]
    current_hour = datetime.now(timezone.utc).hour
    settings = Settings(
        _env_file=None,
        db_path=str(db),
        trip_type="short_stay_combo",
        date_from="2027-01-19",
        date_to="2027-01-19",
        min_stay_days=1,
        max_stay_days=3,
        max_dates_per_run=1,
        target_budget_eur=230.0,
        daily_heartbeat_enabled=True,
        heartbeat_interval_hours=6,
        daily_heartbeat_hour_utc=current_hour,
        provider_mode="mock",
    )

    s1 = run_scan(
        settings=settings,
        storage=storage,
        provider=MockProvider(),
        dispatcher=dispatcher,
        dry_run=False,
        reference_today=date(2026, 12, 10),
    )
    assert len(tg.raw_messages) == 1
    hb_html, silent = tg.raw_messages[0]
    assert silent is True
    assert "TRACKER STATUS — ACTIVE" in hb_html
    assert "6h status check-in" in hb_html
    assert "Top 1 Live Options Right Now" in hb_html
    for emoji in ("🔥", "✈️", "📍", "🕒", "🔄", "💶", "💰", "⚠️", "🔗"):
        assert emoji not in hb_html

    # Second scan within the 6-hour interval must NOT send a duplicate heartbeat
    run_scan(
        settings=settings,
        storage=storage,
        provider=MockProvider(),
        dispatcher=dispatcher,
        dry_run=False,
        reference_today=date(2026, 12, 10),
    )
    assert len(tg.raw_messages) == 1

    direct_html = format_heartbeat_telegram_html(45, len(s1.evaluations), 1, [], 230.0, 250.0, interval_hours=6)
    assert "Dates Checked: 45 upcoming days" in direct_html


def test_zero_offers_warning_sends_audible_telegram_alert_with_cooldown(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("NTFY_TOPIC", raising=False)
    from flight_tracker.providers.base import FlightProvider, SearchRequest

    class _EmptyProvider(FlightProvider):
        name = "google_flights_direct"

        def is_configured(self) -> bool:
            return True

        def search_flights(self, request: SearchRequest):
            return []

    class _RecordingTelegram:
        def __init__(self) -> None:
            self.raw_messages: list[tuple[str, bool]] = []

        def is_configured(self) -> bool:
            return True

        def send_alert(self, alert) -> None:
            pass

        def send_raw_message(self, html_text: str, disable_notification: bool = False) -> dict:
            self.raw_messages.append((html_text, disable_notification))
            return {"ok": True}

    db = tmp_path / "zero.db"
    storage = FlightTrackerStorage(db)
    tg = _RecordingTelegram()
    dispatcher = NotificationDispatcher(telegram=tg, email=_StubEmail())  # type: ignore[arg-type]
    settings = Settings(
        _env_file=None,
        db_path=str(db),
        trip_type="short_stay_combo",
        date_from="2027-01-19",
        date_to="2027-01-19",
        max_dates_per_run=1,
        daily_heartbeat_enabled=True,
        heartbeat_interval_hours=6,
        zero_offers_alert_enabled=True,
    )

    run_scan(
        settings=settings,
        storage=storage,
        provider=_EmptyProvider(),
        dispatcher=dispatcher,
        dry_run=False,
        reference_today=date(2026, 12, 10),
    )
    assert len(tg.raw_messages) == 1
    warn_html, silent = tg.raw_messages[0]
    assert silent is False
    assert "TRACKER WARNING — ZERO FLIGHTS RETURNED" in warn_html
    for emoji in ("🔥", "✈️", "📍", "🕒", "🔄", "💶", "💰", "⚠️", "🔗"):
        assert emoji not in warn_html

    # Repeat empty scan within 2h cooldown must NOT spam duplicate warnings
    run_scan(
        settings=settings,
        storage=storage,
        provider=_EmptyProvider(),
        dispatcher=dispatcher,
        dry_run=False,
        reference_today=date(2026, 12, 10),
    )
    assert len(tg.raw_messages) == 1


def test_github_watchdog_should_dispatch_fallback() -> None:
    import importlib.util
    from datetime import datetime, timezone

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "github_watchdog.py"
    spec = importlib.util.spec_from_file_location("github_watchdog", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    now = datetime(2026, 12, 11, 6, 0, 0, tzinfo=timezone.utc)

    # Healthy recent run (10 min old) -> skip
    need, reason = mod.should_dispatch_fallback(
        [{"status": "completed", "created_at": "2026-12-11T05:50:00Z"}],
        now,
        max_stale_minutes=18.0,
    )
    assert need is False and reason.startswith("healthy_age_")

    # Run currently in progress -> skip
    need_active, reason_active = mod.should_dispatch_fallback(
        [{"status": "in_progress", "created_at": "2026-12-11T05:30:00Z"}],
        now,
        max_stale_minutes=18.0,
    )
    assert need_active is False and reason_active == "run_already_active"

    # Stale latest run (25 min old) -> dispatch fallback
    need_stale, reason_stale = mod.should_dispatch_fallback(
        [{"status": "completed", "created_at": "2026-12-11T05:35:00Z"}],
        now,
        max_stale_minutes=18.0,
    )
    assert need_stale is True and reason_stale.startswith("stale_age_")
