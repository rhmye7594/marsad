"""Read the real publication moment from the publisher's own article page.

Why this module exists
----------------------
The feeds and news search engines we ingest are not authoritative about the
publication time. Checked on 12 December 2026 against the publishers' own pages:

* Bing News returned a timestamp 6 to 10 hours away from the moment the outlet
  says it published, for elbalad.news, gate.ahram.org.eg, rosaelyoussef.com,
  tahiamasr.com and altreeq.com;
* some outlets write their Cairo wall-clock time into JSON-LD with a ``Z``
  suffix (elbalad.news, cairo24.com), so treating that ``Z`` as UTC is wrong too.

So the article page itself is the only source we trust. A feed timestamp is kept
as a last resort only, and the interface labels it as such.

Order of preference, as the operator asked:
    1. JSON-LD ``datePublished`` (then ``dateCreated``)
    2. published-time metadata (``article:published_time`` and friends)
    3. the ``<time datetime>`` element in the article header
    4. the visible date in the article header
Nothing is invented: when the page carries no date the caller is told so and
keeps whatever it already had.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
from dataclasses import dataclass
from typing import Optional

from ..tzutil import CAIRO_TZ, UTC

log = logging.getLogger("marsad.pubdate")

#: Outlets we track publish in Egyptian local time. An explicit numeric offset in
#: the page always wins over this; it is only used for a bare ``Z`` or a naive
#: timestamp, which is the publisher's own wall clock.
DEFAULT_OUTLET_TZ = CAIRO_TZ

AR_MONTHS = {
    "يناير": 1, "فبراير": 2, "مارس": 3, "أبريل": 4, "ابريل": 4, "مايو": 5,
    "يونيو": 6, "يوليو": 7, "أغسطس": 8, "اغسطس": 8, "سبتمبر": 9,
    "أكتوبر": 10, "اكتوبر": 10, "نوفمبر": 11, "ديسمبر": 12,
}
AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

META_KEYS = (
    "article:published_time",
    "og:published_time",
    "published_time",
    "datepublished",
    "publishdate",
    "pubdate",
    "article.published",
    "dc.date.issued",
    "dc.date",
    "citation_publication_date",
    "sailthru.date",
    "parsely-pub-date",
    "article:published",
)

_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}):(\d{2})(?::(\d{2}))?\s*(Z|[+-]\d{2}:?\d{2})?$"
)
_US_RE = re.compile(
    r"^(\d{1,2})/(\d{1,2})/(\d{4})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([APap][Mm])?$"
)
_AR_TEXT_RE = re.compile(
    r"(\d{1,2})\s+(يناير|فبراير|مارس|أبريل|ابريل|مايو|يونيو|يوليو|أغسطس|اغسطس|سبتمبر|أكتوبر|اكتوبر|نوفمبر|ديسمبر)"
    r"\s+(\d{4})(?:[^\d]{0,12}(\d{1,2}):(\d{2})\s*(ص|م|AM|PM)?)?"
)
_NUM_TEXT_RE = re.compile(
    r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})\s*[- ,]?\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM|ص|م)?"
)
_TIME_TAG_RE = re.compile(r"<time\b[^>]*\bdatetime\s*=\s*[\"']([^\"']+)[\"'][^>]*>", re.I)


@dataclass
class PublicationDate:
    """The outcome of reading one article page."""

    published_at: Optional[dt.datetime] = None  # always UTC
    source: str = ""  # json-ld | meta | time-tag | visible
    raw_value: str = ""
    error: str = ""

    @property
    def found(self) -> bool:
        return self.published_at is not None


def _to_utc(year, month, day, hour, minute, second, offset, tz) -> Optional[dt.datetime]:
    try:
        base = dt.datetime(int(year), int(month), int(day), int(hour), int(minute), int(second or 0))
    except ValueError:
        return None
    if offset and offset.upper() != "Z":
        sign = 1 if offset[0] == "+" else -1
        digits = offset[1:].replace(":", "")
        delta = dt.timedelta(hours=int(digits[:2]), minutes=int(digits[2:4] or 0))
        return base.replace(tzinfo=dt.timezone(sign * delta)).astimezone(UTC)
    # A bare ``Z`` or no offset at all: this is the publisher's own wall clock.
    return base.replace(tzinfo=tz).astimezone(UTC)


def parse_publisher_timestamp(raw: str, tz=DEFAULT_OUTLET_TZ) -> Optional[dt.datetime]:
    """Parse one timestamp as the publisher wrote it, returning a UTC instant."""
    if not raw:
        return None
    text = str(raw).strip().translate(AR_DIGITS)
    match = _ISO_RE.match(text)
    if match:
        return _to_utc(*match.groups(), tz=tz)
    match = _US_RE.match(text)
    if match:
        month, day, year, hour, minute, second, meridiem = match.groups()
        hour = int(hour)
        if meridiem:
            meridiem = meridiem.upper()
            if meridiem == "PM" and hour < 12:
                hour += 12
            elif meridiem == "AM" and hour == 12:
                hour = 0
        return _to_utc(year, month, day, hour, minute, second, None, tz)
    return None


def _walk_jsonld(node, found: list[tuple[str, str]]) -> None:
    if isinstance(node, dict):
        for key in ("datePublished", "dateCreated", "dateModified"):
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                found.append((key, value.strip()))
        for value in node.values():
            if isinstance(value, (dict, list)):
                _walk_jsonld(value, found)
    elif isinstance(node, list):
        for item in node:
            _walk_jsonld(item, found)


def jsonld_dates(html: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for match in re.finditer(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", html, re.S | re.I):
        raw = match.group(1).strip()
        try:
            data = json.loads(raw)
        except Exception:
            try:  # tolerate trailing commas, a common CMS bug
                data = json.loads(re.sub(r",\s*([}\]])", r"\1", raw))
            except Exception:
                continue
        _walk_jsonld(data, found)
    return found


def meta_dates(html: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for match in re.finditer(r"<meta\b[^>]*>", html, re.I):
        tag = match.group(0)
        prop = re.search(r"(?:property|name|itemprop)\s*=\s*[\"']([^\"']+)[\"']", tag, re.I)
        content = re.search(r"content\s*=\s*[\"']([^\"']*)[\"']", tag, re.I)
        if not (prop and content):
            continue
        key = prop.group(1).strip().lower()
        if key in META_KEYS and key not in out:
            out[key] = content.group(1).strip()
    return out


def time_tag_dates(html: str) -> list[str]:
    out: list[str] = []
    for match in _TIME_TAG_RE.finditer(html[:120_000]):
        value = match.group(1).strip()
        if value and value not in out:
            out.append(value)
    return out[:6]


def _visible_text(html: str) -> str:
    text = re.sub(r"<script.*?</script>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<style.*?</style>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text.translate(AR_DIGITS))


def visible_dates(html: str) -> list[dt.datetime]:
    """Pull every date-looking string out of the visible text, in page order."""
    text = _visible_text(html)
    found: list[dt.datetime] = []
    for match in _AR_TEXT_RE.finditer(text):
        day, month_name, year, hour, minute, meridiem = match.groups()
        hour = int(hour) if hour else None
        if hour is not None and meridiem:
            if meridiem in ("م", "PM") and hour < 12:
                hour += 12
            elif meridiem in ("ص", "AM") and hour == 12:
                hour = 0
        value = _to_utc(year, AR_MONTHS[month_name], day, hour if hour is not None else 0, minute or 0, 0, None, DEFAULT_OUTLET_TZ)
        if value:
            found.append(value)
    for match in _NUM_TEXT_RE.finditer(text):
        day, month, year, hour, minute, second, meridiem = match.groups()
        hour = int(hour)
        if meridiem:
            if meridiem in ("PM", "م") and hour < 12:
                hour += 12
            elif meridiem in ("AM", "ص") and hour == 12:
                hour = 0
        value = _to_utc(year, month, day, hour, minute, second, None, DEFAULT_OUTLET_TZ)
        if value:
            found.append(value)
    found.sort()
    return found


def extract_publication(html: str, *, tz=DEFAULT_OUTLET_TZ, reference: Optional[dt.datetime] = None) -> PublicationDate:
    """Work out the publication instant from one article page."""
    result = PublicationDate()
    if not html:
        result.error = "صفحة فارغة"
        return result

    for key, value in jsonld_dates(html):
        if key not in ("datePublished", "dateCreated"):
            continue
        parsed = parse_publisher_timestamp(value, tz)
        if parsed:
            result.published_at, result.source, result.raw_value = parsed, "json-ld", value
            return result

    for key, value in meta_dates(html).items():
        parsed = parse_publisher_timestamp(value, tz)
        if parsed:
            result.published_at, result.source, result.raw_value = parsed, "meta", value
            return result

    for value in time_tag_dates(html):
        parsed = parse_publisher_timestamp(value, tz)
        if parsed:
            result.published_at, result.source, result.raw_value = parsed, "time-tag", value
            return result

    # Last resort: the visible date in the article header. Page chrome carries
    # unrelated dates (sidebar headlines, footer years), so a candidate is only
    # accepted when it sits close to the feed timestamp we already have.
    candidates = visible_dates(html)
    if candidates:
        chosen = None
        if reference is not None:
            limit = dt.timedelta(days=10)
            for candidate in candidates:
                if abs(candidate - reference) <= limit:
                    chosen = candidate
                    break
        if chosen is None and reference is None:
            chosen = candidates[0]
        if chosen is not None:
            result.published_at = chosen
            result.source = "visible"
            result.raw_value = chosen.astimezone(tz).strftime("%Y-%m-%d %H:%M")
            return result

    result.error = "لا يوجد تاريخ في صفحة الخبر"
    return result


def resolve_for_url(fetcher, url: str, *, tz=DEFAULT_OUTLET_TZ, reference: Optional[dt.datetime] = None) -> PublicationDate:
    """Fetch an article page politely and read its publication date."""
    if not url or not url.lower().startswith("http"):
        return PublicationDate(error="رابط غير صالح")
    fetched = fetcher.get(url)
    if not fetched.ok:
        return PublicationDate(error=fetched.error or "تعذر جلب صفحة الخبر")
    return extract_publication(fetched.text, tz=tz, reference=reference)
