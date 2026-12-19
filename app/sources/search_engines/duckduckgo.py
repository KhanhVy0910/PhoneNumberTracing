"""DuckDuckGo Search adapter using HTML endpoint while strictly respecting challenges."""

from __future__ import annotations

import time
from typing import Optional
from urllib.parse import parse_qs, unquote, urlparse

from bs4 import BeautifulSoup

from app.core.phone_parser import ParsedPhone
from app.schemas.result import SourceDiagnosticsSchema, SourceOutcome
from app.sources.base import (
    BaseSearchProvider,
    ExecutionContext,
    RawSourceHit,
    SourceExecutionResult,
)
from app.utils.http_client import (
    fetch_with_retry,
    has_captcha_challenge,
    outcome_to_source_status,
    sanitize_message,
)
from app.utils.normalization import clean_snippet


def _unwrap_ddg_url(href: str) -> str:
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if "duckduckgo.com" in (parsed.hostname or "") and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg:
            return unquote(uddg[0])
    return href


class DuckDuckGoAdapter(BaseSearchProvider):
    """DuckDuckGo public HTML search adapter; never bypasses anti-bot challenges."""

    _HTML_ENDPOINT = "https://html.duckduckgo.com/html/"

    async def search_query(
        self,
        query_string: str,
        ctx: ExecutionContext,
        limit: int = 10,
    ) -> tuple[SourceOutcome, list[RawSourceHit], Optional[str], Optional[SourceDiagnosticsSchema]]:
        res = await fetch_with_retry(
            ctx.client,
            "POST",
            self._HTML_ENDPOINT,
            source_id=self.source_id,
            provider_config_status="public_endpoint",
            data={"q": query_string},
            headers={"User-Agent": ctx.settings.browser_user_agent},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=0,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="html.duckduckgo.com",
        )
        if res.outcome is not None:
            return res.outcome, [], res.error_message, res.diagnostics

        assert res.response is not None
        if has_captcha_challenge(res.response.text):
            msg = "DuckDuckGo bot/CAPTCHA challenge returned (respected without bypass)"
            res.diagnostics.sanitized_error_message = msg
            return SourceOutcome.CAPTCHA_REQUIRED, [], msg, res.diagnostics

        try:
            soup = BeautifulSoup(res.response.text, "html.parser")
            if soup.find("html") is None:
                raise ValueError("Invalid HTML response from DuckDuckGo")
        except Exception as exc:
            msg = sanitize_message(f"DuckDuckGo HTML parsing error: {exc}")
            res.diagnostics.exception_class = type(exc).__name__
            res.diagnostics.sanitized_error_message = msg
            return SourceOutcome.PARSING_ERROR, [], msg, res.diagnostics

        hits: list[RawSourceHit] = []
        for row in soup.select(".result")[:limit]:
            anchor = row.select_one("a.result__a")
            if not anchor:
                continue
            url = _unwrap_ddg_url(anchor.get("href", ""))
            if not url.startswith("http"):
                continue
            title = clean_snippet(anchor.get_text(" ", strip=True), max_length=180)
            snippet_el = row.select_one(".result__snippet")
            snippet = clean_snippet(snippet_el.get_text(" ", strip=True) if snippet_el else "")
            hits.append(
                RawSourceHit(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    url=url,
                    title=title or url,
                    snippet=snippet,
                    category=self.category,
                    query_used=query_string,
                )
            )
        return (
            SourceOutcome.AVAILABLE if hits else SourceOutcome.NO_RESULTS,
            hits,
            None,
            res.diagnostics,
        )

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        query = ctx.query_generator.generate_web_queries(phone, include_documents=False)[0]
        outcome, hits, err, diag = await self.search_query(query.query_string, ctx, limit=10)
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=outcome,
            hits=hits,
            error_message=err,
            updated_status=outcome_to_source_status(outcome),
            duration_ms=elapsed_ms,
            diagnostics=diag,
        )
