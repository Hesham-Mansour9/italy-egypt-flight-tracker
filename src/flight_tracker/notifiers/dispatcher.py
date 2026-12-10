"""Notification dispatcher: primary Telegram channel with automatic SMTP fallback."""

from __future__ import annotations

import logging

from ..models import DealAlert
from .email_smtp import SmtpEmailNotifier
from .telegram import TelegramNotifier

logger = logging.getLogger(__name__)


class NotificationDispatcher:
    """Delivers deal alerts via Telegram first and falls back to Email/SMTP on failure."""

    def __init__(
        self,
        telegram: TelegramNotifier,
        email: SmtpEmailNotifier,
        always_send_email: bool = False,
    ) -> None:
        self.telegram = telegram
        self.email = email
        self.always_send_email = always_send_email

    def dispatch(self, alert: DealAlert, dry_run: bool = False) -> list[str]:
        """Deliver alert and return list of channels used (e.g. ['telegram'], ['email_smtp'], ['dry_run'])."""
        if dry_run:
            return ["dry_run"]

        channels_used: list[str] = []
        telegram_ok = False

        if self.telegram.is_configured():
            try:
                self.telegram.send_alert(alert)
                channels_used.append("telegram")
                telegram_ok = True
            except Exception as exc:
                logger.error("Telegram delivery failed (%s); falling back to SMTP email.", exc)
        else:
            logger.info("Telegram not configured; checking SMTP fallback.")

        if (not telegram_ok or self.always_send_email) and self.email.is_configured():
            try:
                self.email.send_alert(alert)
                channels_used.append("email_smtp")
            except Exception as exc:
                logger.error("SMTP fallback delivery failed: %s", exc)

        return channels_used
