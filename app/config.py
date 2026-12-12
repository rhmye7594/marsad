"""Application settings, loaded from environment / .env file."""
from __future__ import annotations

import os
import pathlib
import secrets

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent


def _load_env(path: pathlib.Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


_load_env(BASE_DIR / ".env")


def _bool(name: str, default: bool = False) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


class Settings:
    base_dir = BASE_DIR

    database_url: str = os.environ.get(
        "DATABASE_URL", "postgresql+psycopg2://marsad:marsad@127.0.0.1:5432/marsad"
    )
    secret_key: str = os.environ.get("SECRET_KEY") or secrets.token_urlsafe(32)
    base_url: str = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")

    ingest_interval_seconds: int = _int("INGEST_INTERVAL_SECONDS", 900)
    ingest_on_startup: bool = _bool("INGEST_ON_STARTUP", True)
    max_items_per_feed: int = _int("MAX_ITEMS_PER_FEED", 60)
    host_min_delay_seconds: float = float(os.environ.get("HOST_MIN_DELAY_SECONDS", "3"))
    crawler_user_agent: str = os.environ.get(
        "CRAWLER_USER_AGENT",
        "MarsadBot/1.0 (+monitoring of public news; contact: admin@example.org)",
    )
    fetch_article_text: bool = _bool("FETCH_ARTICLE_TEXT", False)
    # Reading the publication date from the article page itself (see
    # app/ingest/pubdate.py). Capped per cycle so one run stays inside the
    # scheduled job's time budget; the backfill command catches the rest.
    date_lookup_enabled: bool = _bool("DATE_LOOKUP_ENABLED", True)
    date_lookup_max_per_cycle: int = _int("DATE_LOOKUP_MAX_PER_CYCLE", 25)
    # Only news published inside this window is live news. Older items that an
    # aggregator hands us are stored as archive, never as part of the feed.
    max_article_age_hours: int = _int("MAX_ARTICLE_AGE_HOURS", 24)
    date_lookup_timeout: float = float(os.environ.get("DATE_LOOKUP_TIMEOUT", "15"))
    http_timeout: float = float(os.environ.get("HTTP_TIMEOUT", "20"))

    smtp_host: str = os.environ.get("SMTP_HOST", "")
    smtp_port: int = _int("SMTP_PORT", 587)
    smtp_user: str = os.environ.get("SMTP_USER", "")
    smtp_password: str = os.environ.get("SMTP_PASSWORD", "")
    smtp_from: str = os.environ.get("SMTP_FROM", "منظومة الرصد <no-reply@example.org>")
    smtp_tls: bool = _bool("SMTP_TLS", True)

    vapid_public_key: str = os.environ.get("VAPID_PUBLIC_KEY", "")
    vapid_private_key: str = os.environ.get("VAPID_PRIVATE_KEY", "")
    vapid_subject: str = os.environ.get("VAPID_SUBJECT", "mailto:admin@example.org")

    backup_hour: int = _int("BACKUP_HOUR", 3)
    backup_keep: int = _int("BACKUP_KEEP", 7)

    session_cookie: str = "marsad_session"
    session_cookie_secure: bool = _bool("SESSION_COOKIE_SECURE", False)
    session_lifetime_days: int = _int("SESSION_LIFETIME_DAYS", 14)

    # thresholds used by the classification / dedup engines
    relevance_threshold: float = float(os.environ.get("RELEVANCE_THRESHOLD", "0.30"))
    dedup_title_threshold: float = float(os.environ.get("DEDUP_TITLE_THRESHOLD", "0.62"))

    @property
    def email_enabled(self) -> bool:
        if self.smtp_host:
            return True
        try:
            from .mailer import smtp_config

            cfg = smtp_config()
            return bool(cfg["host"] or cfg.get("api_key"))
        except Exception:
            return False

    @property
    def push_enabled(self) -> bool:
        return bool(self.vapid_public_key and self.vapid_private_key)

    @property
    def logs_dir(self) -> pathlib.Path:
        path = BASE_DIR / "data" / "logs"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def backups_dir(self) -> pathlib.Path:
        path = BASE_DIR / "data" / "backups"
        path.mkdir(parents=True, exist_ok=True)
        return path


settings = Settings()
