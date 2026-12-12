"""Database engine, session factory and schema creation."""
from __future__ import annotations

import logging
from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import settings


class Base(DeclarativeBase):
    pass


engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=20,
    future=True,
)

SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, autoflush=False, future=True)


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional session for background work."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@event.listens_for(engine, "connect")
def _set_timezone(dbapi_connection, _record):  # pragma: no cover - driver hook
    try:
        with dbapi_connection.cursor() as cur:
            cur.execute("SET TIME ZONE 'UTC'")
    except Exception:
        pass


def init_db() -> None:
    """Create tables and the search indexes that SQLAlchemy cannot express."""
    from . import models  # noqa: F401  (register mappers)

    Base.metadata.create_all(bind=engine)
    core = [
        # Full-text search index: built into PostgreSQL, always available.
        (
            "CREATE INDEX IF NOT EXISTS ix_articles_search_fts ON articles "
            "USING GIN (to_tsvector('simple', coalesce(search_text,'')))",
            "فهرس البحث النصي الكامل",
        ),
        ("CREATE INDEX IF NOT EXISTS ix_articles_discovered_at ON articles (discovered_at DESC)", "فهرس تاريخ الاكتشاف"),
        ("CREATE INDEX IF NOT EXISTS ix_articles_published_at ON articles (published_at DESC)", "فهرس تاريخ النشر"),
        # publication-date provenance (added when the date source moved from the
        # feed to the article page itself)
        ("ALTER TABLE articles ADD COLUMN IF NOT EXISTS published_source VARCHAR(20) NOT NULL DEFAULT ''", "عمود مصدر تاريخ النشر"),
        ("ALTER TABLE articles ADD COLUMN IF NOT EXISTS published_raw VARCHAR(120)", "عمود القيمة الخام لتاريخ النشر"),
        ("ALTER TABLE articles ADD COLUMN IF NOT EXISTS feed_published_at TIMESTAMPTZ", "عمود تاريخ التغذية"),
        ("ALTER TABLE articles ADD COLUMN IF NOT EXISTS published_checked_at TIMESTAMPTZ", "عمود وقت التحقق من التاريخ"),
        ("ALTER TABLE articles ADD COLUMN IF NOT EXISTS is_archived BOOLEAN NOT NULL DEFAULT FALSE", "عمود الأرشيف"),
        ("CREATE INDEX IF NOT EXISTS ix_articles_is_archived ON articles (is_archived)", "فهرس الأرشيف"),
    ]
    optional = [
        # Present on managed PostgreSQL; skipped when the server was built
        # without contrib (the ILIKE fallback keeps search working).
        ("CREATE EXTENSION IF NOT EXISTS pg_trgm", "إضافة pg_trgm"),
        (
            "CREATE INDEX IF NOT EXISTS ix_articles_title_trgm ON articles "
            "USING GIN (normalized_title gin_trgm_ops)",
            "فهرس التشابه الثلاثي",
        ),
    ]
    _run_statements(core)
    _run_statements(optional)


def _run_statements(statements: list[tuple[str, str]]) -> None:
    """Run DDL statements in autocommit, one connection each.

    The connection must really be in AUTOCOMMIT: an implicit transaction is
    rolled back when the connection goes back to the pool, which silently threw
    away every ``ALTER TABLE ... ADD COLUMN`` this function was meant to apply.
    """
    log = logging.getLogger("marsad.db")
    for statement, label in statements:
        try:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
                conn.execute(text(statement))
        except Exception as exc:  # pragma: no cover - depends on the server build
            log.warning("skipped %s: %s", label, str(exc).splitlines()[0])
