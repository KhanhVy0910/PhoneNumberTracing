"""Stack Overflow public Search Excerpts API adapter."""

from __future__ import annotations

import time
from typing import Optional

from app.core.phone_parser import ParsedPhone
from app.schemas.result import SourceDiagnosticsSchema, SourceOutcome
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


class StackOverflowAdapter(BaseSourceAdapter):
    """Searches public Stack Overflow Q&A excerpts via StackExchange API v2.3."""

    _ENDPOINT = "https://api.stackexchange.com/2.3/search/excerpts"

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        has_key = bool(ctx.settings.stackexchange_key)
        terms = ctx.query_generator.generate_direct_terms(phone, max_terms=2)
        hits: list[RawSourceHit] = []
        failures: list[tuple[SourceOutcome, str]] = []
        last_diag: Optional[SourceDiagnosticsSchema] = None
        any_succeeded = False

        for term in terms:
            params = {
                "order": "desc",
                "sort": "relevance",
                "q": f'"{term}"',
                "site": "stackoverflow",
                "pagesize": 8,
            }
            if has_key:
                params["key"] = ctx.settings.stackexchange_key

            res = await fetch_with_retry(
                ctx.client,
                "GET",
                self._ENDPOINT,
                source_id=self.source_id,
                provider_config_status="configured" if has_key else "public_endpoint",
                params=params,
                headers={"User-Agent": ctx.settings.user_agent},
                timeout=ctx.settings.request_timeout_seconds,
                max_retries=1,
                rate_limiter=ctx.rate_limiter,
                rate_limit_host="api.stackexchange.com",
            )
            last_diag = res.diagnostics
            if res.outcome is not None:
                failures.append((res.outcome, res.error_message or res.outcome.value))
                continue

            assert res.response is not None
            try:
                items = res.response.json().get("items") or []
            except Exception as exc:
                outcome = classify_exception(exc)
                msg = sanitize_message(f"StackExchange invalid JSON: {exc}")
                failures.append((outcome, msg or "StackExchange invalid JSON"))
                continue

            any_succeeded = True
            for item in items:
                qid = item.get("question_id")
                if not qid:
                    continue
                url = f"https://stackoverflow.com/questions/{qid}"
                title = clean_snippet(
                    item.get("title") or f"Stack Overflow Question #{qid}", max_length=180
                )
                snippet = clean_snippet(item.get("excerpt") or item.get("body") or "")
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

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if hits:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=SourceOutcome.AVAILABLE,
                hits=hits,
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
        final_outcome = failures[0][0] if failures else SourceOutcome.UNKNOWN_ERROR
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=final_outcome,
            error_message="; ".join(m for _, m in failures),
            updated_status=outcome_to_source_status(final_outcome),
            duration_ms=elapsed_ms,
            diagnostics=last_diag,
        )
