"""Administration: keywords, sources, users, review, audit log, engine control."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..arabic import normalize
from ..db import get_db
from ..deps import render, require_role, require_user
from ..models import (
    Article,
    AuditLog,
    Category,
    Keyword,
    Source,
    SourceRun,
    SystemState,
    User,
)
from ..security import hash_password, password_problem
from ..stats import engine_status

router = APIRouter()


def _audit(db: Session, user: User, action: str, detail: str = "", target_type: str = "", target_id: str = "") -> None:
    db.add(
        AuditLog(
            user_id=user.id,
            actor_email=user.email,
            action=action,
            detail=detail,
            target_type=target_type,
            target_id=target_id,
        )
    )


# ---------------------------------------------------------------------------
# Keywords
# ---------------------------------------------------------------------------
@router.get("/admin/keywords")
async def keywords_page(request: Request, user: User = Depends(require_role("super_admin", "supervisor")), db: Session = Depends(get_db)):
    rows = list(db.scalars(select(Keyword).order_by(Keyword.id)))
    return render(request, "admin/keywords.html", user, db, keywords=rows, active_page="keywords")


@router.post("/admin/keywords")
async def keyword_create(
    request: Request,
    term: str = Form(...),
    synonyms: str = Form(""),
    category_hint: str = Form(""),
    weight: str = Form("1.0"),
    user: User = Depends(require_role("super_admin", "supervisor")),
    db: Session = Depends(get_db),
):
    term = term.strip()
    if term:
        norm = normalize(term)
        if not db.scalar(select(Keyword).where(Keyword.normalized == norm)):
            try:
                weight_value = float(weight)
            except ValueError:
                weight_value = 1.0
            db.add(
                Keyword(
                    term=term,
                    normalized=norm,
                    synonyms=[s.strip() for s in synonyms.split(",") if s.strip()],
                    category_hint=category_hint or None,
                    weight=max(0.1, min(3.0, weight_value)),
                    is_active=True,
                    created_by=user.id,
                )
            )
            _audit(db, user, "keyword_create", term, "keyword")
            db.commit()
    return RedirectResponse("/admin/keywords", status_code=303)


@router.post("/admin/keywords/{keyword_id}")
async def keyword_update(
    keyword_id: int,
    request: Request,
    term: str = Form(...),
    synonyms: str = Form(""),
    category_hint: str = Form(""),
    weight: str = Form("1.0"),
    is_active: str = Form(""),
    user: User = Depends(require_role("super_admin", "supervisor")),
    db: Session = Depends(get_db),
):
    keyword = db.get(Keyword, keyword_id)
    if keyword is None:
        raise HTTPException(404)
    keyword.term = term.strip() or keyword.term
    keyword.normalized = normalize(keyword.term)
    keyword.synonyms = [s.strip() for s in synonyms.split(",") if s.strip()]
    keyword.category_hint = category_hint or None
    try:
        keyword.weight = max(0.1, min(3.0, float(weight)))
    except ValueError:
        pass
    keyword.is_active = bool(is_active)
    _audit(db, user, "keyword_update", keyword.term, "keyword", str(keyword.id))
    db.commit()
    return RedirectResponse("/admin/keywords", status_code=303)


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------
@router.get("/admin/sources")
async def sources_page(request: Request, user: User = Depends(require_role("super_admin", "supervisor")), db: Session = Depends(get_db)):
    rows = list(db.scalars(select(Source).order_by(Source.id)))
    runs = list(db.scalars(select(SourceRun).order_by(SourceRun.started_at.desc()).limit(20)))
    return render(request, "admin/sources.html", user, db, sources=rows, runs=runs, engine=engine_status(db), active_page="sources")


@router.post("/admin/sources")
async def source_create(
    request: Request,
    name: str = Form(...),
    url: str = Form(...),
    kind: str = Form("rss"),
    outlet_domain: str = Form(""),
    notes: str = Form(""),
    user: User = Depends(require_role("super_admin", "supervisor")),
    db: Session = Depends(get_db),
):
    if name.strip() and url.strip():
        db.add(
            Source(
                name=name.strip(),
                url=url.strip(),
                kind=kind if kind in ("rss", "google_news", "bing_news") else "rss",
                outlet_domain=outlet_domain.strip() or None,
                notes=notes.strip(),
                is_active=True,
            )
        )
        _audit(db, user, "source_create", name, "source")
        db.commit()
    return RedirectResponse("/admin/sources", status_code=303)


@router.post("/admin/sources/{source_id}")
async def source_update(
    source_id: int,
    request: Request,
    name: str = Form(...),
    url: str = Form(...),
    kind: str = Form("rss"),
    notes: str = Form(""),
    is_active: str = Form(""),
    user: User = Depends(require_role("super_admin", "supervisor")),
    db: Session = Depends(get_db),
):
    source = db.get(Source, source_id)
    if source is None:
        raise HTTPException(404)
    source.name = name.strip() or source.name
    source.url = url.strip() or source.url
    source.kind = kind if kind in ("rss", "google_news", "bing_news") else source.kind
    source.notes = notes.strip()
    source.is_active = bool(is_active)
    if source.is_active:
        source.consecutive_failures = 0
    _audit(db, user, "source_update", source.name, "source", str(source.id))
    db.commit()
    return RedirectResponse("/admin/sources", status_code=303)


@router.post("/admin/run-cycle")
async def run_cycle_now(request: Request, user: User = Depends(require_role("super_admin")), db: Session = Depends(get_db)):
    from ..scheduler import scheduler

    _audit(db, user, "run_cycle", "تشغيل دورة رصد يدوية")
    db.commit()
    scheduler.run_once(trigger="manual")
    return RedirectResponse("/admin/sources", status_code=303)


@router.post("/admin/monitor-toggle")
async def monitor_toggle(request: Request, user: User = Depends(require_role("super_admin")), db: Session = Depends(get_db)):
    state = db.get(SystemState, "monitor_enabled")
    if state is None:
        state = SystemState(key="monitor_enabled", value="false")
        db.add(state)
    else:
        state.value = "false" if state.value != "false" else "true"
    _audit(db, user, "monitor_toggle", state.value or "")
    db.commit()
    return RedirectResponse(request.headers.get("referer") or "/admin/sources", status_code=303)


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
@router.get("/admin/users")
async def users_page(request: Request, user: User = Depends(require_role("super_admin")), db: Session = Depends(get_db)):
    rows = list(db.scalars(select(User).order_by(User.created_at.desc())))
    audit = list(db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(60)))
    return render(request, "admin/users.html", user, db, users=rows, audit=audit, active_page="users")


@router.post("/admin/users")
async def user_create(
    request: Request,
    email: str = Form(...),
    full_name: str = Form(""),
    password: str = Form(...),
    role: str = Form("user"),
    user: User = Depends(require_role("super_admin")),
    db: Session = Depends(get_db),
):
    email = email.strip().lower()
    if db.scalar(select(User).where(User.email == email)):
        return RedirectResponse("/admin/users", status_code=303)
    problem = password_problem(password)
    if problem:
        return RedirectResponse("/admin/users", status_code=303)
    db.add(
        User(
            email=email,
            full_name=full_name.strip(),
            password_hash=hash_password(password),
            role=role if role in ("super_admin", "supervisor", "user") else "user",
            is_active=True,
            email_verified=True,
        )
    )
    _audit(db, user, "user_create", email, "user")
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)


@router.post("/admin/users/{user_id}")
async def user_update(
    user_id: int,
    request: Request,
    role: str = Form("user"),
    is_active: str = Form(""),
    user: User = Depends(require_role("super_admin")),
    db: Session = Depends(get_db),
):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404)
    if target.id == user.id and not is_active:
        # never let an administrator lock themselves out
        return RedirectResponse("/admin/users", status_code=303)
    target.role = role if role in ("super_admin", "supervisor", "user") else target.role
    target.is_active = bool(is_active)
    _audit(db, user, "user_update", f"{target.email}: {target.role}, active={target.is_active}", "user", str(target.id))
    db.commit()
    return RedirectResponse("/admin/users", status_code=303)


# ---------------------------------------------------------------------------
# Review queue
# ---------------------------------------------------------------------------
@router.get("/admin/review")
async def review_page(request: Request, user: User = Depends(require_role("super_admin", "supervisor")), db: Session = Depends(get_db)):
    rows = list(
        db.scalars(
            select(Article)
            .where(Article.review_state.in_(("pending", "flagged")))
            .order_by(Article.confidence.asc(), Article.discovered_at.desc())
            .limit(60)
        )
    )
    categories = list(db.scalars(select(Category).order_by(Category.priority)))
    return render(request, "admin/review.html", user, db, articles=rows, categories=categories, active_page="review")


@router.post("/admin/review/{article_id}")
async def review_action(
    article_id: int,
    request: Request,
    decision: str = Form(...),
    category: str = Form(""),
    user: User = Depends(require_role("super_admin", "supervisor")),
    db: Session = Depends(get_db),
):
    article = db.get(Article, article_id)
    if article is None:
        raise HTTPException(404)
    if decision in ("verified", "rejected", "pending"):
        article.review_state = decision
        article.reviewed_by = user.id
        article.reviewed_at = dt.datetime.now(dt.timezone.utc)
    if category and category not in (article.categories or []):
        article.categories = list(article.categories or []) + [category]
    _audit(db, user, "review_article", f"{article.title[:80]} => {decision}", "article", str(article.id))
    db.commit()
    return RedirectResponse("/admin/review", status_code=303)
