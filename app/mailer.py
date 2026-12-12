"""Outgoing email. Without SMTP configured every message is written to a log
file so the operator can still read verification and reset links locally."""
from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from email.utils import formataddr, parseaddr

from .config import settings

log = logging.getLogger("marsad.mail")

# SMTP can also be configured at runtime from the database (SystemState), so a
# host whose environment variables are hard to edit can still send mail.
_DB_KEYS = {
    "resend_api_key": "RESEND_API_KEY",
    "smtp_host": "SMTP_HOST",
    "smtp_port": "SMTP_PORT",
    "smtp_user": "SMTP_USER",
    "smtp_password": "SMTP_PASSWORD",
    "smtp_from": "SMTP_FROM",
    "smtp_tls": "SMTP_TLS",
}
_runtime_cache: dict[str, str] | None = None


def _runtime_smtp() -> dict[str, str]:
    global _runtime_cache
    if _runtime_cache is not None:
        return _runtime_cache
    values: dict[str, str] = {}
    try:
        from sqlalchemy import select

        from .db import SessionLocal
        from .models import SystemState

        with SessionLocal() as session:
            rows = session.scalars(
                select(SystemState).where(SystemState.key.in_(tuple(f"mail.{k}" for k in _DB_KEYS)))
            )
            for row in rows:
                values[row.key.split(".", 1)[1]] = row.value or ""
    except Exception:  # database not ready yet: fall back to the environment
        values = {}
    _runtime_cache = values
    return values


def smtp_config() -> dict[str, str]:
    """Environment wins; the database fills anything the environment lacks."""
    runtime = _runtime_smtp()
    cfg = {
        "api_key": os.environ.get("RESEND_API_KEY", "") or runtime.get("resend_api_key", ""),
        "host": settings.smtp_host or runtime.get("smtp_host", ""),
        "port": str(settings.smtp_port) if settings.smtp_host else (runtime.get("smtp_port") or str(settings.smtp_port)),
        "user": settings.smtp_user or runtime.get("smtp_user", ""),
        "password": settings.smtp_password or runtime.get("smtp_password", ""),
        "sender": settings.smtp_from if settings.smtp_host else (runtime.get("smtp_from") or settings.smtp_from),
        "tls": (str(settings.smtp_tls) if settings.smtp_host else runtime.get("smtp_tls", "true")),
    }
    return cfg


def _send_via_api(cfg: dict[str, str], to: str, subject: str, body: str) -> bool:
    """HTTPS delivery (Resend API): works on hosts that block outbound SMTP."""
    import httpx

    sender = parseaddr(cfg["sender"])[1] or cfg["sender"]
    try:
        response = httpx.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {cfg['api_key']}", "Content-Type": "application/json"},
            json={"from": sender, "to": [to], "subject": subject, "text": body},
            timeout=20,
        )
        if response.status_code >= 400:
            log.error("Resend API error %s: %s", response.status_code, response.text[:300])
            return False
        return True
    except Exception as exc:  # pragma: no cover - external service
        log.error("Resend API request failed: %s", exc)
        return False


def send_email(to: str, subject: str, body: str) -> bool:
    cfg = smtp_config()
    if cfg["api_key"]:
        return _send_via_api(cfg, to, subject, body)
    if not cfg["host"]:
        log.warning("SMTP not configured; email to %s kept in data/logs/mail.log", to)
        with (settings.logs_dir / "mail.log").open("a", encoding="utf-8") as fh:
            fh.write(f"\n=== TO: {to}\nSUBJECT: {subject}\n\n{body}\n")
        return False

    message = EmailMessage()
    name, address = parseaddr(cfg["sender"])
    message["From"] = formataddr((name or "منظومة الرصد", address))
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)

    try:
        with smtplib.SMTP(cfg["host"], int(cfg["port"] or 587), timeout=20) as smtp:
            if str(cfg["tls"]).lower() not in {"0", "false", "no"}:
                smtp.starttls()
            if cfg["user"]:
                smtp.login(cfg["user"], cfg["password"])
            smtp.send_message(message)
        return True
    except Exception as exc:  # pragma: no cover - depends on external server
        log.error("SMTP send failed: %s", exc)
        return False
