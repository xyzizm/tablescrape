"""
Getting pages, politely.

Three things separate a scraper that works from one that gets the client's
IP banned on the first run:

  1. it honours robots.txt
  2. it waits between requests
  3. it backs off instead of hammering a server that is struggling

All three live here, so the rest of the codebase never has to think about them.
"""

from __future__ import annotations

import time
import urllib.robotparser
from typing import Dict, Optional
from urllib.parse import urljoin, urlparse

import requests

DEFAULT_USER_AGENT = (
    "TableScrape/0.1 (+https://github.com/) polite-scraper"
)
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class RobotsPolicy:
    """
    Caches one robots.txt per host and answers "may I fetch this URL?".

    A host whose robots.txt cannot be read is treated as allowed — that is
    what real crawlers do, since a missing file means no restrictions.
    """

    def __init__(self, user_agent: str = DEFAULT_USER_AGENT, timeout: int = 15):
        self.user_agent = user_agent
        self.timeout = timeout
        self._cache: Dict[str, Optional[urllib.robotparser.RobotFileParser]] = {}

    def _parser_for(self, url: str):
        parts = urlparse(url)
        host_key = f"{parts.scheme}://{parts.netloc}"

        if host_key in self._cache:
            return self._cache[host_key]

        parser = urllib.robotparser.RobotFileParser()
        robots_url = urljoin(host_key, "/robots.txt")
        try:
            response = requests.get(
                robots_url,
                timeout=self.timeout,
                headers={"User-Agent": self.user_agent},
            )
            if response.status_code == 200:
                parser.parse(response.text.splitlines())
            else:
                parser = None  # no robots.txt published -> no restrictions
        except requests.RequestException:
            parser = None  # unreachable -> do not block the whole job

        self._cache[host_key] = parser
        return parser

    def allowed(self, url: str) -> bool:
        parser = self._parser_for(url)
        if parser is None:
            return True
        return parser.can_fetch(self.user_agent, url)

    def crawl_delay(self, url: str) -> Optional[float]:
        """Site-requested delay, if it published one."""
        parser = self._parser_for(url)
        if parser is None:
            return None
        try:
            delay = parser.crawl_delay(self.user_agent)
        except Exception:
            return None
        return float(delay) if delay else None


class Fetcher:
    """
    Fetches pages with retries, backoff and a delay between requests.

    `respect_robots=False` exists because a client scraping their *own* site,
    or a site they have written permission for, should not be blocked by it.
    It is opt-in and defaults to the safe behaviour.
    """

    def __init__(
        self,
        user_agent: str = DEFAULT_USER_AGENT,
        delay: float = 1.0,
        timeout: int = 30,
        max_retries: int = 3,
        respect_robots: bool = True,
        headers: Optional[Dict[str, str]] = None,
    ):
        self.delay = max(float(delay), 0.0)
        self.timeout = timeout
        self.max_retries = max(int(max_retries), 1)
        self.respect_robots = respect_robots
        self.robots = RobotsPolicy(user_agent=user_agent, timeout=timeout)

        self.session = requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        if headers:
            self.session.headers.update(headers)

        self._last_request_at: float = 0.0

    def _wait_turn(self, url: str) -> None:
        """Sleep so we never exceed our own rate limit, or the site's."""
        delay = self.delay
        if self.respect_robots:
            site_delay = self.robots.crawl_delay(url)
            if site_delay is not None:
                delay = max(delay, site_delay)

        elapsed = time.monotonic() - self._last_request_at
        remaining = delay - elapsed
        if remaining > 0:
            time.sleep(remaining)

    def get(self, url: str) -> Optional[str]:
        """Return page HTML, or None if it could not be fetched."""
        if self.respect_robots and not self.robots.allowed(url):
            print(f"! robots.txt disallows {url} — skipping")
            return None

        for attempt in range(1, self.max_retries + 1):
            self._wait_turn(url)
            try:
                response = self.session.get(url, timeout=self.timeout)
                self._last_request_at = time.monotonic()
            except requests.RequestException as exc:
                print(f"! attempt {attempt}/{self.max_retries} failed: {exc}")
                self._last_request_at = time.monotonic()
                self._backoff(attempt)
                continue

            if response.status_code == 200:
                return response.text

            if response.status_code in RETRYABLE_STATUS:
                print(
                    f"! HTTP {response.status_code} on attempt "
                    f"{attempt}/{self.max_retries}"
                )
                self._backoff(attempt, response)
                continue

            # 404, 403 and friends will not improve by asking again.
            print(f"! HTTP {response.status_code} for {url} — giving up")
            return None

        print(f"! exhausted retries for {url}")
        return None

    def _backoff(self, attempt: int, response=None) -> None:
        """Exponential backoff, unless the server told us exactly how long."""
        if response is not None:
            retry_after = response.headers.get("Retry-After")
            if retry_after:
                try:
                    time.sleep(min(float(retry_after), 120))
                    return
                except (TypeError, ValueError):
                    pass
        time.sleep(min(2 ** attempt, 60))
