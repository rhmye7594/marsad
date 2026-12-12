"""Polite HTTP client: honest user agent, per-host rate limit, robots.txt."""
from __future__ import annotations

import logging
import time
import urllib.robotparser
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse

import httpx

from ..config import settings

log = logging.getLogger("marsad.http")


@dataclass
class FetchResult:
    ok: bool
    status: int = 0
    content: bytes = b""
    text: str = ""
    error: str = ""
    etag: Optional[str] = None
    last_modified: Optional[str] = None
    final_url: str = ""


class PoliteFetcher:
    def __init__(self, user_agent: Optional[str] = None, min_delay: Optional[float] = None):
        self.user_agent = user_agent or settings.crawler_user_agent
        self.min_delay = settings.host_min_delay_seconds if min_delay is None else min_delay
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser] = {}
        self._client = httpx.Client(
            headers={
                "User-Agent": self.user_agent,
                "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/html;q=0.8, */*;q=0.5",
                "Accept-Language": "ar,en;q=0.6",
            },
            timeout=settings.http_timeout,
            follow_redirects=True,
        )

    def close(self) -> None:
        self._client.close()

    def _wait_turn(self, host: str) -> None:
        last = self._last_request.get(host)
        if last is not None:
            elapsed = time.monotonic() - last
            if elapsed < self.min_delay:
                time.sleep(self.min_delay - elapsed)
        self._last_request[host] = time.monotonic()

    def robots_allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return False
        host = parsed.netloc
        if host not in self._robots:
            parser = urllib.robotparser.RobotFileParser()
            robots_url = f"{parsed.scheme}://{host}/robots.txt"
            try:
                self._wait_turn(host)
                response = self._client.get(robots_url)
                if response.status_code == 200:
                    parser.parse(response.text.splitlines())
                else:
                    parser.parse([])
            except Exception:
                parser.parse([])
            self._robots[host] = parser
        parser = self._robots[host]
        try:
            return parser.can_fetch(self.user_agent, url)
        except Exception:
            return True

    def get(
        self,
        url: str,
        *,
        etag: Optional[str] = None,
        last_modified: Optional[str] = None,
        respect_robots: bool = True,
    ) -> FetchResult:
        parsed = urlparse(url)
        host = parsed.netloc
        if not host:
            return FetchResult(ok=False, error="رابط غير صالح")
        if respect_robots and not self.robots_allowed(url):
            return FetchResult(ok=False, error="robots.txt يمنع الوصول لهذا المسار")

        headers = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        self._wait_turn(host)
        try:
            response = self._client.get(url, headers=headers)
        except Exception as exc:
            log.warning("fetch failed %s: %s", url, exc)
            return FetchResult(ok=False, error=f"تعذر الاتصال بالمصدر: {exc.__class__.__name__}")

        if response.status_code == 304:
            return FetchResult(ok=True, status=304, etag=etag, last_modified=last_modified, final_url=str(response.url))
        if response.status_code >= 400:
            return FetchResult(
                ok=False,
                status=response.status_code,
                error=f"المصدر رد بحالة HTTP {response.status_code}",
                final_url=str(response.url),
            )
        return FetchResult(
            ok=True,
            status=response.status_code,
            content=response.content,
            text=response.text,
            etag=response.headers.get("etag"),
            last_modified=response.headers.get("last-modified"),
            final_url=str(response.url),
        )
