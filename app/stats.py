"""Aggregations for the dashboard. All numbers come from the database."""
from __future__ import annotations

import datetime as dt
import json
from typing import Optional

from sqlalchemy import String, cast, func, select
from sqlalchemy.orm import Session

from .models import (
    Article,
    ArticleKeyword,
    Keyword,
    Notification,
    Source,
    SystemState,
)
from .taxonomy import CATEGORY_LABELS, GOVERNORATES, INCIDENT_TYPE_LABELS
from .search import live_condition
from .tzutil import CAIRO_TZ, cairo_day_start

DROWNING_SLUGS = {"drowning_rescue", "bodies_found", "boat_capsize"}
VIOLATION_SLUGS = {
    "nile_encroachment",
    "canal_encroachment",
    "fishing_violations",
    "fishermen_arrests",
    "fertilizer",
    "vet_drugs",
    "pollution",
    "fish_dieoff",
}
LAKE_SLUGS = {"lakes_incidents", "lake_burullus", "lake_idku", "lake_maryut", "lake_qarun", "lake_nasser"}


def _category_condition(slugs: set[str]):
    conditions = [cast(Article.categories, String).like(f'%"{slug}"%') for slug in slugs]
    from sqlalchemy import or_

    return or_(*conditions)


def _base():
    """Count of current news: not a duplicate, published inside the live window."""
    return select(func.count()).select_from(Article).where(Article.is_duplicate.is_(False), live_condition())


def headline_counts(session: Session) -> dict:
    day_start = cairo_day_start()
    total = session.scalar(_base()) or 0
    # "today" counts articles *published* today, in Cairo time
    today = session.scalar(_base().where(Article.published_at >= day_start)) or 0
    critical = session.scalar(_base().where(Article.importance == "critical")) or 0
    urgent = session.scalar(_base().where(Article.importance == "urgent")) or 0
    drowning = session.scalar(_base().where(_category_condition(DROWNING_SLUGS))) or 0
    violations = session.scalar(_base().where(_category_condition(VIOLATION_SLUGS))) or 0
    lakes = session.scalar(_base().where(_category_condition(LAKE_SLUGS))) or 0
    incidents = session.scalar(
        select(func.count()).select_from(Article).where(
            Article.incident_id.is_not(None), Article.is_duplicate.is_(False), live_condition()
        )
    ) or 0
    pending = session.scalar(_base().where(Article.review_state == "pending")) or 0
    sources_active = session.scalar(select(func.count()).select_from(Source).where(Source.is_active.is_(True), Source.consecutive_failures == 0)) or 0
    sources_down = session.scalar(select(func.count()).select_from(Source).where(Source.is_active.is_(True), Source.consecutive_failures > 0)) or 0
    sources_total = session.scalar(select(func.count()).select_from(Source)) or 0
    last_source_update = session.scalar(select(func.max(Source.last_success_at)))
    notifications = session.scalar(select(func.count()).select_from(Notification)) or 0
    return {
        "total": total,
        "today": today,
        "critical": critical,
        "urgent": urgent,
        "drowning": drowning,
        "violations": violations,
        "lakes": lakes,
        "incidents": incidents,
        "pending_review": pending,
        "sources_active": sources_active,
        "sources_down": sources_down,
        "sources_total": sources_total,
        "last_source_update": last_source_update,
        "notifications": notifications,
    }


def engine_status(session: Session) -> dict:
    def value(key: str) -> Optional[str]:
        row = session.get(SystemState, key)
        return row.value if row else None

    stats_raw = value("last_cycle_stats")
    try:
        stats = json.loads(stats_raw) if stats_raw else {}
    except json.JSONDecodeError:
        stats = {}
    return {
        "enabled": (value("monitor_enabled") or "true") != "false",
        "last_cycle_at": value("last_cycle_at"),
        "last_trigger": value("last_cycle_trigger"),
        "stats": stats,
    }


def by_category(session: Session, limit: int = 8) -> list[dict]:
    rows = session.execute(
        select(func.jsonb_array_elements_text(Article.categories).label("slug"), func.count())
        .where(Article.is_duplicate.is_(False), live_condition())
        .group_by("slug")
        .order_by(func.count().desc())
        .limit(limit)
    ).all()
    return [{"label": CATEGORY_LABELS.get(slug, slug), "value": count} for slug, count in rows]


def by_governorate(session: Session, limit: int = 8) -> list[dict]:
    rows = session.execute(
        select(Article.governorate, func.count())
        .where(Article.is_duplicate.is_(False), Article.governorate.is_not(None), live_condition())
        .group_by(Article.governorate)
        .order_by(func.count().desc())
        .limit(limit)
    ).all()
    return [{"label": name, "value": count} for name, count in rows]


def by_type(session: Session, limit: int = 8) -> list[dict]:
    rows = session.execute(
        select(Article.incident_type, func.count())
        .where(Article.is_duplicate.is_(False), live_condition())
        .group_by(Article.incident_type)
        .order_by(func.count().desc())
        .limit(limit)
    ).all()
    return [{"label": INCIDENT_TYPE_LABELS.get(slug, slug), "value": count} for slug, count in rows]


def daily_counts(session: Session, days: int = 14) -> list[dict]:
    start = cairo_day_start(days - 1)
    rows = session.execute(
        select(func.date_trunc("day", Article.published_at).label("day"), func.count())
        .where(Article.is_duplicate.is_(False), Article.published_at >= start)
        .group_by("day")
        .order_by("day")
    ).all()
    counted = {row[0].date(): row[1] for row in rows}
    out = []
    for offset in range(days):
        day = (start + dt.timedelta(days=offset)).date()
        out.append({"date": day.isoformat(), "label": day.strftime("%d/%m"), "value": counted.get(day, 0)})
    return out


def top_keywords(session: Session, limit: int = 8) -> list[dict]:
    rows = session.execute(
        select(Keyword.term, func.count(ArticleKeyword.id).label("hits"))
        .join(ArticleKeyword, ArticleKeyword.keyword_id == Keyword.id)
        .join(Article, Article.id == ArticleKeyword.article_id)
        .where(live_condition())
        .group_by(Keyword.term)
        .order_by(func.count(ArticleKeyword.id).desc())
        .limit(limit)
    ).all()
    return [{"label": term, "value": hits} for term, hits in rows]


def top_sources(session: Session, limit: int = 8) -> list[dict]:
    rows = session.execute(
        select(Article.outlet_name, func.count())
        .where(Article.is_duplicate.is_(False), Article.outlet_name != "", live_condition())
        .group_by(Article.outlet_name)
        .order_by(func.count().desc())
        .limit(limit)
    ).all()
    return [{"label": name or "غير متاح", "value": count} for name, count in rows]


def recent_articles(session: Session, limit: int = 8, importance: Optional[str] = None) -> list[Article]:
    stmt = select(Article).where(Article.is_duplicate.is_(False), live_condition())
    if importance:
        stmt = stmt.where(Article.importance == importance)
    stmt = stmt.order_by(Article.published_at.desc().nullslast()).limit(limit)
    return list(session.scalars(stmt))
