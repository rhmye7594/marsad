"""Feed parsers. Every parser returns plain facts taken from the feed itself."""
from __future__ import annotations

import calendar
import datetime as dt
import logging
from dataclasses import dataclass
from typing import Optional
from urllib.parse import parse_qs, urlparse

import feedparser

from ..arabic import clean_title, strip_html
from ..taxonomy import KNOWN_OUTLETS
from .http import FetchResult

log = logging.getLogger("marsad.feeds")


@dataclass
class RawItem:
    title: str
    url: str
    published_at: Optional[dt.datetime]
    summary_html: str = ""
    outlet_name: str = ""
    outlet_domain: str = ""
    link_is_aggregator: bool = False


def _published(entry) -> Optional[dt.datetime]:
    for key in ("published_parsed", "updated_parsed"):
        value = getattr(entry, key, None) or (entry.get(key) if hasattr(entry, "get") else None)
        if value:
            return dt.datetime.fromtimestamp(calendar.timegm(value), tz=dt.timezone.utc)
    return None


def _entry_summary(entry) -> str:
    for key in ("summary", "description"):
        value = entry.get(key) if hasattr(entry, "get") else None
        if value:
            return value
    contents = entry.get("content") if hasattr(entry, "get") else None
    if contents:
        return contents[0].get("value", "")
    return ""


def outlet_for_domain(domain: str) -> str:
    domain = (domain or "").lower().removeprefix("www.")
    for key, name in KNOWN_OUTLETS.items():
        if domain == key or domain.endswith("." + key):
            return name
    return domain


def parse_feed(result: FetchResult, *, source_name: str = "", aggregator: bool = False, limit: int = 60) -> list[RawItem]:
    parsed = feedparser.parse(result.content or result.text)
    if parsed.bozo and not parsed.entries:
        raise ValueError("محتوى غير صالح أو ليس تغذية RSS")
    items: list[RawItem] = []
    for entry in parsed.entries[:limit]:
        title = clean_title(entry.get("title", ""))
        link = entry.get("link", "")
        if not title or not link:
            continue
        domain = urlparse(link).netloc.lower().removeprefix("www.")
        items.append(
            RawItem(
                title=title,
                url=link,
                published_at=_published(entry),
                summary_html=_entry_summary(entry),
                outlet_name=source_name or outlet_for_domain(domain),
                outlet_domain=domain,
                link_is_aggregator=aggregator,
            )
        )
    return items


def parse_google_news(result: FetchResult, limit: int = 60) -> list[RawItem]:
    """Google News RSS: the link is an aggregator redirect, the outlet is in <source>."""
    parsed = feedparser.parse(result.content or result.text)
    if parsed.bozo and not parsed.entries:
        raise ValueError("رد غير صالح من Google News")
    items: list[RawItem] = []
    for entry in parsed.entries[:limit]:
        title = clean_title(entry.get("title", ""))
        link = entry.get("link", "")
        if not title or not link:
            continue
        source = entry.get("source") or {}
        outlet_name = (source.get("title") or "").strip() if hasattr(source, "get") else ""
        outlet_href = (source.get("href") or "") if hasattr(source, "get") else ""
        domain = urlparse(outlet_href).netloc.lower().removeprefix("www.") if outlet_href else ""
        items.append(
            RawItem(
                title=title,
                url=link,
                published_at=_published(entry),
                summary_html=_entry_summary(entry),
                outlet_name=outlet_name or outlet_for_domain(domain),
                outlet_domain=domain,
                link_is_aggregator=True,
            )
        )
    return items


def parse_bing_news(result: FetchResult, limit: int = 60) -> list[RawItem]:
    """Bing News RSS: the link wraps the publisher URL in a ``url=`` parameter."""
    parsed = feedparser.parse(result.content or result.text)
    if parsed.bozo and not parsed.entries:
        raise ValueError("رد غير صالح من Bing News")
    items: list[RawItem] = []
    for entry in parsed.entries[:limit]:
        title = clean_title(entry.get("title", ""))
        link = entry.get("link", "")
        if not title or not link:
            continue
        target = link
        if "url=" in link:
            query = parse_qs(urlparse(link).query)
            candidate = (query.get("url") or [""])[0]
            if candidate.startswith("http"):
                target = candidate
        domain = urlparse(target).netloc.lower().removeprefix("www.")
        items.append(
            RawItem(
                title=title,
                url=target,
                published_at=_published(entry),
                summary_html=_entry_summary(entry),
                outlet_name=outlet_for_domain(domain),
                outlet_domain=domain,
                link_is_aggregator=False,
            )
        )
    return items


def feed_summary_text(raw: RawItem, max_chars: int = 1500) -> str:
    return strip_html(raw.summary_html)[:max_chars]
