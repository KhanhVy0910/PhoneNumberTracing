"""Bing Search adapter using official Bing v7 API (if keyed) or public Bing RSS."""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import quote_plus

from app.core.phone_parser import ParsedPhone
from app.schemas.result import (
    SourceDiagnosticsSchema,
    SourceOutcome,
)
from app.sources.base import (
    BaseSearchProvider,
    ExecutionContext,
    RawSourceHit,
    SourceExecutionResult,
)
from app.utils.http_client import (
    classify_exception,
    fetch_with_retry,
    outcome_to_source_status,
    sanitize_message,
)
from app.utils.normalization import clean_snippet

_DIGITS_RE = re.compile(r"\D")
_QUERY_NUM_RE = re.compile(r'"([^"]+)"')


def _extract_query_digit_signatures(query_string: str) -> list[str]:
    """Extract normalized digit sequences (length >= 6) from quoted phone variants."""
    sigs: list[str] = []
    for raw in _QUERY_NUM_RE.findall(query_string):
        digits = _DIGITS_RE.sub("", raw)
        if len(digits) >= 6:
            sigs.append(digits)
            if len(digits) >= 7:
                sigs.append(digits[-7:])
    return list(dict.fromkeys(sigs))


def _hit_relates_to_query(title: str, snippet: str, url: str, sigs: list[str]) -> bool:
    """Reject unauthenticated Bing RSS decoy pages that share zero digits with the phone query."""
    if not sigs:
        return True
    haystack_digits = _DIGITS_RE.sub("", f"{title} {snippet} {url}")
    return any(sig in haystack_digits for sig in sigs)


class BingSearchAdapter(BaseSearchProvider):
    """Bing Search provider supporting official Bing API v7 and validated public Bing RSS."""

    _API_ENDPOINT = "https://api.bing.microsoft.com/v7.0/search"
    _RSS_ENDPOINT = "https://www.bing.com/search"

    async def search_query(
        self,
        query_string: str,
        ctx: ExecutionContext,
        limit: int = 12,
    ) -> tuple[SourceOutcome, list[RawSourceHit], Optional[str], Optional[SourceDiagnosticsSchema]]:
        api_key = ctx.settings.bing_search_api_key
        if api_key:
            return await self._search_api(query_string, api_key, ctx, limit)
        return await self._search_rss(query_string, ctx, limit)

    async def _search_api(
        self,
        query_string: str,
        api_key: str,
        ctx: ExecutionContext,
        limit: int,
    ) -> tuple[SourceOutcome, list[RawSourceHit], Optional[str], Optional[SourceDiagnosticsSchema]]:
        res = await fetch_with_retry(
            ctx.client,
            "GET",
            self._API_ENDPOINT,
            source_id=self.source_id,
            provider_config_status="configured",
            params={"q": query_string, "count": min(limit, 20), "textFormat": "Raw"},
            headers={"Ocp-Apim-Subscription-Key": api_key},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="api.bing.microsoft.com",
        )
        if res.outcome is not None:
            return res.outcome, [], res.error_message, res.diagnostics

        assert res.response is not None
        try:
            payload = res.response.json()
        except Exception as exc:
            outcome = classify_exception(exc)
            msg = sanitize_message(f"Invalid JSON from Bing API: {exc}")
            res.diagnostics.exception_class = type(exc).__name__
            res.diagnostics.sanitized_error_message = msg
            return outcome, [], msg, res.diagnostics

        pages = (payload.get("webPages") or {}).get("value") or []
        hits = [
            RawSourceHit(
                source_id=self.source_id,
                source_name=self.source_name,
                url=item.get("url", ""),
                title=clean_snippet(item.get("name", ""), max_length=180),
                snippet=clean_snippet(item.get("snippet", "")),
                category=self.category,
                query_used=query_string,
            )
            for item in pages
            if item.get("url")
        ]
        return (
            SourceOutcome.AVAILABLE if hits else SourceOutcome.NO_RESULTS,
            hits,
            None,
            res.diagnostics,
        )

    async def _search_rss(
        self,
        query_string: str,
        ctx: ExecutionContext,
        limit: int,
    ) -> tuple[SourceOutcome, list[RawSourceHit], Optional[str], Optional[SourceDiagnosticsSchema]]:
        url = f"{self._RSS_ENDPOINT}?q={quote_plus(query_string)}&format=rss&count={min(limit, 20)}"
        res = await fetch_with_retry(
            ctx.client,
            "GET",
            url,
            source_id=self.source_id,
            provider_config_status="missing_api_key",
            headers={"User-Agent": ctx.settings.browser_user_agent},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="www.bing.com",
        )
        if res.outcome is not None:
            return res.outcome, [], res.error_message, res.diagnostics

        assert res.response is not None
        text = res.response.text.strip()
        if not text.startswith("<?xml") and "<rss" not in text[:300]:
            msg = "Bing returned non-RSS response (configure BING_SEARCH_API_KEY in .env)"
            res.diagnostics.sanitized_error_message = msg
            return SourceOutcome.PARSING_ERROR, [], msg, res.diagnostics

        try:
            root = ET.fromstring(text)
        except ET.ParseError as exc:
            msg = sanitize_message(f"Failed to parse Bing RSS XML: {exc}")
            res.diagnostics.exception_class = "ParseError"
            res.diagnostics.sanitized_error_message = msg
            return SourceOutcome.PARSING_ERROR, [], msg, res.diagnostics

        raw_items = root.findall(".//item")[:limit]
        sigs = _extract_query_digit_signatures(query_string)
        hits: list[RawSourceHit] = []
        for item in raw_items:
            link = (item.findtext("link") or "").strip()
            title = clean_snippet(item.findtext("title") or "", max_length=180)
            desc = clean_snippet(item.findtext("description") or "")
            if not link:
                continue
            if sigs and not _hit_relates_to_query(title, desc, link, sigs):
                continue
            hits.append(
                RawSourceHit(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    url=link,
                    title=title or link,
                    snippet=desc,
                    category=self.category,
                    query_used=query_string,
                )
            )

        if raw_items and not hits and sigs:
            msg = (
                "Bing unauthenticated RSS returned unrelated fallback items; "
                "configure BING_SEARCH_API_KEY in .env for exact web search"
            )
            res.diagnostics.sanitized_error_message = msg
            return SourceOutcome.CONFIGURATION_ERROR, [], msg, res.diagnostics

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
        queries = ctx.query_generator.generate_web_queries(phone, include_documents=True)
        all_hits: list[RawSourceHit] = []
        last_diag: Optional[SourceDiagnosticsSchema] = None
        last_failure_outcome: Optional[SourceOutcome] = None
        last_failure_msg: Optional[str] = None
        any_succeeded = False

        for q in queries[:2]:
            outcome, hits, err, diag = await self.search_query(q.query_string, ctx, limit=12)
            last_diag = diag
            if outcome == SourceOutcome.AVAILABLE:
                any_succeeded = True
                all_hits.extend(hits)
            elif outcome == SourceOutcome.NO_RESULTS:
                any_succeeded = True
            else:
                last_failure_outcome = outcome
                last_failure_msg = err
                if outcome in (
                    SourceOutcome.CONFIGURATION_ERROR,
                    SourceOutcome.AUTH_REQUIRED,
                    SourceOutcome.CAPTCHA_REQUIRED,
                    SourceOutcome.RATE_LIMITED,
                ):
                    break

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if last_diag is None:
            last_diag = SourceDiagnosticsSchema(
                source_id=self.source_id,
                timestamp=datetime.now(timezone.utc).isoformat(),
                duration_ms=elapsed_ms,
                provider_config_status="configured" if ctx.settings.bing_search_api_key else "missing_api_key",
            )

        if all_hits:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=SourceOutcome.AVAILABLE,
                hits=all_hits,
                updated_status=outcome_to_source_status(SourceOutcome.AVAILABLE),
                duration_ms=elapsed_ms,
                diagnostics=last_diag,
            )

        if any_succeeded:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=SourceOutcome.NO_RESULTS,
                updated_status=outcome_to_source_status(SourceOutcome.NO_RESULTS),
                duration_ms=elapsed_ms,
                diagnostics=last_diag,
            )

        final_outcome = last_failure_outcome or SourceOutcome.UNKNOWN_ERROR
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=final_outcome,
            error_message=last_failure_msg,
            updated_status=outcome_to_source_status(final_outcome),
            duration_ms=elapsed_ms,
            diagnostics=last_diag,
        )
