"""Outgoing email. Without SMTP configured every message is written to a log
file so the operator can still read verification and reset links locally."""
from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

from .config import settings

log = logging.getLogger("marsad.mail")


def send_email(to: str, subject: str, body: str) -> bool:
    if not settings.email_enabled:
        log.warning("SMTP not configured; email to %s kept in data/logs/mail.log", to)
        with (settings.logs_dir / "mail.log").open("a", encoding="utf-8") as fh:
            fh.write(f"\n=== TO: {to}\nSUBJECT: {subject}\n\n{body}\n")
        return False

    message = EmailMessage()
    name, address = parseaddr(settings.smtp_from)
    message["From"] = formataddr((name or "منظومة الرصد", address))
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)

    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
            if settings.smtp_tls:
                smtp.starttls()
            if settings.smtp_user:
                smtp.login(settings.smtp_user, settings.smtp_password)
            smtp.send_message(message)
        return True
    except Exception as exc:  # pragma: no cover - depends on external server
        log.error("SMTP send failed: %s", exc)
        return False
