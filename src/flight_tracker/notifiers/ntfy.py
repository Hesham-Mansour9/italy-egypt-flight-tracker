"""ntfy.sh push notification sender via UTF-8 JSON POST to root endpoint."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from ..models import DealAlert
from .formatter import format_plain_text, get_highlight_badges


class NtfyNotifier:
    """Sends push notifications to an ntfy.sh topic using UTF-8 JSON payloads."""

    def __init__(self, topic: str, base_url: str = "https://ntfy.sh") -> None:
        raw_topic = (topic or "").strip()
        raw_base = (base_url or "https://ntfy.sh").strip().rstrip("/")
        if raw_topic.startswith(("http://", "https://")):
            parsed = urlparse(raw_topic)
            self.base_url = f"{parsed.scheme}://{parsed.netloc}"
            self.topic = parsed.path.strip("/")
        else:
            self.base_url = raw_base
            self.topic = raw_topic.strip("/")

    def is_configured(self) -> bool:
        return bool(self.topic)

    def build_payload(self, alert: DealAlert) -> dict[str, Any]:
        """Build ntfy JSON payload avoiding non-ASCII HTTP header issues."""
        w = alert.winner
        o = w.offer
        badges = get_highlight_badges(alert)
        badge_prefix = f"[{' + '.join(badges)}] " if badges else ""
        payload: dict[str, Any] = {
            "topic": self.topic,
            "title": f"{badge_prefix}Flight Deal €{w.true_total_eur:.2f}: {w.canonical_airline_name} ({o.origin} -> {o.destination})",
            "message": format_plain_text(alert),
            "priority": 5 if badges else 3,
        }
        if o.booking_url and o.booking_url.startswith("http"):
            payload["click"] = o.booking_url
            payload["actions"] = [
                {
                    "action": "view",
                    "label": "Book Flight Deal",
                    "url": o.booking_url,
                }
            ]
        return payload

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=6),
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError)),
        reraise=True,
    )
    def send_alert(self, alert: DealAlert) -> dict[str, Any]:
        if not self.is_configured():
            raise ValueError("ntfy topic must be configured.")
        url = f"{self.base_url}/"
        payload = self.build_payload(alert)
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(url, json=payload)
            if resp.status_code >= 500 or resp.status_code == 429:
                resp.raise_for_status()
            if resp.status_code >= 400:
                raise RuntimeError(f"ntfy API error {resp.status_code}: {resp.text}")
            return resp.json() if resp.content else {"ok": True}
