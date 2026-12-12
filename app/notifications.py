"""Alerting: one central notification per incident, fanned out per account.

The specification asks for fast alerts on real incidents and explicitly not an
alert for every ordinary item, so only ``critical`` and ``urgent`` items create
notifications. Each account keeps its own read state and its own preferences.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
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
from .tzutil import fmt_cairo

log = logging.getLogger("marsad.notify")

# One alert per incident per this many hours unless the item is a real update.
ALERT_WINDOW_HOURS = 6


def _aware(value: Optional[dt.datetime]) -> Optional[dt.datetime]:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=dt.timezone.utc)


def within_live_window(article: Article) -> bool:
    """An alert is only ever raised for an article published inside the live window."""
    published = article.published_at
    if published is None:
        return False
    if published.tzinfo is None:
        published = published.replace(tzinfo=dt.timezone.utc)
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=settings.max_article_age_hours)
    return published >= cutoff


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
        if user.notify_push:
            send_web_push(session, user, notification)
        if user.notify_email and user.email_verified:
            send_email_alert(user, notification)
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
    if getattr(article, "is_archived", False) or not within_live_window(article):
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


def send_web_push(session: Session, user: User, notification: Notification) -> int:
    """Best-effort Web Push. Silently skipped when VAPID keys are absent."""
    if not settings.push_enabled:
        return 0
    subscriptions = list(session.scalars(select(PushSubscription).where(PushSubscription.user_id == user.id)))
    if not subscriptions:
        return 0
    try:
        from pywebpush import webpush  # type: ignore
    except Exception:  # pragma: no cover - optional dependency
        log.info("pywebpush not installed; skipping push for user %s", user.id)
        return 0

    payload = json.dumps(
        {
            "title": notification.title,
            "body": notification.body.split("\n")[0],
            "url": f"/news/{notification.article_id}",
            "level": notification.level,
        },
        ensure_ascii=False,
    )
    sent = 0
    for sub in subscriptions:
        try:
            webpush(
                subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}},
                data=payload,
                vapid_private_key=settings.vapid_private_key,
                vapid_claims={"sub": settings.vapid_subject},
            )
            sent += 1
        except Exception as exc:  # pragma: no cover - external service
            log.warning("push failed for subscription %s: %s", sub.id, exc)
            if "410" in str(exc) or "404" in str(exc):
                session.delete(sub)
    return sent
