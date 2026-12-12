"""Passwords, sessions, CSRF and login throttling."""
from __future__ import annotations

import datetime as dt
import hashlib
import secrets
from typing import Optional

import bcrypt
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .models import LoginAttempt, User, UserSession

_serializer = URLSafeTimedSerializer(settings.secret_key, salt="marsad")

MIN_PASSWORD_LENGTH = 8
MAX_LOGIN_FAILURES = 5
LOGIN_WINDOW_MINUTES = 15


# ---------------------------------------------------------------------------
# Passwords
# ---------------------------------------------------------------------------
def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    if not password_hash:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except ValueError:
        return False


def password_problem(password: str) -> Optional[str]:
    if len(password or "") < MIN_PASSWORD_LENGTH:
        return f"كلمة المرور يجب أن تكون {MIN_PASSWORD_LENGTH} أحرف على الأقل."
    if password.isdigit():
        return "كلمة المرور لا يجب أن تكون أرقامًا فقط."
    if password.lower() in {"12345678", "password", "qwertyui", "11111111"}:
        return "كلمة المرور ضعيفة جدًا، اختر كلمة أخرى."
    return None


def new_token(length: int = 32) -> str:
    return secrets.token_urlsafe(length)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------
def create_session(session: Session, user: User, ip: str = "", user_agent: str = "") -> str:
    token = new_token(32)
    record = UserSession(
        token_hash=_hash_token(token),
        user_id=user.id,
        expires_at=dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=settings.session_lifetime_days),
        ip=ip[:64],
        user_agent=(user_agent or "")[:255],
    )
    session.add(record)
    user.last_login_at = dt.datetime.now(dt.timezone.utc)
    session.flush()
    return token


def load_session(session: Session, token: Optional[str]) -> Optional[UserSession]:
    if not token:
        return None
    record = session.scalar(select(UserSession).where(UserSession.token_hash == _hash_token(token)))
    if record is None or record.revoked:
        return None
    expires = record.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=dt.timezone.utc)
    if expires < dt.datetime.now(dt.timezone.utc):
        return None
    if not record.user.is_active:
        return None
    return record


def revoke_session(session: Session, token: Optional[str]) -> None:
    if not token:
        return
    record = session.scalar(select(UserSession).where(UserSession.token_hash == _hash_token(token)))
    if record:
        record.revoked = True


def revoke_all_sessions(session: Session, user_id: int) -> None:
    for record in session.scalars(select(UserSession).where(UserSession.user_id == user_id)):
        record.revoked = True


# ---------------------------------------------------------------------------
# CSRF
# ---------------------------------------------------------------------------
def csrf_token(session_token: str) -> str:
    return _serializer.dumps(_hash_token(session_token)[:16])


def csrf_valid(session_token: str, submitted: Optional[str]) -> bool:
    if not submitted:
        return False
    try:
        value = _serializer.loads(submitted, max_age=60 * 60 * 12)
    except (BadSignature, SignatureExpired):
        return False
    return value == _hash_token(session_token)[:16]


# ---------------------------------------------------------------------------
# Login throttling
# ---------------------------------------------------------------------------
def login_blocked(session: Session, email: str, ip: str) -> bool:
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=LOGIN_WINDOW_MINUTES)
    failures = session.scalar(
        select(func.count())
        .select_from(LoginAttempt)
        .where(
            LoginAttempt.success.is_(False),
            LoginAttempt.created_at >= since,
            (LoginAttempt.email == email.lower()) | (LoginAttempt.ip == ip),
        )
    )
    return (failures or 0) >= MAX_LOGIN_FAILURES


def record_attempt(session: Session, email: str, ip: str, success: bool) -> None:
    session.add(LoginAttempt(email=(email or "").lower()[:255], ip=(ip or "")[:64], success=success))
    session.flush()


def recent_failed_attempts(session: Session, limit: int = 50):
    return list(
        session.scalars(
            select(LoginAttempt).where(LoginAttempt.success.is_(False)).order_by(LoginAttempt.created_at.desc()).limit(limit)
        )
    )


def sign_payload(payload: dict) -> str:
    return _serializer.dumps(payload)


def read_payload(token: str, max_age: int = 60 * 60 * 24) -> Optional[dict]:
    try:
        return _serializer.loads(token, max_age=max_age)
    except (BadSignature, SignatureExpired):
        return None
