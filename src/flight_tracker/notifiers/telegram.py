"""Telegram Bot API alert sender."""

from __future__ import annotations

import time

import httpx
from tenacity import retry, retry_if_exception_type, stop_after_attempt, wait_exponential

from ..models import DealAlert
from .formatter import format_telegram_html


class TelegramNotifier:
    """Sends HTML-formatted flight deal alerts to a Telegram chat via Bot API."""

    def __init__(self, bot_token: str, chat_id: str) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = chat_id.strip()

    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=6),
        retry=retry_if_exception_type((httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError)),
        reraise=True,
    )
    def send_raw_message(self, html_text: str, disable_notification: bool = False) -> dict:
        if not self.is_configured():
            raise ValueError("Telegram bot_token and chat_id must be configured.")
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": html_text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": disable_notification,
        }
        with httpx.Client(timeout=20.0) as client:
            resp = client.post(url, json=payload)
            if resp.status_code == 429:
                retry_after = 3
                try:
                    retry_after = int(resp.json().get("parameters", {}).get("retry_after", 3))
                except Exception:
                    pass
                time.sleep(min(max(1, retry_after), 15))
                resp.raise_for_status()
            if resp.status_code >= 500:
                resp.raise_for_status()
            if resp.status_code >= 400:
                raise RuntimeError(f"Telegram API error {resp.status_code}: {resp.text}")
            time.sleep(0.35)
            return resp.json()

    def send_alert(self, alert: DealAlert) -> dict:
        return self.send_raw_message(format_telegram_html(alert))
