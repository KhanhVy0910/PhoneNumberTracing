"""Google Search adapter via Google Custom Search JSON API or Serper.dev."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Optional

from app.core.phone_parser import ParsedPhone
from app.schemas.result import SourceDiagnosticsSchema, SourceOutcome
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


class GoogleSearchAdapter(BaseSearchProvider):
    """Google Search provider requiring GOOGLE_CSE_API_KEY+GOOGLE_CSE_CX or SERPER_API_KEY."""

    _CSE_ENDPOINT = "https://www.googleapis.com/customsearch/v1"
    _SERPER_ENDPOINT = "https://google.serper.dev/search"

    def is_configured(self, ctx: ExecutionContext) -> bool:
        s = ctx.settings
        return bool((s.google_cse_api_key and s.google_cse_cx) or s.serper_api_key)

    async def search_query(
        self,
        query_string: str,
        ctx: ExecutionContext,
        limit: int = 10,
    ) -> tuple[SourceOutcome, list[RawSourceHit], Optional[str], Optional[SourceDiagnosticsSchema]]:
        s = ctx.settings
        if s.google_cse_api_key and s.google_cse_cx:
            return await self._search_cse(
                query_string, s.google_cse_api_key, s.google_cse_cx, ctx, limit
            )
        if s.serper_api_key:
            return await self._search_serper(query_string, s.serper_api_key, ctx, limit)

        msg = (
            "Google Search API credentials missing "
            "(configure GOOGLE_CSE_API_KEY + GOOGLE_CSE_CX or SERPER_API_KEY in .env)"
        )
        diag = SourceDiagnosticsSchema(
            source_id=self.source_id,
            timestamp=datetime.now(timezone.utc).isoformat(),
            duration_ms=0,
            sanitized_error_message=msg,
            provider_config_status="missing_api_key",
            attempts=0,
        )
        return SourceOutcome.CONFIGURATION_ERROR, [], msg, diag

    async def _search_cse(
        self,
        query_string: str,
        api_key: str,
        cx: str,
        ctx: ExecutionContext,
        limit: int,
    ) -> tuple[SourceOutcome, list[RawSourceHit], Optional[str], Optional[SourceDiagnosticsSchema]]:
        res = await fetch_with_retry(
            ctx.client,
            "GET",
            self._CSE_ENDPOINT,
            source_id=self.source_id,
            provider_config_status="configured",
            params={"key": api_key, "cx": cx, "q": query_string, "num": min(limit, 10)},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="www.googleapis.com",
        )
        if res.outcome is not None:
            return res.outcome, [], res.error_message, res.diagnostics

        assert res.response is not None
        try:
            items = res.response.json().get("items") or []
        except Exception as exc:
            outcome = classify_exception(exc)
            msg = sanitize_message(f"Invalid JSON from Google CSE: {exc}")
            res.diagnostics.exception_class = type(exc).__name__
            res.diagnostics.sanitized_error_message = msg
            return outcome, [], msg, res.diagnostics

        hits = [
            RawSourceHit(
                source_id=self.source_id,
                source_name=self.source_name,
                url=item.get("link", ""),
                title=clean_snippet(item.get("title", ""), max_length=180),
                snippet=clean_snippet(item.get("snippet", "")),
                category=self.category,
                query_used=query_string,
            )
            for item in items
            if item.get("link")
        ]
        return (
            SourceOutcome.AVAILABLE if hits else SourceOutcome.NO_RESULTS,
            hits,
            None,
            res.diagnostics,
        )

    async def _search_serper(
        self,
        query_string: str,
        api_key: str,
        ctx: ExecutionContext,
        limit: int,
    ) -> tuple[SourceOutcome, list[RawSourceHit], Optional[str], Optional[SourceDiagnosticsSchema]]:
        gl = (ctx.settings.default_region or "vn").lower()
        body: dict[str, object] = {"q": query_string, "num": min(limit, 10), "gl": gl}
        if gl == "vn":
            body["hl"] = "vi"
        res = await fetch_with_retry(
            ctx.client,
            "POST",
            self._SERPER_ENDPOINT,
            source_id=self.source_id,
            provider_config_status="configured",
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json_body=body,
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="google.serper.dev",
        )
        if res.outcome is not None:
            return res.outcome, [], res.error_message, res.diagnostics

        assert res.response is not None
        try:
            organic = res.response.json().get("organic") or []
        except Exception as exc:
            outcome = classify_exception(exc)
            msg = sanitize_message(f"Invalid JSON from Serper: {exc}")
            res.diagnostics.exception_class = type(exc).__name__
            res.diagnostics.sanitized_error_message = msg
            return outcome, [], msg, res.diagnostics

        hits = [
            RawSourceHit(
                source_id=self.source_id,
                source_name=self.source_name,
                url=item.get("link", ""),
                title=clean_snippet(item.get("title", ""), max_length=180),
                snippet=clean_snippet(item.get("snippet", "")),
                category=self.category,
                query_used=query_string,
            )
            for item in organic
            if item.get("link")
        ]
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
        if not self.is_configured(ctx):
            outcome, _, err, diag = await self.search_query("", ctx)
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=outcome,
                error_message=err,
                updated_status=outcome_to_source_status(outcome),
                duration_ms=int((time.perf_counter() - started) * 1000),
                diagnostics=diag,
            )

        queries = ctx.query_generator.generate_web_queries(phone, include_documents=True)
        all_hits: list[RawSourceHit] = []
        last_diag: Optional[SourceDiagnosticsSchema] = None
        last_failure_outcome: Optional[SourceOutcome] = None
        last_failure_msg: Optional[str] = None
        any_succeeded = False

        for q in queries[:3]:
            outcome, hits, err, diag = await self.search_query(q.query_string, ctx, limit=10)
            last_diag = diag
            if outcome == SourceOutcome.AVAILABLE:
                any_succeeded = True
                all_hits.extend(hits)
            elif outcome == SourceOutcome.NO_RESULTS:
                any_succeeded = True
            else:
                last_failure_outcome = outcome
                last_failure_msg = err
                break

        elapsed_ms = int((time.perf_counter() - started) * 1000)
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
