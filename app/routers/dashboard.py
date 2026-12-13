"""The main dashboard."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..db import get_db
from ..deps import require_user, render
from ..models import Article, Notification, User
from ..tzutil import live_window_start
from ..stats import (
    by_category,
    by_governorate,
    daily_counts,
    engine_status,
    headline_counts,
    recent_articles,
    top_keywords,
    top_sources,
)

router = APIRouter()


@router.get("/")
async def dashboard(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    counts = headline_counts(db)
    latest = recent_articles(db, limit=8)
    latest_critical = recent_articles(db, limit=5, importance="critical")
    # latest alerts about articles that are still inside the live window
    notifications = list(
        db.scalars(
            select(Notification)
            .outerjoin(Article, Article.id == Notification.article_id)
            .where(func.coalesce(Article.published_at, Notification.event_at) >= live_window_start())
            .order_by(Notification.created_at.desc())
            .limit(6)
        )
    )
    return render(
        request,
        "dashboard.html",
        user,
        db,
        counts=counts,
        latest=latest,
        latest_critical=latest_critical,
        notifications=notifications,
        engine=engine_status(db),
        cat_chart=by_category(db),
        gov_chart=by_governorate(db),
        daily=daily_counts(db, 14),
        keywords_chart=top_keywords(db),
        sources_chart=top_sources(db),
        active_page="dashboard",
    )
