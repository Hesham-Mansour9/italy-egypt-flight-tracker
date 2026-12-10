"""Email/SMTP fallback notifier for flight deal alerts."""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from ..models import DealAlert
from .formatter import format_email_html, format_plain_text


class SmtpEmailNotifier:
    """Sends multipart plain-text + HTML deal alert emails via SMTP (STARTTLS or SSL)."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        from_email: str,
        to_email: str,
    ) -> None:
        self.host = host.strip()
        self.port = int(port)
        self.username = username.strip()
        self.password = password
        self.from_email = (from_email or username).strip()
        self.to_email = to_email.strip()

    def is_configured(self) -> bool:
        return bool(self.host and self.username and self.password and self.to_email)

    def send_alert(self, alert: DealAlert) -> None:
        if not self.is_configured():
            raise ValueError("SMTP credentials and recipient email must be configured.")

        w = alert.winner
        subject = (
            f"[Flight Deal €{w.true_total_eur:.2f}] {w.canonical_airline_name}: "
            f"{w.offer.origin} -> {w.offer.destination} ({w.offer.outbound_date})"
        )

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = self.from_email
        msg["To"] = self.to_email
        msg.set_content(format_plain_text(alert))
        msg.add_alternative(format_email_html(alert), subtype="html")

        if self.port == 465:
            with smtplib.SMTP_SSL(self.host, self.port, timeout=20) as server:
                server.login(self.username, self.password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(self.host, self.port, timeout=20) as server:
                server.starttls()
                server.login(self.username, self.password)
                server.send_message(msg)
