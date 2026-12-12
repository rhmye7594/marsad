"""Registration, sign-in, email verification and password reset."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..deps import get_current_user, render
from ..mailer import send_email
from ..models import AuditLog, SystemState, User
from ..security import (
    create_session,
    hash_password,
    login_blocked,
    new_token,
    password_problem,
    record_attempt,
    revoke_all_sessions,
    revoke_session,
    verify_password,
)

router = APIRouter()


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


def _base_url(request: Request) -> str:
    """The URL the browser actually used, so links work on any host."""
    return str(request.base_url).rstrip("/")


def _send_verification(db: Session, user: User, request: Request) -> str:
    token = new_token(24)
    user.verification_token = token
    user.verification_sent_at = dt.datetime.now(dt.timezone.utc)
    link = f"{_base_url(request)}/verify/{token}"
    send_email(
        user.email,
        "تفعيل حسابك في منظومة الرصد البيئي والنهري",
        f"مرحبًا {user.full_name or ''},\n\nلتفعيل حسابك افتح الرابط التالي:\n{link}\n\n"
        f"إذا لم تكن أنت من أنشأ الحساب فتجاهل هذه الرسالة.",
    )
    db.flush()
    return link


@router.get("/login")
async def login_form(request: Request, next: str = "/", db: Session = Depends(get_db)):
    user = get_current_user(request, db)
    if user:
        return RedirectResponse("/", status_code=303)
    return render(request, "auth/login.html", None, db, next=next, error=None)


@router.post("/login")
async def login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    next: str = Form("/"),
    db: Session = Depends(get_db),
):
    ip = _client_ip(request)
    email = email.strip().lower()
    if login_blocked(db, email, ip):
        return render(
            request,
            "auth/login.html",
            None,
            db,
            next=next,
            error="تم إيقاف المحاولات مؤقتًا بعد عدة محاولات فاشلة. حاول بعد 15 دقيقة.",
        )
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(password, user.password_hash):
        record_attempt(db, email, ip, False)
        db.commit()
        return render(request, "auth/login.html", None, db, next=next, error="البريد الإلكتروني أو كلمة المرور غير صحيحة.")
    if not user.is_active:
        record_attempt(db, email, ip, False)
        db.commit()
        return render(request, "auth/login.html", None, db, next=next, error="هذا الحساب معطّل. تواصل مع مدير النظام.")
    record_attempt(db, email, ip, True)
    token = create_session(db, user, ip=ip, user_agent=request.headers.get("user-agent", ""))
    db.add(AuditLog(user_id=user.id, actor_email=user.email, action="login", ip=ip, detail="تسجيل دخول"))
    db.commit()
    response = RedirectResponse(next if next.startswith("/") else "/", status_code=303)
    response.set_cookie(
        settings.session_cookie,
        token,
        httponly=True,
        samesite="lax",
        secure=settings.session_cookie_secure,
        max_age=settings.session_lifetime_days * 86400,
    )
    return response


@router.get("/register")
async def register_form(request: Request, db: Session = Depends(get_db)):
    state = db.get(SystemState, "registration_open")
    open_registration = state is None or state.value != "false"
    return render(request, "auth/register.html", None, db, error=None, open_registration=open_registration)


@router.post("/register")
async def register_submit(
    request: Request,
    full_name: str = Form(""),
    email: str = Form(...),
    password: str = Form(...),
    password2: str = Form(...),
    db: Session = Depends(get_db),
):
    email = email.strip().lower()
    state = db.get(SystemState, "registration_open")
    open_registration = state is None or state.value != "false"
    if not open_registration:
        return render(request, "auth/register.html", None, db, error="التسجيل مغلق حاليًا. تواصل مع مدير النظام.", open_registration=False)
    if password != password2:
        return render(request, "auth/register.html", None, db, error="كلمتا المرور غير متطابقتين.", open_registration=True)
    problem = password_problem(password)
    if problem:
        return render(request, "auth/register.html", None, db, error=problem, open_registration=True)
    if db.scalar(select(User).where(User.email == email)):
        return render(request, "auth/register.html", None, db, error="هذا البريد مسجل بالفعل.", open_registration=True)
    is_first = (db.scalar(select(func.count()).select_from(User)) or 0) == 0
    user = User(
        email=email,
        full_name=full_name.strip(),
        password_hash=hash_password(password),
        role="super_admin" if is_first else "user",
        is_active=True,
        email_verified=False,
    )
    db.add(user)
    db.flush()
    link = _send_verification(db, user, request)
    db.add(AuditLog(user_id=user.id, actor_email=user.email, action="register", detail="إنشاء حساب جديد"))
    db.commit()
    return render(request, "auth/verify_sent.html", None, db, email=email, verification_link=link, mail_enabled=settings.email_enabled)


@router.get("/verify/{token}")
async def verify(token: str, request: Request, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.verification_token == token))
    if user is None:
        return render(request, "auth/verify_sent.html", None, db, email="", verification_link=None, mail_enabled=settings.email_enabled, error="رابط التفعيل غير صالح أو مستخدم من قبل.")
    user.email_verified = True
    user.verification_token = None
    if user.pending_email:
        user.email = user.pending_email
        user.pending_email = None
    db.add(AuditLog(user_id=user.id, actor_email=user.email, action="verify_email", detail="تفعيل البريد الإلكتروني"))
    db.commit()
    return RedirectResponse("/login?verified=1", status_code=303)


@router.get("/forgot")
async def forgot_form(request: Request, db: Session = Depends(get_db)):
    return render(request, "auth/forgot.html", None, db, message=None, reset_link=None)


@router.post("/forgot")
async def forgot_submit(request: Request, email: str = Form(...), db: Session = Depends(get_db)):
    email = email.strip().lower()
    user = db.scalar(select(User).where(User.email == email))
    link = None
    if user is not None:
        token = new_token(24)
        user.reset_token = token
        user.reset_sent_at = dt.datetime.now(dt.timezone.utc)
        link = f"{_base_url(request)}/reset/{token}"
        send_email(
            user.email,
            "إعادة تعيين كلمة المرور",
            f"لإعادة تعيين كلمة المرور افتح الرابط التالي (صالح لمدة ساعة):\n{link}",
        )
        db.commit()
    return render(
        request,
        "auth/forgot.html",
        None,
        db,
        message="إذا كان البريد مسجلًا فستصلك رسالة بها رابط إعادة التعيين.",
        reset_link=link if not settings.email_enabled else None,
    )


@router.get("/reset/{token}")
async def reset_form(token: str, request: Request, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.reset_token == token))
    if user is None:
        return render(request, "auth/reset.html", None, db, token=token, error="رابط غير صالح أو منتهي.")
    return render(request, "auth/reset.html", None, db, token=token, error=None)


@router.post("/reset/{token}")
async def reset_submit(token: str, request: Request, password: str = Form(...), password2: str = Form(...), db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.reset_token == token))
    if user is None:
        return render(request, "auth/reset.html", None, db, token=token, error="رابط غير صالح أو منتهي.")
    if password != password2:
        return render(request, "auth/reset.html", None, db, token=token, error="كلمتا المرور غير متطابقتين.")
    problem = password_problem(password)
    if problem:
        return render(request, "auth/reset.html", None, db, token=token, error=problem)
    user.password_hash = hash_password(password)
    user.reset_token = None
    revoke_all_sessions(db, user.id)
    db.add(AuditLog(user_id=user.id, actor_email=user.email, action="password_reset", detail="إعادة تعيين كلمة المرور"))
    db.commit()
    return RedirectResponse("/login?reset=1", status_code=303)


@router.post("/logout")
async def logout(request: Request, db: Session = Depends(get_db)):
    token = request.cookies.get(settings.session_cookie)
    revoke_session(db, token)
    user = get_current_user(request, db)
    if user:
        db.add(AuditLog(user_id=user.id, actor_email=user.email, action="logout", detail="تسجيل خروج"))
    db.commit()
    response = RedirectResponse("/login", status_code=303)
    response.delete_cookie(settings.session_cookie)
    return response
