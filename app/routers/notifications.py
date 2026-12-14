"""Notification centre: per-user feed, read state, browser push subscription."""
from __future__ import annotations

import datetime as dt
import json

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..deps import render, require_user
from ..models import Article, Notification, PushSubscription, User, UserNotification
from ..taxonomy import IMPORTANCE_LABELS, INCIDENT_TYPE_LABELS
from ..tzutil import is_live

router = APIRouter()


@router.get("/notifications")
async def notifications_page(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    rows = db.execute(
        select(UserNotification, Notification, Article.published_at)
        .join(Notification, Notification.id == UserNotification.notification_id)
        .outerjoin(Article, Article.id == Notification.article_id)
        .where(UserNotification.user_id == user.id)
        .order_by(Notification.created_at.desc())
        .limit(200)
    ).all()

    # An alert about an article outside the live window is history. It is kept,
    # and shown as archived, but it never sits in the list as if it were current.
    current, archived = [], []
    for user_notification, notification, published_at in rows:
        stamp = published_at if published_at is not None else notification.event_at
        bucket = current if is_live(stamp) else archived
        bucket.append((user_notification, notification, stamp))

    return render(
        request,
        "notifications.html",
        user,
        db,
        rows=current,
        archived=archived,
        importance_labels=IMPORTANCE_LABELS,
        type_labels=INCIDENT_TYPE_LABELS,
        push_public_key=settings.vapid_public_key,
        active_page="notifications",
    )


@router.post("/notifications/read")
async def mark_read(request: Request, notification_id: str = Form(""), user: User = Depends(require_user), db: Session = Depends(get_db)):
    stmt = update(UserNotification).where(UserNotification.user_id == user.id)
    if notification_id.isdigit():
        stmt = stmt.where(UserNotification.notification_id == int(notification_id))
    else:
        stmt = stmt.where(UserNotification.is_read.is_(False))
    db.execute(stmt.values(is_read=True, read_at=dt.datetime.now(dt.timezone.utc)))
    db.commit()
    return RedirectResponse(request.headers.get("referer") or "/notifications", status_code=303)


@router.post("/api/push/subscribe")
async def push_subscribe(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    payload = await request.json()
    endpoint = payload.get("endpoint")
    keys = payload.get("keys") or {}
    if not endpoint or not keys.get("p256dh") or not keys.get("auth"):
        return JSONResponse({"ok": False, "error": "بيانات اشتراك غير مكتملة"}, status_code=400)
    existing = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == endpoint))
    if existing:
        existing.user_id = user.id
        existing.p256dh = keys["p256dh"]
        existing.auth = keys["auth"]
    else:
        db.add(
            PushSubscription(
                user_id=user.id, endpoint=endpoint, p256dh=keys["p256dh"], auth=keys["auth"]
            )
        )
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/api/push/test")
async def push_test(user: User = Depends(require_user), db: Session = Depends(get_db)):
    """Send one test notification to this account's saved devices.

    Lets a person confirm the phone is really registered without waiting for a
    live incident. Sends only to the caller's own subscriptions.
    """
    if not settings.push_enabled:
        return JSONResponse({"ok": False, "error": "الإشعارات غير مهيّأة على الخادم بعد"}, status_code=400)

    from ..notifications import send_push_payload

    payload = {
        "title": "إشعار تجريبي من منظومة الرصد",
        "body": "لو الرسالة دي وصلتك، يبقى التنبيهات شغالة على الفون ده.",
        "url": "/notifications",
        "level": "normal",
    }
    sent, removed = send_push_payload(db, user, payload)
    if removed:
        db.commit()
    return JSONResponse({"ok": sent > 0, "sent": sent, "removed": removed})
