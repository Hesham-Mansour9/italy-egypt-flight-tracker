"""SQLite persistence for price history, lowest deal tracking, alert deduplication, and API quota/cache."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .models import LowestRecord, NormalizedFlightOffer


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _utcnow_iso() -> str:
    return _utcnow().isoformat()


class FlightTrackerStorage:
    """Thread-safe local SQLite store for flight deal tracking and quota accounting."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS price_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    recorded_at TEXT NOT NULL,
                    deal_key TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    airline_code TEXT NOT NULL,
                    airline_name TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    destination TEXT NOT NULL,
                    outbound_date TEXT NOT NULL,
                    return_date TEXT,
                    base_fare_eur REAL NOT NULL,
                    carry_on_fee_eur REAL NOT NULL,
                    checked_bag_fee_eur REAL NOT NULL,
                    true_total_eur REAL NOT NULL,
                    booking_url TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_price_history_deal_key
                    ON price_history (deal_key, recorded_at);

                CREATE TABLE IF NOT EXISTS lowest_records (
                    deal_key TEXT PRIMARY KEY,
                    all_time_low_eur REAL NOT NULL,
                    reference_low_eur REAL NOT NULL,
                    last_alerted_price_eur REAL,
                    last_alerted_at TEXT,
                    best_airline TEXT NOT NULL,
                    best_route TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS sent_alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_fingerprint TEXT NOT NULL,
                    deal_key TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    true_total_eur REAL NOT NULL,
                    trigger_reason TEXT NOT NULL,
                    channel TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_sent_alerts_fp
                    ON sent_alerts (alert_fingerprint, sent_at);

                CREATE TABLE IF NOT EXISTS api_quota_ledger (
                    provider TEXT NOT NULL,
                    period_type TEXT NOT NULL,
                    period_key TEXT NOT NULL,
                    used_count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (provider, period_type, period_key)
                );

                CREATE TABLE IF NOT EXISTS query_cache (
                    cache_key TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def record_offers(self, deal_key: str, offers: list[NormalizedFlightOffer]) -> None:
        """Persist all normalized offers from a scan for historical audit."""
        if not offers:
            return
        now = _utcnow_iso()
        rows = [
            (
                now,
                deal_key,
                item.offer.provider,
                item.canonical_airline_code,
                item.canonical_airline_name,
                item.offer.origin,
                item.offer.destination,
                item.offer.outbound_date,
                item.offer.return_date,
                item.breakdown.base_fare_eur,
                item.breakdown.carry_on_fee_eur,
                item.breakdown.checked_bag_fee_eur,
                item.breakdown.true_total_eur,
                item.offer.booking_url,
            )
            for item in offers
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO price_history (
                    recorded_at, deal_key, provider, airline_code, airline_name,
                    origin, destination, outbound_date, return_date,
                    base_fare_eur, carry_on_fee_eur, checked_bag_fee_eur,
                    true_total_eur, booking_url
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

    def get_lowest_record(self, deal_key: str) -> LowestRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM lowest_records WHERE deal_key = ?",
                (deal_key,),
            ).fetchone()
        if row is None:
            return None
        last_alerted_at = (
            datetime.fromisoformat(row["last_alerted_at"]) if row["last_alerted_at"] else None
        )
        return LowestRecord(
            deal_key=row["deal_key"],
            all_time_low_eur=float(row["all_time_low_eur"]),
            reference_low_eur=float(row["reference_low_eur"]),
            last_alerted_price_eur=(
                float(row["last_alerted_price_eur"])
                if row["last_alerted_price_eur"] is not None
                else None
            ),
            last_alerted_at=last_alerted_at,
            best_airline=row["best_airline"],
            best_route=row["best_route"],
        )

    def upsert_lowest_record(
        self,
        deal_key: str,
        all_time_low_eur: float,
        reference_low_eur: float,
        best_airline: str,
        best_route: str,
        last_alerted_price_eur: float | None = None,
        last_alerted_at: datetime | None = None,
    ) -> None:
        now = _utcnow_iso()
        alerted_iso = last_alerted_at.isoformat() if last_alerted_at else None
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO lowest_records (
                    deal_key, all_time_low_eur, reference_low_eur,
                    last_alerted_price_eur, last_alerted_at,
                    best_airline, best_route, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(deal_key) DO UPDATE SET
                    all_time_low_eur = excluded.all_time_low_eur,
                    reference_low_eur = excluded.reference_low_eur,
                    last_alerted_price_eur = COALESCE(excluded.last_alerted_price_eur, lowest_records.last_alerted_price_eur),
                    last_alerted_at = COALESCE(excluded.last_alerted_at, lowest_records.last_alerted_at),
                    best_airline = excluded.best_airline,
                    best_route = excluded.best_route,
                    updated_at = excluded.updated_at
                """,
                (
                    deal_key,
                    round(all_time_low_eur, 2),
                    round(reference_low_eur, 2),
                    round(last_alerted_price_eur, 2) if last_alerted_price_eur is not None else None,
                    alerted_iso,
                    best_airline,
                    best_route,
                    now,
                ),
            )

    def has_recent_alert(self, fingerprint: str, cooldown_hours: int) -> bool:
        if cooldown_hours <= 0:
            return False
        cutoff = (_utcnow() - timedelta(hours=cooldown_hours)).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM sent_alerts
                WHERE alert_fingerprint = ? AND sent_at >= ?
                LIMIT 1
                """,
                (fingerprint, cutoff),
            ).fetchone()
        return row is not None

    def has_recent_heartbeat(self, interval_hours: int) -> bool:
        if interval_hours <= 0:
            return False
        window_minutes = max(1, interval_hours * 60 - 2)
        cutoff = (_utcnow() - timedelta(minutes=window_minutes)).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM sent_alerts
                WHERE trigger_reason = 'daily_heartbeat' AND sent_at >= ?
                LIMIT 1
                """,
                (cutoff,),
            ).fetchone()
        return row is not None

    def record_sent_alert(
        self,
        fingerprint: str,
        deal_key: str,
        true_total_eur: float,
        trigger_reason: str,
        channel: str,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sent_alerts (
                    alert_fingerprint, deal_key, sent_at, true_total_eur, trigger_reason, channel
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (fingerprint, deal_key, _utcnow_iso(), round(true_total_eur, 2), trigger_reason, channel),
            )

    def list_lowest_records(self, limit: int = 20) -> list[LowestRecord]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM lowest_records ORDER BY all_time_low_eur ASC LIMIT ?",
                (limit,),
            ).fetchall()
        records: list[LowestRecord] = []
        for row in rows:
            records.append(
                LowestRecord(
                    deal_key=row["deal_key"],
                    all_time_low_eur=float(row["all_time_low_eur"]),
                    reference_low_eur=float(row["reference_low_eur"]),
                    last_alerted_price_eur=(
                        float(row["last_alerted_price_eur"])
                        if row["last_alerted_price_eur"] is not None
                        else None
                    ),
                    last_alerted_at=(
                        datetime.fromisoformat(row["last_alerted_at"]) if row["last_alerted_at"] else None
                    ),
                    best_airline=row["best_airline"],
                    best_route=row["best_route"],
                )
            )
        return records

    # --- Quota & Query Cache Helpers ---

    def get_quota_usage(self, provider: str, day_key: str, month_key: str) -> tuple[int, int]:
        with self._connect() as conn:
            day_row = conn.execute(
                """
                SELECT used_count FROM api_quota_ledger
                WHERE provider = ? AND period_type = 'day' AND period_key = ?
                """,
                (provider, day_key),
            ).fetchone()
            month_row = conn.execute(
                """
                SELECT used_count FROM api_quota_ledger
                WHERE provider = ? AND period_type = 'month' AND period_key = ?
                """,
                (provider, month_key),
            ).fetchone()
        return (
            int(day_row["used_count"]) if day_row else 0,
            int(month_row["used_count"]) if month_row else 0,
        )

    def increment_quota_usage(self, provider: str, day_key: str, month_key: str, cost: int = 1) -> None:
        with self._connect() as conn:
            for p_type, p_key in (("day", day_key), ("month", month_key)):
                conn.execute(
                    """
                    INSERT INTO api_quota_ledger (provider, period_type, period_key, used_count)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(provider, period_type, period_key) DO UPDATE SET
                        used_count = api_quota_ledger.used_count + excluded.used_count
                    """,
                    (provider, p_type, p_key, cost),
                )

    @staticmethod
    def build_cache_key(provider: str, params: dict[str, Any]) -> str:
        raw = json.dumps({"provider": provider, "params": params}, sort_keys=True)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get_cached_response(self, cache_key: str, ttl_minutes: int) -> Any | None:
        if ttl_minutes <= 0:
            return None
        cutoff = (_utcnow() - timedelta(minutes=ttl_minutes)).isoformat()
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT payload_json FROM query_cache
                WHERE cache_key = ? AND created_at >= ?
                """,
                (cache_key, cutoff),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["payload_json"])

    def set_cached_response(self, cache_key: str, provider: str, payload: Any) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO query_cache (cache_key, provider, payload_json, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    created_at = excluded.created_at
                """,
                (cache_key, provider, json.dumps(payload), _utcnow_iso()),
            )

    def prune_old_data(
        self,
        history_retention_days: int = 7,
        cache_retention_hours: int = 3,
        alerts_retention_days: int = 30,
    ) -> int:
        """Delete expired history/cache rows and compact SQLite DB to prevent cache bloat."""
        now = _utcnow()
        hist_cutoff = (now - timedelta(days=history_retention_days)).isoformat()
        cache_cutoff = (now - timedelta(hours=cache_retention_hours)).isoformat()
        alerts_cutoff = (now - timedelta(days=alerts_retention_days)).isoformat()

        with self._connect() as conn:
            c1 = conn.execute("DELETE FROM price_history WHERE recorded_at < ?", (hist_cutoff,)).rowcount
            c2 = conn.execute("DELETE FROM query_cache WHERE created_at < ?", (cache_cutoff,)).rowcount
            c3 = conn.execute("DELETE FROM sent_alerts WHERE sent_at < ?", (alerts_cutoff,)).rowcount
            total_deleted = max(0, c1) + max(0, c2) + max(0, c3)

        if total_deleted >= 1000:
            vconn = sqlite3.connect(self.db_path, timeout=30.0, isolation_level=None)
            try:
                vconn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                vconn.execute("VACUUM;")
            finally:
                vconn.close()
        return total_deleted
