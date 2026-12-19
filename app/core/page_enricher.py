"""SSRF-safe, robots.txt-respecting public page enrichment for AI OSINT synthesis."""

from __future__ import annotations

import asyncio
import re
from typing import Optional

import httpx
from bs4 import BeautifulSoup

from app.config import Settings
from app.schemas.result import SearchResultSchema
from app.utils.normalization import clean_snippet
from app.utils.robots import RobotsTxtChecker
from app.utils.security import is_safe_public_url

# Domains that require login or block non-browser scraping (skip cleanly without hitting them)
_SKIP_DIRECT_FETCH_DOMAINS = (
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "threads.net",
    "linkedin.com",
    "x.com",
    "twitter.com",
    "voz.vn",
    "reddit.com",
    "shopee.vn",
    "tiki.vn",
    "scribd.com",
    "studocu.com",
    "academia.edu",
    "researchgate.net",
)

_MAX_HTML_BYTES = 250_000


def _should_skip_domain(domain: str) -> bool:
    d = (domain or "").lower()
    return any(d == blocked or d.endswith(f".{blocked}") for blocked in _SKIP_DIRECT_FETCH_DOMAINS)


def _extract_focused_excerpt(html_text: str, phone_masked: str, max_chars: int = 700) -> str:
    """Extract meta description + visible text centered around contact/phone context."""
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer"]):
        tag.decompose()

    parts: list[str] = []
    meta_desc = soup.find("meta", attrs={"name": re.compile("^description$", re.I)})
    if meta_desc and meta_desc.get("content"):
        parts.append(clean_snippet(meta_desc.get("content"), max_length=220))

    og_desc = soup.find("meta", attrs={"property": re.compile("^og:description$", re.I)})
    if og_desc and og_desc.get("content"):
        og_txt = clean_snippet(og_desc.get("content"), max_length=220)
        if og_txt and og_txt not in parts:
            parts.append(og_txt)

    body_text = clean_snippet(soup.get_text(" ", strip=True), max_length=3500)
    if body_text:
        # Locate last 3 digits from masked phone (always visible in mask) or contact keyword
        tail = re.sub(r"\D", "", phone_masked)[-3:]
        anchor = -1
        if tail:
            anchor = body_text.find(tail)
        if anchor == -1:
            for kw in ("liên hệ", "hotline", "điện thoại", "zalo", "contact", "tuyển dụng"):
                idx = body_text.lower().find(kw)
                if idx != -1:
                    anchor = idx
                    break
        if anchor != -1:
            start = max(0, anchor - 220)
            end = min(len(body_text), anchor + 380)
            excerpt = body_text[start:end].strip()
        else:
            excerpt = body_text[:450]
        if excerpt and excerpt not in parts:
            parts.append(excerpt)

    combined = " | ".join(p for p in parts if p)
    return combined[:max_chars]


class PublicPageEnricher:
    """Fetches public page context safely for top non-walled URLs before AI synthesis."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def enrich(
        self,
        results: list[SearchResultSchema],
        phone_masked: str,
        max_pages: int = 5,
        client: Optional[httpx.AsyncClient] = None,
    ) -> dict[str, str]:
        """Return mapping {url: extracted_public_excerpt} for eligible public URLs."""
        candidates = [
            r
            for r in results
            if not _should_skip_domain(r.domain)
            and not r.url.lower().split("?", 1)[0].endswith((".pdf", ".doc", ".docx", ".xls", ".xlsx"))
        ][:max_pages]
        if not candidates:
            return {}

        robots = RobotsTxtChecker(
            user_agent=self._settings.user_agent,
            enabled=self._settings.respect_robots_txt,
            timeout=3.0,
        )
        owns_client = client is None
        if owns_client:
            client = httpx.AsyncClient(follow_redirects=True, timeout=5.0)

        async def _fetch_one(item: SearchResultSchema) -> tuple[str, str]:
            safe, _ = await asyncio.to_thread(is_safe_public_url, item.url, True)
            if not safe:
                return item.url, ""
            try:
                allowed = await robots.is_allowed(item.url, client)
                if not allowed:
                    return item.url, ""
                resp = await client.get(
                    item.url,
                    headers={"User-Agent": self._settings.user_agent},
                    timeout=5.0,
                )
                if resp.status_code != 200:
                    return item.url, ""
                ct = (resp.headers.get("content-type") or "").lower()
                if "text/html" not in ct and "text/plain" not in ct:
                    return item.url, ""
                text = resp.text[:_MAX_HTML_BYTES]
                excerpt = _extract_focused_excerpt(text, phone_masked)
                return item.url, excerpt
            except Exception:
                return item.url, ""

        try:
            pairs = await asyncio.gather(*(_fetch_one(c) for c in candidates))
            return {url: txt for url, txt in pairs if txt}
        finally:
            if owns_client and client is not None:
                await client.aclose()
