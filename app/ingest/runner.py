"""The monitoring cycle: fetch every active source, classify, deduplicate, store
and alert. One cycle is idempotent: an article whose URL was already stored is
skipped, so a restart or an overlapping run cannot ingest it twice.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import logging
from dataclasses import dataclass, field
from typing import Iterable, Optional
from urllib.parse import quote_plus, urlparse, urlunparse

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..classifier import classify
from ..config import settings
from ..dedup import SimilarityIndex, relation_for
from ..models import (
    Article,
    ArticleKeyword,
    Incident,
    Keyword,
    Source,
    SourceRun,
    SystemState,
)
from ..notifications import notify_for_article
from ..taxonomy import IMPORTANCE_LABELS
from ..tzutil import live_window_start
from .feeds import RawItem, feed_summary_text, parse_bing_news, parse_feed, parse_google_news
from .http import PoliteFetcher
from .pubdate import resolve_for_url

log = logging.getLogger("marsad.runner")

GOOGLE_TEMPLATE = "https://news.google.com/rss/search?q={q}&hl=ar&gl=EG&ceid=EG:ar"
BING_TEMPLATE = "https://www.bing.com/news/search?q={q}&format=RSS&setlang=ar&cc=EG"


@dataclass
class CycleStats:
    started_at: dt.datetime = field(default_factory=lambda: dt.datetime.now(dt.timezone.utc))
    sources_run: int = 0
    sources_failed: int = 0
    items_seen: int = 0
    items_new: int = 0
    items_relevant: int = 0
    items_duplicate: int = 0
    notifications: int = 0
    archived: int = 0
    restored: int = 0
    errors: list[str] = field(default_factory=list)
    duration_seconds: float = 0.0

    def as_dict(self) -> dict:
        return {
            "started_at": self.started_at.isoformat(),
            "sources_run": self.sources_run,
            "sources_failed": self.sources_failed,
            "items_seen": self.items_seen,
            "items_new": self.items_new,
            "items_relevant": self.items_relevant,
            "items_duplicate": self.items_duplicate,
            "notifications": self.notifications,
            "archived": self.archived,
            "restored": self.restored,
            "errors": self.errors[:10],
            "duration_seconds": round(self.duration_seconds, 1),
        }


class _DateBudget:
    """How many article pages this cycle may open to read the real date."""

    def __init__(self, limit: int):
        self.limit = max(0, int(limit))
        self.used = 0

    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    def take(self) -> bool:
        if self.remaining() <= 0:
            return False
        self.used += 1
        return True


def _fill_publication_date(fetcher: PoliteFetcher, article: Article, raw: RawItem, budget: _DateBudget) -> None:
    """Replace the feed's timestamp with the date the publisher's page shows.

    The feed value is kept in ``feed_published_at`` for reference and the
    provenance is recorded in ``published_source`` so the interface can say where
    a date came from. Nothing is invented: if the page has no date, the article
    keeps the feed value and is marked ``feed``; if there is no date anywhere the
    article is marked ``unavailable`` and shows «غير متاح».
    """
    article.feed_published_at = raw.published_at
    if not settings.date_lookup_enabled or not budget.take():
        article.published_source = "feed" if raw.published_at else "unavailable"
        article.published_checked_at = dt.datetime.now(dt.timezone.utc)
        return
    info = resolve_for_url(fetcher, article.url, reference=raw.published_at)
    article.published_checked_at = dt.datetime.now(dt.timezone.utc)
    if info.published_at:
        article.published_at = info.published_at
        article.published_source = info.source
        article.published_raw = (info.raw_value or "")[:120]
        return
    article.published_source = "feed" if raw.published_at else "unavailable"
    article.published_raw = (info.error or "")[:120]
    log.info("publication date not read for %s: %s", article.url, info.error)


def canonical_url(url: str) -> str:
    parsed = urlparse(url.strip())
    query = parsed.query
    # drop common tracking parameters, keep real ones
    if query:
        keep = [
            part
            for part in query.split("&")
            if not part.lower().startswith(("utm_", "fbclid", "gclid", "ref=", "oc="))
        ]
        query = "&".join(keep)
    path = parsed.path.rstrip("/")
    return urlunparse((parsed.scheme.lower(), parsed.netloc.lower(), path, "", query, ""))


def url_fingerprint(url: str) -> str:
    return hashlib.sha256(canonical_url(url).encode("utf-8")).hexdigest()


def active_keywords(session: Session) -> list[dict]:
    rows = session.scalars(select(Keyword).where(Keyword.is_active.is_(True))).all()
    return [
        {
            "id": kw.id,
            "term": kw.term,
            "synonyms": kw.synonyms or [],
            "weight": kw.weight,
            "category_hint": kw.category_hint,
            "is_active": kw.is_active,
        }
        for kw in rows
    ]


def _recent_rows(session: Session, days: int = 45, limit: int = 3000) -> list[dict]:
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    rows = session.execute(
        select(
            Article.id,
            Article.title,
            Article.incident_id,
            Article.incident_type,
            Article.governorate,
            Article.published_at,
        )
        .where(Article.discovered_at >= since)
        .order_by(Article.discovered_at.desc())
        .limit(limit)
    ).all()
    return [
        {
            "id": r.id,
            "title": r.title,
            "incident_id": r.incident_id,
            "incident_type": r.incident_type,
            "governorate": r.governorate,
            "published_at": r.published_at,
        }
        for r in rows
    ]


def _fetch_source(fetcher: PoliteFetcher, source: Source, keywords: list[dict], stats: CycleStats) -> list[RawItem]:
    limit = settings.max_items_per_feed
    if source.kind == "rss":
        result = fetcher.get(source.url, etag=source.etag, last_modified=source.last_modified)
        if not result.ok:
            raise RuntimeError(result.error or "تعذر جلب المصدر")
        if result.status == 304:
            return []
        source.etag = result.etag
        source.last_modified = result.last_modified
        return parse_feed(result, source_name=source.name, limit=limit)

    if source.kind == "google_news":
        items: list[RawItem] = []
        for kw in keywords:
            query = f"{kw['term']} when:45d"
            url = (source.url or GOOGLE_TEMPLATE).replace("{q}", quote_plus(query))
            result = fetcher.get(url)
            if not result.ok:
                stats.errors.append(f"{source.name}: {result.error}")
                continue
            try:
                items.extend(parse_google_news(result, limit=25))
            except Exception as exc:
                stats.errors.append(f"{source.name}: {exc}")
        return items

    if source.kind == "bing_news":
        items = []
        for kw in keywords:
            query = f"{kw['term']}"
            url = (source.url or BING_TEMPLATE).replace("{q}", quote_plus(query))
            result = fetcher.get(url)
            if not result.ok:
                stats.errors.append(f"{source.name}: {result.error}")
                continue
            try:
                items.extend(parse_bing_news(result, limit=20))
            except Exception as exc:
                stats.errors.append(f"{source.name}: {exc}")
        return items

    raise RuntimeError(f"نوع مصدر غير معروف: {source.kind}")


def _importance_rank(level: str) -> int:
    return {"critical": 3, "urgent": 2, "normal": 1}.get(level, 0)


def _store_item(
    session: Session,
    raw: RawItem,
    source: Source,
    keywords: list[dict],
    index: SimilarityIndex,
    stats: CycleStats,
    fetcher: PoliteFetcher,
    date_budget: _DateBudget,
) -> Optional[Article]:
    fingerprint = url_fingerprint(raw.url)
    existing = session.scalar(select(Article.id).where(Article.url_hash == fingerprint))
    if existing:
        return None

    body = feed_summary_text(raw)
    result = classify(raw.title, body, keywords, relevance_threshold=settings.relevance_threshold)
    if not result.relevant:
        return None
    stats.items_relevant += 1

    match = index.best_match(
        raw.title,
        incident_type=result.incident_type,
        governorate=result.governorate,
        threshold=settings.dedup_title_threshold,
    )

    incident: Optional[Incident] = None
    relation = None
    if match is not None:
        relation = relation_for(match.score, raw.title, body, match.published_at)
        if match.incident_id:
            incident = session.get(Incident, match.incident_id)
        if incident is None:
            incident = Incident(
                title=match.title,
                incident_type=match.incident_type,
                categories=[c["slug"] for c in result.categories],
                governorate=result.governorate or match.governorate,
                water_body=result.water_body,
                location_text=result.location_text,
                importance=result.importance,
                status="pending",
                first_seen_at=dt.datetime.now(dt.timezone.utc),
            )
            session.add(incident)
            session.flush()
            if match.article_id:
                session.execute(
                    update(Article).where(Article.id == match.article_id).values(incident_id=incident.id)
                )
    if incident is None:
        incident = Incident(
            title=raw.title,
            incident_type=result.incident_type,
            categories=[c["slug"] for c in result.categories],
            governorate=result.governorate,
            water_body=result.water_body,
            location_text=result.location_text,
            importance=result.importance,
            status="pending",
            first_seen_at=dt.datetime.now(dt.timezone.utc),
        )
        session.add(incident)
        session.flush()

    now = dt.datetime.now(dt.timezone.utc)
    article = Article(
        title=raw.title,
        normalized_title=raw.title,
        url=canonical_url(raw.url),
        url_hash=fingerprint,
        link_is_aggregator=raw.link_is_aggregator,
        outlet_name=raw.outlet_name,
        outlet_domain=raw.outlet_domain or (urlparse(raw.url).netloc if not raw.link_is_aggregator else ""),
        source_id=source.id,
        summary=result.summary or "",
        content_excerpt=body,
        published_at=raw.published_at,
        feed_published_at=raw.published_at,
        discovered_at=now,
        incident_type=result.incident_type,
        categories=[c["slug"] for c in result.categories],
        matched_keywords=result.matched_keywords,
        governorate=result.governorate,
        water_body=result.water_body,
        location_text=result.location_text,
        importance=result.importance,
        is_incident=result.is_incident,
        importance_score=result.importance_score,
        relevance_score=result.relevance,
        confidence=result.confidence,
        review_state="pending" if result.low_confidence else "pending",
        incident_id=incident.id,
        is_duplicate=(relation == "duplicate"),
        duplicate_of_id=match.article_id if relation == "duplicate" and match else None,
        is_update=(relation == "update"),
        dedup_score=match.score if match else 0.0,
        search_text="",
    )
    from ..arabic import normalize

    article.search_text = normalize(
        " ".join(
            [
                raw.title,
                body,
                article.outlet_name,
                article.governorate or "",
                article.water_body or "",
                " ".join(result.matched_keywords),
                " ".join(c["slug"] for c in result.categories),
            ]
        )
    )
    session.add(article)
    session.flush()

    # the feed date is only a starting point: read the real one from the page
    _fill_publication_date(fetcher, article, raw, date_budget)
    session.flush()

    # keyword links + hit counters
    matched_terms = set(result.matched_keywords)
    for kw in keywords:
        if kw["term"] in matched_terms:
            session.add(ArticleKeyword(article_id=article.id, keyword_id=kw["id"]))
            session.execute(update(Keyword).where(Keyword.id == kw["id"]).values(hits=Keyword.hits + 1))

    incident.article_count = (incident.article_count or 0) + 1
    incident.last_update_at = now
    if _importance_rank(result.importance) > _importance_rank(incident.importance):
        incident.importance = result.importance
    session.flush()

    notification = None
    if result.is_incident:
        notification = notify_for_article(session, article, incident, is_update=bool(relation == "update"))
    if notification:
        stats.notifications += 1

    index.add(
        {
            "id": article.id,
            "title": article.title,
            "incident_id": incident.id,
            "incident_type": article.incident_type,
            "governorate": article.governorate,
            "published_at": article.published_at,
        }
    )
    stats.items_new += 1
    return article


def archive_outside_window(session: Session) -> tuple[int, int]:
    """Keep ``articles.is_archived`` in step with the publication date.

    The flag is derived, never trusted: every cycle recomputes it from
    ``published_at`` so a row cannot stay "live" after its window has passed,
    and a row whose date was corrected back into the window is restored.
    Returns (archived, restored).
    """
    start = live_window_start()
    archived = (
        session.execute(
            update(Article)
            .where(
                Article.published_at.is_not(None),
                Article.published_at < start,
                Article.is_archived.is_(False),
            )
            .values(is_archived=True)
        ).rowcount
        or 0
    )
    restored = (
        session.execute(
            update(Article)
            .where(Article.published_at >= start, Article.is_archived.is_(True))
            .values(is_archived=False)
        ).rowcount
        or 0
    )
    return archived, restored


def run_cycle(session: Session, *, trigger: str = "scheduler", source_ids: Optional[Iterable[int]] = None) -> CycleStats:
    stats = CycleStats()
    keywords = active_keywords(session)
    if not keywords:
        log.warning("no active keywords; monitoring cycle skipped")
        stats.errors.append("لا توجد كلمات مفتاحية مفعّلة")
        _record_state(session, stats, trigger)
        return stats

    stmt = select(Source).where(Source.is_active.is_(True)).order_by(Source.id)
    if source_ids:
        stmt = stmt.where(Source.id.in_(list(source_ids)))
    sources = list(session.scalars(stmt))
    index = SimilarityIndex(_recent_rows(session))
    fetcher = PoliteFetcher()
    date_budget = _DateBudget(settings.date_lookup_max_per_cycle)

    try:
        for source in sources:
            run = SourceRun(source_id=source.id, started_at=dt.datetime.now(dt.timezone.utc))
            session.add(run)
            stats.sources_run += 1
            try:
                items = _fetch_source(fetcher, source, keywords, stats)
                stats.items_seen += len(items)
                for raw in items:
                    _store_item(session, raw, source, keywords, index, stats, fetcher, date_budget)
                source.last_run_at = dt.datetime.now(dt.timezone.utc)
                source.last_success_at = source.last_run_at
                source.last_error = None
                source.consecutive_failures = 0
                source.total_items = (source.total_items or 0) + len(items)
                run.ok = True
                run.items_found = len(items)
                run.finished_at = dt.datetime.now(dt.timezone.utc)
                session.commit()
            except Exception as exc:
                session.rollback()
                stats.sources_failed += 1
                message = str(exc)[:500]
                stats.errors.append(f"{source.name}: {message}")
                log.warning("source %s failed: %s", source.name, message)
                source = session.get(Source, source.id)
                if source is not None:
                    source.last_run_at = dt.datetime.now(dt.timezone.utc)
                    source.last_error = message
                    source.consecutive_failures = (source.consecutive_failures or 0) + 1
                run = SourceRun(
                    source_id=source.id if source else None,
                    started_at=dt.datetime.now(dt.timezone.utc),
                    finished_at=dt.datetime.now(dt.timezone.utc),
                    ok=False,
                    error=message,
                )
                session.add(run)
                session.commit()
    finally:
        fetcher.close()

    # the 24-hour window is enforced here, on every cycle, from the dates
    try:
        stats.archived, stats.restored = archive_outside_window(session)
        session.commit()
    except Exception as exc:  # pragma: no cover - defensive
        session.rollback()
        stats.errors.append(f"archive sweep: {exc}")
        log.warning("archive sweep failed: %s", exc)

    stats.duration_seconds = (dt.datetime.now(dt.timezone.utc) - stats.started_at).total_seconds()
    _record_state(session, stats, trigger)
    session.commit()
    log.info("cycle done: %s", stats.as_dict())
    return stats


def _record_state(session: Session, stats: CycleStats, trigger: str) -> None:
    import json

    payload = stats.as_dict()
    values = {
        "last_cycle_at": stats.started_at.isoformat(),
        "last_cycle_stats": json.dumps(payload, ensure_ascii=False),
        "last_cycle_trigger": trigger,
        "last_cycle_duration": str(round(stats.duration_seconds, 1)),
    }
    for key, value in values.items():
        state = session.get(SystemState, key)
        if state is None:
            session.add(SystemState(key=key, value=value))
        else:
            state.value = value
    session.flush()
