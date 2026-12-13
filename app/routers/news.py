"""News list, filters, item page and the per-user actions on an item."""
from __future__ import annotations

import datetime as dt
import logging
from typing import Optional
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..arabic import normalize
from ..db import get_db
from ..deps import render, require_user
from ..models import (
    Article,
    ArticleKeyword,
    Category,
    Incident,
    Keyword,
    SearchLog,
    Source,
    User,
    UserArticleState,
)
from ..search import PERIODS, SearchParams, live_condition, search
from ..tzutil import live_window_start
from ..stats import DROWNING_SLUGS, LAKE_SLUGS, VIOLATION_SLUGS
from ..taxonomy import GOVERNORATES, IMPORTANCE_LABELS, INCIDENT_TYPES, REVIEW_LABELS

router = APIRouter()

log = logging.getLogger("marsad.news")

PER_PAGE = 20


def _params_from_request(request: Request, user: User) -> SearchParams:
    q = request.query_params
    try:
        page = int(q.get("page", "1"))
    except ValueError:
        page = 1
    date_from = date_to = None
    if q.get("date_from"):
        try:
            date_from = dt.date.fromisoformat(q["date_from"])
        except ValueError:
            date_from = None
    if q.get("date_to"):
        try:
            date_to = dt.date.fromisoformat(q["date_to"])
        except ValueError:
            date_to = None
    source_id = q.get("source_id")
    return SearchParams(
        q=(q.get("q") or "").strip(),
        period=q.get("period") or "all",
        date_from=date_from,
        date_to=date_to,
        category=q.get("category") or "",
        incident_type=q.get("incident_type") or "",
        governorate=q.get("governorate") or "",
        source_id=int(source_id) if source_id and source_id.isdigit() else None,
        outlet=q.get("outlet") or "",
        importance=q.get("importance") or "",
        review_state=q.get("review_state") or "",
        page=page,
        per_page=PER_PAGE,
        sort=q.get("sort") or "published",
        include_duplicates=q.get("include_duplicates") == "1",
        user_id=user.id,
    )


def _states_for(db: Session, user: User, article_ids: list[int]) -> dict[int, UserArticleState]:
    if not article_ids:
        return {}
    rows = db.scalars(
        select(UserArticleState).where(
            UserArticleState.user_id == user.id, UserArticleState.article_id.in_(article_ids)
        )
    )
    return {row.article_id: row for row in rows}


def _render_list(request: Request, user: User, db: Session, *, preset: str = "", title: str = "", categories: Optional[list[str]] = None, active_page: str = "news"):
    params = _params_from_request(request, user)
    if categories:
        params.categories = categories
    rows, total = search(db, params)
    pages = max(1, (total + params.per_page - 1) // params.per_page)
    states = _states_for(db, user, [row.id for row in rows])
    if params.q:
        # Logging the search must never break the search itself: the results are
        # already in hand, so a failure here is rolled back and logged only.
        try:
            db.add(
                SearchLog(
                    user_id=user.id,
                    query=params.q[:300],
                    filters={k: v for k, v in params.as_filters().items() if k not in ("q", "user_id")},
                    result_count=total,
                )
            )
            db.commit()
        except Exception:
            db.rollback()
            log.warning("could not store the search log for %r", params.q[:120], exc_info=True)
    sources = list(db.scalars(select(Source).order_by(Source.name)))
    categories_db = list(db.scalars(select(Category).order_by(Category.priority)))

    query = dict(request.query_params)
    query.pop("page", None)
    base_query = urlencode(query)
    return render(
        request,
        "news/list.html",
        user,
        db,
        articles=rows,
        total=total,
        page=params.page,
        pages=pages,
        params=params,
        states=states,
        sources=sources,
        categories=categories_db,
        governorates=sorted(GOVERNORATES.keys()),
        incident_types=INCIDENT_TYPES,
        periods=PERIODS,
        importance_labels=IMPORTANCE_LABELS,
        review_labels=REVIEW_LABELS,
        title=title or "جميع الأخبار",
        preset=preset,
        base_query=base_query,
        active_page=active_page,
    )


@router.get("/news")
async def news_list(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return _render_list(request, user, db, title="جميع الأخبار", active_page="news")


@router.get("/urgent")
async def urgent(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return _render_list(request, user, db, preset="urgent", title="الحوادث العاجلة", active_page="urgent")


@router.get("/drowning")
async def drowning(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return _render_list(
        request, user, db, preset="drowning", title="الإنقاذ النهري والغرق",
        categories=sorted(DROWNING_SLUGS), active_page="drowning",
    )


@router.get("/violations")
async def violations(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return _render_list(
        request, user, db, preset="violations", title="التعديات والمخالفات",
        categories=sorted(VIOLATION_SLUGS), active_page="violations",
    )


@router.get("/lakes")
async def lakes(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    return _render_list(
        request, user, db, preset="lakes", title="أخبار البحيرات",
        categories=sorted(LAKE_SLUGS), active_page="lakes",
    )


@router.get("/saved")
async def saved(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    params = _params_from_request(request, user)
    params.only_saved = True
    rows, total = search(db, params)
    states = _states_for(db, user, [row.id for row in rows])
    pages = max(1, (total + params.per_page - 1) // params.per_page)
    return render(
        request,
        "news/saved.html",
        user,
        db,
        articles=rows,
        total=total,
        page=params.page,
        pages=pages,
        params=params,
        states=states,
        base_query="",
        active_page="saved",
    )


@router.get("/history")
async def history(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    rows = list(
        db.scalars(
            select(SearchLog).where(SearchLog.user_id == user.id).order_by(SearchLog.created_at.desc()).limit(100)
        )
    )
    return render(request, "search_history.html", user, db, rows=rows, active_page="history")


@router.get("/news/{article_id}")
async def news_detail(article_id: int, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    article = db.get(Article, article_id)
    if article is None:
        raise HTTPException(status_code=404, detail="الخبر غير موجود")
    state = db.scalar(
        select(UserArticleState).where(UserArticleState.user_id == user.id, UserArticleState.article_id == article.id)
    )
    if state is None:
        state = UserArticleState(user_id=user.id, article_id=article.id, is_read=True)
        db.add(state)
    else:
        state.is_read = True
    db.commit()

    incident_articles = []
    if article.incident_id:
        incident_articles = list(
            db.scalars(
                select(Article)
                .where(Article.incident_id == article.incident_id, Article.id != article.id)
                .order_by(Article.published_at.desc().nullslast())
                .limit(20)
            )
        )
    keywords = list(
        db.scalars(
            select(Keyword).join(ArticleKeyword, ArticleKeyword.keyword_id == Keyword.id).where(ArticleKeyword.article_id == article.id)
        )
    )
    categories = list(db.scalars(select(Category).order_by(Category.priority)))
    return render(
        request,
        "news/detail.html",
        user,
        db,
        article=article,
        state=state,
        incident_articles=incident_articles,
        keywords=keywords,
        categories=categories,
        importance_labels=IMPORTANCE_LABELS,
        review_labels=REVIEW_LABELS,
        active_page="news",
    )


@router.post("/news/{article_id}/action")
async def news_action(
    article_id: int,
    request: Request,
    action: str = Form(...),
    value: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    article = db.get(Article, article_id)
    if article is None:
        raise HTTPException(status_code=404, detail="الخبر غير موجود")
    state = db.scalar(
        select(UserArticleState).where(UserArticleState.user_id == user.id, UserArticleState.article_id == article.id)
    )
    if state is None:
        state = UserArticleState(user_id=user.id, article_id=article.id)
        db.add(state)

    if action == "toggle_save":
        state.is_saved = not state.is_saved
    elif action == "toggle_read":
        state.is_read = not state.is_read
    elif action == "toggle_important":
        state.is_important = not state.is_important
    elif action == "toggle_hide":
        state.is_hidden = not state.is_hidden
    elif action == "note":
        state.note = value[:4000]
    elif action == "report":
        article.misclassification_reports = (article.misclassification_reports or 0) + 1
        article.review_state = "flagged"
    elif action == "category" and user.can_review:
        if value and value not in (article.categories or []):
            article.categories = list(article.categories or []) + [value]
            article.search_text = normalize(f"{article.search_text} {value}")
    db.commit()
    return RedirectResponse(request.headers.get("referer") or f"/news/{article_id}", status_code=303)


@router.get("/incidents")
async def incidents(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    # only incidents that still have an article inside the live window
    current_incidents = (
        select(Article.incident_id)
        .where(Article.incident_id.is_not(None), Article.is_duplicate.is_(False), live_condition())
    )
    rows = list(
        db.scalars(
            select(Incident)
            .where(Incident.id.in_(current_incidents))
            .order_by(Incident.last_update_at.desc())
            .limit(80)
        )
    )
    # one date per incident: the newest publication date among its current articles
    ids = [row.id for row in rows]
    published: dict[int, dt.datetime] = {}
    if ids:
        published = {
            incident_id: newest
            for incident_id, newest in db.execute(
                select(Article.incident_id, func.max(Article.published_at))
                .where(Article.incident_id.in_(ids), live_condition())
                .group_by(Article.incident_id)
            ).all()
        }
    return render(
        request,
        "news/incidents.html",
        user,
        db,
        incidents=rows,
        incident_dates=published,
        importance_labels=IMPORTANCE_LABELS,
        active_page="incidents",
    )


@router.get("/incidents/{incident_id}")
async def incident_detail(incident_id: int, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    incident = db.get(Incident, incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="الواقعة غير موجودة")
    articles = list(
        db.scalars(
            select(Article)
            .where(Article.incident_id == incident.id, live_condition())
            .order_by(Article.published_at.desc().nullslast())
        )
    )
    older_count = db.scalar(
        select(func.count())
        .select_from(Article)
        .where(
            Article.incident_id == incident.id,
            Article.published_at.is_not(None),
            Article.published_at < live_window_start(),
        )
    ) or 0
    return render(
        request,
        "news/incident.html",
        user,
        db,
        incident=incident,
        articles=articles,
        older_count=older_count,
        importance_labels=IMPORTANCE_LABELS,
        active_page="incidents",
    )
