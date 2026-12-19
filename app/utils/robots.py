"""Lightweight async robots.txt checker with in-memory caching."""

from __future__ import annotations

import asyncio
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx


class RobotsTxtChecker:
    """Checks robots.txt permissions politely and caches parser results per origin."""

    def __init__(self, user_agent: str, enabled: bool = True, timeout: float = 4.0) -> None:
        self._user_agent = user_agent
        self._enabled = enabled
        self._timeout = timeout
        self._cache: dict[str, RobotFileParser | None] = {}
        self._lock = asyncio.Lock()

    async def is_allowed(self, url: str, client: httpx.AsyncClient | None = None) -> bool:
        """Return True if fetching the URL is permitted by robots.txt (or robots.txt absent)."""
        if not self._enabled:
            return True

        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            return False

        origin = f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
        async with self._lock:
            parser = self._cache.get(origin)
            found = origin in self._cache

        if not found:
            robots_url = f"{origin}/robots.txt"
            parser = await self._fetch_parser(robots_url, client)
            async with self._lock:
                self._cache[origin] = parser

        if parser is None:
            return True
        return parser.can_fetch(self._user_agent, url)

    async def _fetch_parser(
        self, robots_url: str, client: httpx.AsyncClient | None
    ) -> RobotFileParser | None:
        try:
            if client is not None:
                resp = await client.get(robots_url, timeout=self._timeout)
            else:
                async with httpx.AsyncClient(timeout=self._timeout, follow_redirects=True) as tmp:
                    resp = await tmp.get(robots_url)

            if resp.status_code >= 400:
                return None

            rp = RobotFileParser()
            rp.parse(resp.text.splitlines())
            return rp
        except Exception:
            return None
