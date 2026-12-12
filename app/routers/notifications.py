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
from ..models import Notification, PushSubscription, User, UserNotification
from ..taxonomy import IMPORTANCE_LABELS, INCIDENT_TYPE_LABELS

router = APIRouter()


@router.get("/notifications")
async def notifications_page(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    rows = db.execute(
        select(UserNotification, Notification)
        .join(Notification, Notification.id == UserNotification.notification_id)
        .where(UserNotification.user_id == user.id)
        .order_by(Notification.created_at.desc())
        .limit(100)
    ).all()
    return render(
        request,
        "notifications.html",
        user,
        db,
        rows=rows,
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
