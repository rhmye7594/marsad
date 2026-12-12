"""Request dependencies: current user, roles, CSRF helpers, templates."""
from __future__ import annotations

import datetime as dt
from typing import Optional

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db
from .models import User, UserNotification
from .security import csrf_token, load_session
from .tzutil import cairo_now, fmt_cairo
from .taxonomy import CATEGORY_LABELS, IMPORTANCE_LABELS, INCIDENT_TYPE_LABELS, REVIEW_LABELS

templates = Jinja2Templates(directory=str(settings.base_dir / "app" / "templates"))
# one filter for every date in the interface: stored in UTC, shown in Cairo time
templates.env.filters["cairo"] = fmt_cairo


class AuthRequired(Exception):
    """Raised when a page needs a signed-in user."""


class Forbidden(Exception):
    """Raised when the signed-in user lacks the role."""


def get_current_user(request: Request, db: Session = Depends(get_db)) -> Optional[User]:
    token = request.cookies.get(settings.session_cookie)
    record = load_session(db, token)
    if record is None:
        return None
    return record.user


def require_user(user: Optional[User] = Depends(get_current_user)) -> User:
    if user is None:
        raise AuthRequired()
    return user


def require_role(*roles: str):
    def dependency(user: User = Depends(require_user)) -> User:
        if user.role not in roles:
            raise Forbidden()
        return user

    return dependency


def unread_notifications(db: Session, user: User) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(UserNotification)
            .where(UserNotification.user_id == user.id, UserNotification.is_read.is_(False))
        )
        or 0
    )


def render(request: Request, template: str, user: Optional[User], db: Session, **context):
    base = {
        "request": request,
        "user": user,
        "now": cairo_now(),
        "app_name": "منظومة الرصد البيئي والنهري",
        "csrf": csrf_token(request.cookies.get(settings.session_cookie) or "") if user else "",
        "unread_count": unread_notifications(db, user) if user else 0,
        "settings": settings,
        # shared vocabulary so every template renders the same labels
        "category_names": CATEGORY_LABELS,
        "importance_labels": IMPORTANCE_LABELS,
        "review_labels": REVIEW_LABELS,
        "type_labels": INCIDENT_TYPE_LABELS,
    }
    base.update(context)
    return templates.TemplateResponse(request, template, base)
