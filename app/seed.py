"""Seed data: categories, the specification's keyword list, real news sources.

Everything here is editable afterwards from the dashboard.
"""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from .arabic import normalize
from .models import Category, Keyword, Source, SystemState
from .taxonomy import CATEGORIES, SEED_KEYWORDS

log = logging.getLogger("marsad.seed")

# Sources verified reachable at build time. The two news-search engines are what
# give wide Egyptian coverage; the direct feeds are the outlets that publish a
# public RSS feed we are allowed to read.
SOURCES = [
    {
        "name": "Google News (بحث بالكلمات المفتاحية)",
        "kind": "google_news",
        "url": "https://news.google.com/rss/search?q={q}&hl=ar&gl=EG&ceid=EG:ar",
        "outlet_domain": "news.google.com",
        "notes": "محرك بحث إخباري عام؛ الرابط المعروض هو رابط Google News، واسم الموقع الأصلي مذكور مع كل خبر.",
        "trust_weight": 0.9,
    },
    {
        "name": "Bing News (بحث بالكلمات المفتاحية)",
        "kind": "bing_news",
        "url": "https://www.bing.com/news/search?q={q}&format=RSS&setlang=ar&cc=EG",
        "outlet_domain": "bing.com",
        "notes": "محرك بحث إخباري يعيد الرابط الأصلي للخبر على موقع الصحيفة.",
        "trust_weight": 0.9,
    },
    {
        "name": "صدى البلد",
        "kind": "rss",
        "url": "https://www.elbalad.news/rss.aspx",
        "outlet_domain": "elbalad.news",
        "notes": "تغذية RSS رسمية.",
        "trust_weight": 1.0,
    },
    {
        "name": "مدى مصر",
        "kind": "rss",
        "url": "https://www.madamasr.com/feed/",
        "outlet_domain": "madamasr.com",
        "notes": "تغذية RSS رسمية.",
        "trust_weight": 1.0,
    },
    {
        "name": "Egypt Independent",
        "kind": "rss",
        "url": "https://www.egyptindependent.com/feed/",
        "outlet_domain": "egyptindependent.com",
        "notes": "تغذية RSS رسمية (بالإنجليزية).",
        "trust_weight": 0.8,
    },
]


def seed_categories(session: Session) -> int:
    created = 0
    for item in CATEGORIES:
        exists = session.scalar(select(Category).where(Category.slug == item["slug"]))
        if exists:
            continue
        session.add(
            Category(
                slug=item["slug"],
                name_ar=item["name_ar"],
                priority=item.get("priority", 100),
            )
        )
        created += 1
    return created


def seed_keywords(session: Session) -> int:
    created = 0
    for item in SEED_KEYWORDS:
        norm = normalize(item["term"])
        exists = session.scalar(select(Keyword).where(Keyword.normalized == norm))
        if exists:
            continue
        session.add(
            Keyword(
                term=item["term"],
                normalized=norm,
                synonyms=item.get("synonyms", []),
                category_hint=item.get("category_hint"),
                weight=item.get("weight", 1.0),
                is_active=True,
            )
        )
        created += 1
    return created


def seed_sources(session: Session) -> int:
    created = 0
    for item in SOURCES:
        exists = session.scalar(select(Source).where(Source.name == item["name"]))
        if exists:
            continue
        session.add(Source(**item))
        created += 1
    return created


def seed_state(session: Session) -> None:
    defaults = {
        "monitor_enabled": "true",
        "registration_open": "true",
    }
    for key, value in defaults.items():
        if session.get(SystemState, key) is None:
            session.add(SystemState(key=key, value=value))


def run_seed(session: Session) -> dict:
    result = {
        "categories": seed_categories(session),
        "keywords": seed_keywords(session),
        "sources": seed_sources(session),
    }
    seed_state(session)
    session.commit()
    log.info("seed done: %s", result)
    return result
