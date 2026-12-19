"""OpenAlex and Crossref public academic metadata API adapters."""

from __future__ import annotations

import time

from app.core.phone_parser import ParsedPhone
from app.schemas.result import SourceOutcome
from app.sources.base import (
    BaseSourceAdapter,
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


class OpenAlexAdapter(BaseSourceAdapter):
    """Searches public scholarly works metadata via api.openalex.org."""

    _ENDPOINT = "https://api.openalex.org/works"

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        term = phone.national if phone.info.region_code == "KW" else f'"{phone.national}"'
        res = await fetch_with_retry(
            ctx.client,
            "GET",
            self._ENDPOINT,
            source_id=self.source_id,
            provider_config_status="public_endpoint",
            params={"search": term, "per-page": 8},
            headers={"User-Agent": ctx.settings.user_agent},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="api.openalex.org",
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        if res.outcome is not None:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=res.outcome,
                error_message=res.error_message,
                updated_status=outcome_to_source_status(res.outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        assert res.response is not None
        try:
            results = res.response.json().get("results") or []
        except Exception as exc:
            outcome = classify_exception(exc)
            msg = sanitize_message(f"OpenAlex invalid JSON: {exc}")
            res.diagnostics.exception_class = type(exc).__name__
            res.diagnostics.sanitized_error_message = msg
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=outcome,
                error_message=msg,
                updated_status=outcome_to_source_status(outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        hits: list[RawSourceHit] = []
        for work in results:
            url = work.get("doi") or work.get("id")
            if not url:
                continue
            title = clean_snippet(work.get("title") or "OpenAlex Work", max_length=180)
            year = work.get("publication_year") or ""
            snippet = clean_snippet(
                f"OpenAlex scholarly work ({year}) — {work.get('type', 'article')} | {work.get('id', '')}"
            )
            hits.append(
                RawSourceHit(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    url=url,
                    title=title,
                    snippet=snippet,
                    category=self.category,
                    query_used=f'"{term}"',
                )
            )
        outcome = SourceOutcome.AVAILABLE if hits else SourceOutcome.NO_RESULTS
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=outcome,
            hits=hits,
            updated_status=outcome_to_source_status(outcome),
            duration_ms=elapsed_ms,
            diagnostics=res.diagnostics,
        )


class CrossrefAdapter(BaseSourceAdapter):
    """Searches scholarly metadata via api.crossref.org."""

    _ENDPOINT = "https://api.crossref.org/works"

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        term = phone.national if phone.info.region_code == "KW" else f'"{phone.national}"'
        res = await fetch_with_retry(
            ctx.client,
            "GET",
            self._ENDPOINT,
            source_id=self.source_id,
            provider_config_status="public_endpoint",
            params={"query": term, "rows": 8},
            headers={"User-Agent": ctx.settings.user_agent},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="api.crossref.org",
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        if res.outcome is not None:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=res.outcome,
                error_message=res.error_message,
                updated_status=outcome_to_source_status(res.outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        assert res.response is not None
        try:
            items = (res.response.json().get("message") or {}).get("items") or []
        except Exception as exc:
            outcome = classify_exception(exc)
            msg = sanitize_message(f"Crossref invalid JSON: {exc}")
            res.diagnostics.exception_class = type(exc).__name__
            res.diagnostics.sanitized_error_message = msg
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=outcome,
                error_message=msg,
                updated_status=outcome_to_source_status(outcome),
                duration_ms=elapsed_ms,
                diagnostics=res.diagnostics,
            )

        hits: list[RawSourceHit] = []
        for item in items:
            url = item.get("URL")
            if not url:
                continue
            titles = item.get("title") or ["Crossref Record"]
            title = clean_snippet(titles[0] if titles else "Crossref Record", max_length=180)
            publisher = item.get("publisher") or ""
            snippet = clean_snippet(f"Crossref DOI metadata — {publisher} | {item.get('DOI', '')}")
            hits.append(
                RawSourceHit(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    url=url,
                    title=title,
                    snippet=snippet,
                    category=self.category,
                    query_used=f'"{term}"',
                )
            )
        outcome = SourceOutcome.AVAILABLE if hits else SourceOutcome.NO_RESULTS
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=outcome,
            hits=hits,
            updated_status=outcome_to_source_status(outcome),
            duration_ms=elapsed_ms,
            diagnostics=res.diagnostics,
        )
