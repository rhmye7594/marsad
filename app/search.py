"""Fast internal search over the stored articles.

Uses PostgreSQL full-text search on the normalised ``search_text`` column
(GIN indexed) plus a trigram fallback for short or misspelled queries, and
combines every filter in one SQL statement so paging stays cheap.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Optional

from sqlalchemy import String, and_, cast, func, or_, select, text
from sqlalchemy.orm import Session

from .arabic import normalize, search_tokens
from .tzutil import CAIRO_TZ, cairo_now, live_window_start
from .models import Article, Source, UserArticleState
from .taxonomy import GOVERNORATES

PERIODS = {
    "today": ("اليوم", 0),
    "24h": ("آخر 24 ساعة", 1),
    "3d": ("آخر 3 أيام", 3),
    "week": ("آخر أسبوع", 7),
    "month": ("آخر شهر", 30),
    "all": ("كل الفترات", None),
}


@dataclass
class SearchParams:
    q: str = ""
    period: str = "all"
    date_from: Optional[dt.date] = None
    date_to: Optional[dt.date] = None
    category: str = ""
    categories: list[str] = field(default_factory=list)
    incident_type: str = ""
    governorate: str = ""
    source_id: Optional[int] = None
    outlet: str = ""
    importance: str = ""
    review_state: str = ""
    page: int = 1
    per_page: int = 20
    sort: str = "published"
    include_duplicates: bool = False
    only_saved: bool = False
    only_unread: bool = False
    user_id: Optional[int] = None

    @property
    def asks_for_history(self) -> bool:
        """True when the user explicitly asked for a period outside the window.

        The list is a 24-hour list by default. A date range, or a period longer
        than the window, is a deliberate request for the archive, and is shown
        as such.
        """
        if self.date_from or self.date_to:
            return True
        return self.period not in ("all", "today", "24h")

    def as_filters(self) -> dict:
        """The filters as a plain, storable dict.

        ``date_from`` and ``date_to`` are ``datetime.date`` objects, which
        ``json`` refuses, so every value is converted to something a JSONB
        column accepts before it is stored in the search log.
        """
        data = {k: v for k, v in self.__dict__.items() if v not in (None, "", 0, []) and k != "per_page"}
        return {k: json_safe(v) for k, v in data.items()}


def json_safe(value):
    """Return ``value`` as something ``json.dumps`` can serialise.

    Dates and datetimes become ISO strings; lists and dicts are converted
    element by element. Anything else is returned unchanged.
    """
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    return value


def _period_bounds(period: str, tz: dt.tzinfo = CAIRO_TZ) -> tuple[Optional[dt.datetime], Optional[dt.datetime]]:
    """Period filters work on the publication date, in Cairo time."""
    now = cairo_now()
    if period == "today":
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        return start, None
    if period in PERIODS and PERIODS[period][1]:
        days = PERIODS[period][1]
        return now - dt.timedelta(days=days), None
    return None, None


def live_condition():
    """SQL condition for "published inside the live window" (or undated)."""
    return or_(Article.published_at.is_(None), Article.published_at >= live_window_start())


def build_statement(params: SearchParams):
    stmt = select(Article).where(Article.is_duplicate.is_(False))
    if params.include_duplicates:
        stmt = select(Article)

    # Nothing outside the window is presented as current news.
    if not params.asks_for_history:
        stmt = stmt.where(live_condition())

    start, _ = _period_bounds(params.period)
    if start:
        stmt = stmt.where(Article.published_at >= start)
    if params.date_from:
        stmt = stmt.where(Article.published_at >= dt.datetime.combine(params.date_from, dt.time.min, tzinfo=CAIRO_TZ))
    if params.date_to:
        stmt = stmt.where(
            Article.published_at < dt.datetime.combine(params.date_to + dt.timedelta(days=1), dt.time.min, tzinfo=CAIRO_TZ)
        )
    if params.category:
        stmt = stmt.where(cast(Article.categories, String).like(f'%"{params.category}"%'))
    if params.categories:
        stmt = stmt.where(
            or_(*[cast(Article.categories, String).like(f'%"{slug}"%') for slug in params.categories])
        )
    if params.incident_type:
        stmt = stmt.where(Article.incident_type == params.incident_type)
    if params.governorate:
        stmt = stmt.where(Article.governorate == params.governorate)
    if params.source_id:
        stmt = stmt.where(Article.source_id == params.source_id)
    if params.outlet:
        stmt = stmt.where(Article.outlet_name.ilike(f"%{params.outlet}%"))
    if params.importance:
        stmt = stmt.where(Article.importance == params.importance)
    if params.review_state:
        stmt = stmt.where(Article.review_state == params.review_state)

    if params.q:
        norm = normalize(params.q)
        words = search_tokens(params.q)
        clauses = []
        if words:
            tsquery = " & ".join(words)
            clauses.append(
                text("to_tsvector('simple', coalesce(articles.search_text,'')) @@ to_tsquery('simple', :tsq)").bindparams(tsq=tsquery)
            )
        if norm:
            clauses.append(Article.search_text.ilike(f"%{norm}%"))
            clauses.append(Article.title.ilike(f"%{params.q.strip()}%"))
        stmt = stmt.where(or_(*clauses))

    if params.user_id and (params.only_saved or params.only_unread):
        state = UserArticleState
        sub = select(state.article_id).where(state.user_id == params.user_id)
        if params.only_saved:
            sub = sub.where(state.is_saved.is_(True))
        if params.only_unread:
            sub = sub.where(state.is_read.is_(False))
        stmt = stmt.where(Article.id.in_(sub))

    # Ordering is by publication date everywhere; there is no "latest
    # discovered" order any more because the platform shows one date only.
    if params.sort == "importance":
        stmt = stmt.order_by(Article.importance_score.desc(), Article.published_at.desc().nullslast(), Article.id.desc())
    else:
        stmt = stmt.order_by(Article.published_at.desc().nullslast(), Article.id.desc())
    return stmt


def search(session: Session, params: SearchParams) -> tuple[list[Article], int]:
    stmt = build_statement(params)
    total = session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery())) or 0
    page = max(1, params.page)
    rows = list(session.scalars(stmt.offset((page - 1) * params.per_page).limit(params.per_page)))
    return rows, total
