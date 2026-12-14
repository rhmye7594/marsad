"""Alerting: one central notification per incident, fanned out per account.

The specification asks for fast alerts on real incidents and explicitly not an
alert for every ordinary item, so only ``critical`` and ``urgent`` items create
notifications. Each account keeps its own read state and its own preferences.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import time
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .mailer import send_email
from .models import (
    Article,
    Incident,
    Notification,
    PushSubscription,
    User,
    UserNotification,
)
from .taxonomy import INCIDENT_TYPE_LABELS, IMPORTANCE_LABELS
from .tzutil import LIVE_WINDOW_HOURS, fmt_cairo, is_live

log = logging.getLogger("marsad.notify")

# One alert per incident per this many hours unless the item is a real update.
ALERT_WINDOW_HOURS = 6

# How long the push service keeps an undelivered alert for a phone that is off
# or asleep. Twelve hours covers a night; a zero TTL would drop it instead.
PUSH_TTL_SECONDS = 12 * 60 * 60

# The whole push step may add this much to one monitoring cycle. Devices are
# sent to one after another with a 10s timeout each, so a growing subscriber
# list could otherwise stretch a cycle; past the budget the rest wait for the
# next alert instead of holding the cycle open.
PUSH_BUDGET_SECONDS = 20


def _aware(value: Optional[dt.datetime]) -> Optional[dt.datetime]:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def build_notification(article: Article, incident: Optional[Incident], *, is_update: bool = False) -> Notification:
    type_label = INCIDENT_TYPE_LABELS.get(article.incident_type, "واقعة")
    place = article.governorate or article.location_text or article.water_body or "غير متاح"
    body_parts = [
        f"نوع الواقعة: {type_label}",
        f"المكان: {place}",
        f"تاريخ النشر: {fmt_cairo(article.published_at)}",
        f"المصدر: {article.outlet_name or 'غير متاح'}",
    ]
    return Notification(
        incident_id=incident.id if incident else None,
        article_id=article.id,
        level=article.importance,
        title=article.title,
        body="\n".join(body_parts),
        incident_type=article.incident_type,
        location_text=place,
        event_at=article.published_at,
        source_name=article.outlet_name,
        source_url=article.url,
        is_update=is_update,
    )


def _wants(user: User, notification: Notification) -> bool:
    if not user.is_active:
        return False
    if notification.level == "critical" and not user.notify_critical:
        return False
    if notification.level == "urgent" and not user.notify_urgent:
        return False
    if notification.level == "normal" and not user.notify_normal:
        return False
    categories = user.notify_categories or []
    if categories and notification.incident_type:
        # categories hold slugs; the incident type maps through the article
        return True
    return True


def fan_out(session: Session, notification: Notification, users: Iterable[User]) -> int:
    created = 0
    for user in users:
        if not _wants(user, notification):
            continue
        exists = session.scalar(
            select(UserNotification).where(
                UserNotification.user_id == user.id,
                UserNotification.notification_id == notification.id,
            )
        )
        if exists:
            continue
        session.add(UserNotification(user_id=user.id, notification_id=notification.id))
        created += 1
        # Email first and unchanged: the channel that already works must never
        # wait on a browser push or be lost because of one.
        if user.notify_email and user.email_verified:
            send_email_alert(user, notification)
        if user.notify_push:
            try:
                send_web_push(session, user, notification)
            except Exception as exc:  # pragma: no cover - defensive
                log.warning("push step failed for user %s: %s", user.id, exc)
    return created


def notify_for_article(
    session: Session,
    article: Article,
    incident: Optional[Incident],
    *,
    is_update: bool = False,
) -> Optional[Notification]:
    if article.importance not in ("critical", "urgent"):
        return None

    # An alert is only ever about something current. Feeds and news searches
    # hand back items from days or weeks ago, and those must never ring the
    # bell: they stay in the archive and in search, not in the alert list.
    if not is_live(article.published_at):
        log.info(
            "no alert for article %s: published %s, outside the %sh live window",
            article.id,
            article.published_at,
            LIVE_WINDOW_HOURS,
        )
        return None

    now = dt.datetime.now(dt.timezone.utc)
    if incident is not None:
        previous = session.scalars(
            select(Notification)
            .where(Notification.incident_id == incident.id)
            .order_by(Notification.created_at.desc())
            .limit(1)
        ).first()
        if previous is not None and not is_update:
            created = _aware(previous.created_at)
            if created and (now - created) < dt.timedelta(hours=ALERT_WINDOW_HOURS):
                return None

    notification = build_notification(article, incident, is_update=is_update)
    session.add(notification)
    session.flush()

    users = list(session.scalars(select(User).where(User.is_active.is_(True))))
    fan_out(session, notification, users)
    log.info("notification %s created for article %s (%s)", notification.id, article.id, article.importance)
    return notification


def send_email_alert(user: User, notification: Notification) -> bool:
    level = IMPORTANCE_LABELS.get(notification.level, notification.level)
    subject = f"[{level}] {notification.title}"[:180]
    body = (
        f"{notification.body}\n\n"
        f"رابط الخبر: {notification.source_url}\n"
        f"— منظومة الرصد البيئي والنهري"
    )
    return send_email(user.email, subject, body)


def push_payload(notification: Notification) -> dict:
    """The small JSON body the service worker turns into a notification."""
    url = f"/news/{notification.article_id}" if notification.article_id else "/notifications"
    return {
        "title": notification.title,
        "body": notification.body.split("\n")[0],
        "url": url,
        "level": notification.level,
    }


def send_push_payload(session: Session, user: User, payload: dict) -> tuple[int, int]:
    """Best-effort Web Push to every device saved for one account.

    Returns ``(sent, removed)``. It never raises: it runs inside the monitoring
    cycle, where a push problem must not stop ingestion or the email alert.
    A subscription the push service reports as gone (404/410) is deleted.
    """
    if not settings.push_enabled:
        return 0, 0
    subscriptions = list(
        session.scalars(select(PushSubscription).where(PushSubscription.user_id == user.id))
    )
    if not subscriptions:
        return 0, 0
    try:
        from pywebpush import webpush  # type: ignore
    except Exception:  # pragma: no cover - optional dependency
        log.info("pywebpush not installed; skipping push for user %s", user.id)
        return 0, 0

    data = json.dumps(payload, ensure_ascii=False)
    sent = removed = 0
    deadline = time.monotonic() + PUSH_BUDGET_SECONDS
    for sub in subscriptions:
        if time.monotonic() > deadline:
            log.warning(
                "push: %ss budget reached, %s device(s) left for the next alert",
                PUSH_BUDGET_SECONDS,
                len(subscriptions) - sent - removed,
            )
            break
        try:
            webpush(
                subscription_info={
                    "endpoint": sub.endpoint,
                    "keys": {"p256dh": sub.p256dh, "auth": sub.auth},
                },
                data=data,
                vapid_private_key=settings.vapid_private_key,
                vapid_claims={"sub": settings.vapid_subject},
                timeout=10,
                # A 12-hour TTL lets the push service hold the alert while the
                # phone is off or asleep instead of dropping it (TTL 0 drops).
                ttl=PUSH_TTL_SECONDS,
            )
            sent += 1
        except Exception as exc:  # pragma: no cover - external service
            status = getattr(getattr(exc, "response", None), "status_code", None)
            text = str(exc)
            log.warning("push failed for subscription %s: %s", sub.id, text)
            if status in (404, 410) or "410" in text or "404" in text:
                session.delete(sub)
                removed += 1
    log.info(
        "push: sent %s of %s device(s) for user %s, removed %s",
        sent,
        len(subscriptions),
        user.id,
        removed,
    )
    return sent, removed


def send_web_push(session: Session, user: User, notification: Notification) -> int:
    """Best-effort Web Push. Silently skipped when VAPID keys are absent."""
    sent, _removed = send_push_payload(session, user, push_payload(notification))
    return sent
