"""SQLAlchemy models for the monitoring platform.

Design notes
------------
* News items and their incidents are shared by every account.
* Per-user state (read flag, favourite, note, hidden) lives in its own tables so
  one account never sees another account's data.
* ``published_at`` is the publisher's own timestamp and may be NULL when the
  feed does not provide one; ``discovered_at`` is always set by the platform.
  The UI never shows one in place of the other.
"""
from __future__ import annotations

import datetime as dt
from typing import Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base

ROLES = ("super_admin", "supervisor", "user")
IMPORTANCE_LEVELS = ("critical", "urgent", "normal")
REVIEW_STATES = ("pending", "verified", "rejected", "flagged")


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), default="")
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), default="user", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    verification_token: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    verification_sent_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    reset_token: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    reset_sent_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    pending_email: Mapped[Optional[str]] = mapped_column(String(255))

    # notification preferences (per user, as the specification requires)
    notify_critical: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notify_urgent: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notify_normal: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notify_email: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notify_push: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    notify_categories: Mapped[Optional[list]] = mapped_column(JSONB, default=list)
    preferred_keywords: Mapped[Optional[list]] = mapped_column(JSONB, default=list)

    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_login_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))

    sessions: Mapped[list["UserSession"]] = relationship(back_populates="user", cascade="all, delete-orphan")

    @property
    def role_label(self) -> str:
        return {"super_admin": "مدير النظام", "supervisor": "مشرف", "user": "مستخدم"}.get(self.role, self.role)

    @property
    def is_admin(self) -> bool:
        return self.role == "super_admin"

    @property
    def can_review(self) -> bool:
        return self.role in ("super_admin", "supervisor")


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ip: Mapped[Optional[str]] = mapped_column(String(64))
    user_agent: Mapped[Optional[str]] = mapped_column(String(255))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    user: Mapped[User] = relationship(back_populates="sessions")


class LoginAttempt(Base):
    __tablename__ = "login_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), index=True, nullable=False)
    ip: Mapped[Optional[str]] = mapped_column(String(64))
    success: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(60), unique=True, nullable=False)
    name_ar: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="")
    priority: Mapped[int] = mapped_column(Integer, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class Keyword(Base):
    __tablename__ = "keywords"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    term: Mapped[str] = mapped_column(String(160), nullable=False)
    normalized: Mapped[str] = mapped_column(String(160), index=True, nullable=False)
    synonyms: Mapped[Optional[list]] = mapped_column(JSONB, default=list)
    category_hint: Mapped[Optional[str]] = mapped_column(String(60))
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_phrase: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    hits: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class Source(Base):
    """A fetchable endpoint the monitoring engine polls.

    ``kind`` is one of: ``rss`` (a publisher feed), ``google_news`` or
    ``bing_news`` (keyword driven news search, ``url`` holds the query template).
    """

    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), default="rss", nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    outlet_domain: Mapped[Optional[str]] = mapped_column(String(200))
    notes: Mapped[str] = mapped_column(Text, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    trust_weight: Mapped[float] = mapped_column(Float, default=1.0)

    last_run_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[Optional[str]] = mapped_column(Text)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_items: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    etag: Mapped[Optional[str]] = mapped_column(String(255))
    last_modified: Mapped[Optional[str]] = mapped_column(String(120))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    @property
    def status_label(self) -> str:
        if not self.is_active:
            return "متوقف"
        if self.consecutive_failures == 0:
            return "نشط"
        if self.consecutive_failures < 3:
            return "متعثر"
        return "متوقف مؤقتًا"


class SourceRun(Base):
    __tablename__ = "source_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True)
    started_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    items_found: Mapped[int] = mapped_column(Integer, default=0)
    items_new: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[Optional[str]] = mapped_column(Text)


class Incident(Base):
    """One real-world event, possibly reported by several outlets."""

    __tablename__ = "incidents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(400), nullable=False)
    incident_type: Mapped[str] = mapped_column(String(60), default="other")
    categories: Mapped[Optional[list]] = mapped_column(JSONB, default=list)
    governorate: Mapped[Optional[str]] = mapped_column(String(80), index=True)
    water_body: Mapped[Optional[str]] = mapped_column(String(120))
    location_text: Mapped[Optional[str]] = mapped_column(String(200))
    importance: Mapped[str] = mapped_column(String(20), default="normal", index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)

    first_seen_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_update_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    article_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    articles: Mapped[list["Article"]] = relationship(back_populates="incident")


class Article(Base):
    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    normalized_title: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    url_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    link_is_aggregator: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    outlet_name: Mapped[str] = mapped_column(String(200), default="")
    outlet_domain: Mapped[Optional[str]] = mapped_column(String(200), index=True)
    source_id: Mapped[Optional[int]] = mapped_column(ForeignKey("sources.id", ondelete="SET NULL"), index=True)

    summary: Mapped[str] = mapped_column(Text, default="")
    content_excerpt: Mapped[str] = mapped_column(Text, default="")
    content_text: Mapped[Optional[str]] = mapped_column(Text)

    #: The publisher's own publication instant, stored in UTC. This is the one
    #: date the interface shows.
    published_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True), index=True)
    #: Where ``published_at`` came from: json-ld / meta / time-tag / visible /
    #: feed (the page could not be read) / unavailable (no date anywhere).
    published_source: Mapped[str] = mapped_column(String(20), default="", nullable=False)
    #: The raw value found on the page, kept so a wrong date can be traced.
    published_raw: Mapped[Optional[str]] = mapped_column(String(120))
    #: The timestamp the feed or news search engine gave us, kept for reference
    #: only; it is never shown as the publication date.
    feed_published_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    published_checked_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    #: When the platform first saw the item. Stored for internal use (dedup,
    #: run statistics); it is not shown as a publication date.
    discovered_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    incident_type: Mapped[str] = mapped_column(String(60), default="other", index=True)
    categories: Mapped[Optional[list]] = mapped_column(JSONB, default=list)
    matched_keywords: Mapped[Optional[list]] = mapped_column(JSONB, default=list)
    governorate: Mapped[Optional[str]] = mapped_column(String(80), index=True)
    water_body: Mapped[Optional[str]] = mapped_column(String(120))
    location_text: Mapped[Optional[str]] = mapped_column(String(200))

    importance: Mapped[str] = mapped_column(String(20), default="normal", index=True)
    is_incident: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    importance_score: Mapped[float] = mapped_column(Float, default=0.0)
    relevance_score: Mapped[float] = mapped_column(Float, default=0.0)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)

    review_state: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    reviewed_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    misclassification_reports: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    incident_id: Mapped[Optional[int]] = mapped_column(ForeignKey("incidents.id", ondelete="SET NULL"), index=True)
    duplicate_of_id: Mapped[Optional[int]] = mapped_column(ForeignKey("articles.id", ondelete="SET NULL"))
    is_duplicate: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_update: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    dedup_score: Mapped[float] = mapped_column(Float, default=0.0)

    #: Set by every monitoring cycle from ``published_at``: an article older than
    #: the live window is archived. It is a derived flag, never the source of
    #: truth; queries filter on the publication date itself.
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="false")

    search_text: Mapped[str] = mapped_column(Text, default="")

    incident: Mapped[Optional[Incident]] = relationship(back_populates="articles")

    __table_args__ = (
        Index("ix_articles_importance_discovered", "importance", "discovered_at"),
        Index("ix_articles_type_discovered", "incident_type", "discovered_at"),
    )

    @property
    def published_label(self) -> str:
        return "غير متاح" if self.published_at is None else ""


class ArticleKeyword(Base):
    __tablename__ = "article_keywords"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), index=True)
    keyword_id: Mapped[int] = mapped_column(ForeignKey("keywords.id", ondelete="CASCADE"), index=True)

    __table_args__ = (UniqueConstraint("article_id", "keyword_id", name="uq_article_keyword"),)


class UserArticleState(Base):
    __tablename__ = "user_article_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"), index=True)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_important: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_saved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_hidden: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    note: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    __table_args__ = (UniqueConstraint("user_id", "article_id", name="uq_user_article"),)


class Notification(Base):
    """One central alert per incident (shared), fanned out per user."""

    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    incident_id: Mapped[Optional[int]] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), index=True)
    article_id: Mapped[Optional[int]] = mapped_column(ForeignKey("articles.id", ondelete="CASCADE"))
    level: Mapped[str] = mapped_column(String(20), default="normal", index=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    body: Mapped[str] = mapped_column(Text, default="")
    incident_type: Mapped[Optional[str]] = mapped_column(String(60))
    location_text: Mapped[Optional[str]] = mapped_column(String(200))
    event_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    source_name: Mapped[Optional[str]] = mapped_column(String(200))
    source_url: Mapped[Optional[str]] = mapped_column(Text)
    is_update: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class UserNotification(Base):
    __tablename__ = "user_notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    notification_id: Mapped[int] = mapped_column(
        ForeignKey("notifications.id", ondelete="CASCADE"), index=True
    )
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    read_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    __table_args__ = (UniqueConstraint("user_id", "notification_id", name="uq_user_notification"),)


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(Text, nullable=False)
    p256dh: Mapped[str] = mapped_column(String(255), nullable=False)
    auth: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (UniqueConstraint("endpoint", name="uq_push_endpoint"),)


class SearchLog(Base):
    __tablename__ = "search_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    query: Mapped[str] = mapped_column(String(300), default="")
    filters: Mapped[Optional[dict]] = mapped_column(JSONB, default=dict)
    result_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    actor_email: Mapped[str] = mapped_column(String(255), default="")
    action: Mapped[str] = mapped_column(String(80), nullable=False, index=True)
    target_type: Mapped[Optional[str]] = mapped_column(String(40))
    target_id: Mapped[Optional[str]] = mapped_column(String(40))
    detail: Mapped[str] = mapped_column(Text, default="")
    ip: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class SystemState(Base):
    """Key/value runtime state: engine heartbeat, run stats, settings toggles."""

    __tablename__ = "system_state"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[Optional[str]] = mapped_column(Text)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False
    )
