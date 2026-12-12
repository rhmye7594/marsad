"""Account page: profile, notification preferences, password and email change."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..deps import render, require_user
from ..mailer import send_email
from ..models import AuditLog, Category, User, UserSession
from ..security import hash_password, new_token, password_problem, revoke_all_sessions, verify_password

router = APIRouter()


@router.get("/account")
async def account_page(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db), saved: str = ""):
    sessions = list(
        db.scalars(select(UserSession).where(UserSession.user_id == user.id, UserSession.revoked.is_(False)).order_by(UserSession.created_at.desc()).limit(20))
    )
    categories = list(db.scalars(select(Category).order_by(Category.priority)))
    return render(
        request,
        "account.html",
        user,
        db,
        sessions=sessions,
        categories=categories,
        saved_flag=saved,
        active_page="account",
    )


@router.post("/account/profile")
async def update_profile(
    request: Request,
    full_name: str = Form(""),
    notify_critical: str = Form(""),
    notify_urgent: str = Form(""),
    notify_normal: str = Form(""),
    notify_email: str = Form(""),
    notify_push: str = Form(""),
    categories: list[str] = Form(default=[]),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    user.full_name = full_name.strip()[:160]
    user.notify_critical = bool(notify_critical)
    user.notify_urgent = bool(notify_urgent)
    user.notify_normal = bool(notify_normal)
    user.notify_email = bool(notify_email)
    user.notify_push = bool(notify_push)
    user.notify_categories = categories
    db.add(AuditLog(user_id=user.id, actor_email=user.email, action="update_profile", detail="تحديث إعدادات الحساب والإشعارات"))
    db.commit()
    return RedirectResponse("/account?saved=1", status_code=303)


@router.post("/account/password")
async def change_password(
    request: Request,
    current_password: str = Form(...),
    password: str = Form(...),
    password2: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if not verify_password(current_password, user.password_hash):
        return render(request, "account.html", user, db, sessions=[], categories=[], saved_flag="", error="كلمة المرور الحالية غير صحيحة.", active_page="account")
    if password != password2:
        return render(request, "account.html", user, db, sessions=[], categories=[], saved_flag="", error="كلمتا المرور غير متطابقتين.", active_page="account")
    problem = password_problem(password)
    if problem:
        return render(request, "account.html", user, db, sessions=[], categories=[], saved_flag="", error=problem, active_page="account")
    user.password_hash = hash_password(password)
    revoke_all_sessions(db, user.id)
    db.add(AuditLog(user_id=user.id, actor_email=user.email, action="change_password", detail="تغيير كلمة المرور"))
    db.commit()
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(settings.session_cookie)
    return response


@router.post("/account/email")
async def change_email(
    request: Request,
    new_email: str = Form(...),
    password: str = Form(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    new_email = new_email.strip().lower()
    if not verify_password(password, user.password_hash):
        return render(request, "account.html", user, db, sessions=[], categories=[], saved_flag="", error="كلمة المرور غير صحيحة.", active_page="account")
    if db.scalar(select(User).where(User.email == new_email)):
        return render(request, "account.html", user, db, sessions=[], categories=[], saved_flag="", error="هذا البريد مستخدم بالفعل.", active_page="account")
    token = new_token(24)
    user.pending_email = new_email
    user.verification_token = token
    user.verification_sent_at = dt.datetime.now(dt.timezone.utc)
    send_email(
        new_email,
        "تأكيد تغيير البريد الإلكتروني",
        f"لتأكيد البريد الجديد افتح الرابط التالي:\n{str(request.base_url).rstrip('/')}/verify/{token}",
    )
    db.add(AuditLog(user_id=user.id, actor_email=user.email, action="request_email_change", detail=f"طلب تغيير البريد إلى {new_email}"))
    db.commit()
    return RedirectResponse("/account?saved=2", status_code=303)
