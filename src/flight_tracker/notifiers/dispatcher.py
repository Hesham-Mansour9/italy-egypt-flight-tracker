"""Notification dispatcher: Telegram + ntfy.sh primary channels with SMTP fallback."""

from __future__ import annotations

import logging
import os

from ..models import DealAlert
from .email_smtp import SmtpEmailNotifier
from .ntfy import NtfyNotifier
from .telegram import TelegramNotifier

logger = logging.getLogger(__name__)


class NotificationDispatcher:
    """Delivers deal alerts via Telegram and ntfy.sh, falling back to Email/SMTP if needed."""

    def __init__(
        self,
        telegram: TelegramNotifier,
        email: SmtpEmailNotifier,
        ntfy: NtfyNotifier | None = None,
        always_send_email: bool = False,
    ) -> None:
        self.telegram = telegram
        self.email = email
        self.ntfy = ntfy if ntfy is not None else NtfyNotifier(os.environ.get("NTFY_TOPIC", ""))
        self.always_send_email = always_send_email

    def dispatch(self, alert: DealAlert, dry_run: bool = False) -> list[str]:
        """Deliver alert and return list of channels used (e.g. ['telegram', 'ntfy'], ['email_smtp'], ['dry_run'])."""
        if dry_run:
            return ["dry_run"]

        channels_used: list[str] = []
        primary_ok = False

        if self.telegram.is_configured():
            try:
                self.telegram.send_alert(alert)
                channels_used.append("telegram")
                primary_ok = True
            except Exception as exc:
                logger.error("Telegram delivery failed (%s).", exc)
        else:
            logger.info("Telegram not configured.")

        if self.ntfy.is_configured():
            try:
                self.ntfy.send_alert(alert)
                channels_used.append("ntfy")
                primary_ok = True
            except Exception as exc:
                logger.error("ntfy.sh delivery failed (%s).", exc)
        else:
            logger.debug("ntfy.sh topic not configured.")

        if (not primary_ok or self.always_send_email) and self.email.is_configured():
            try:
                self.email.send_alert(alert)
                channels_used.append("email_smtp")
            except Exception as exc:
                logger.error("SMTP fallback delivery failed: %s", exc)

        return channels_used
