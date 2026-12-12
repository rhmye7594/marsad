"""Small JSON endpoints used by the interface (polling, live counters)."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import get_current_user, require_role, require_user
from ..models import Article, Notification, User, UserNotification
from ..stats import engine_status, headline_counts

router = APIRouter(prefix="/api")


@router.get("/stats")
async def stats(user: User = Depends(require_user), db: Session = Depends(get_db)):
    counts = headline_counts(db)
    counts.pop("last_source_update", None)
    return {"counts": counts, "engine": engine_status(db)}


@router.get("/notifications/unread")
async def unread(user: User = Depends(require_user), db: Session = Depends(get_db)):
    total = db.scalar(
        select(func.count()).select_from(UserNotification).where(UserNotification.user_id == user.id, UserNotification.is_read.is_(False))
    )
    latest = db.scalars(
        select(Notification).join(UserNotification, UserNotification.notification_id == Notification.id)
        .where(UserNotification.user_id == user.id, UserNotification.is_read.is_(False))
        .order_by(Notification.created_at.desc())
        .limit(5)
    )
    return {
        "unread": total or 0,
        "items": [
            {
                "id": n.id,
                "title": n.title,
                "level": n.level,
                "created_at": n.created_at.isoformat(),
                "url": f"/news/{n.article_id}" if n.article_id else "/notifications",
            }
            for n in latest
        ],
    }


@router.post("/ingest/run")
async def ingest_run(request: Request, user: User = Depends(require_role("super_admin"))):
    from ..scheduler import scheduler

    return {"result": scheduler.run_once(trigger="api")}
