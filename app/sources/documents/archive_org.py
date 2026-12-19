"""Internet Archive Advanced Search API adapter."""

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


class ArchiveOrgAdapter(BaseSourceAdapter):
    """Searches public archived texts and documents via archive.org advancedsearch.php."""

    _ENDPOINT = "https://archive.org/advancedsearch.php"

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        terms = ctx.query_generator.generate_direct_terms(phone, max_terms=3)
        query_expr = " OR ".join(f'"{t}"' for t in terms)

        res = await fetch_with_retry(
            ctx.client,
            "GET",
            self._ENDPOINT,
            source_id=self.source_id,
            provider_config_status="public_endpoint",
            params={
                "q": query_expr,
                "fl[]": ["identifier", "title", "description", "mediatype"],
                "rows": 10,
                "output": "json",
            },
            headers={"User-Agent": ctx.settings.user_agent},
            timeout=ctx.settings.request_timeout_seconds,
            max_retries=1,
            rate_limiter=ctx.rate_limiter,
            rate_limit_host="archive.org",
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
            docs = (res.response.json().get("response") or {}).get("docs") or []
        except Exception as exc:
            outcome = classify_exception(exc)
            msg = sanitize_message(f"Internet Archive invalid JSON: {exc}")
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
        for doc in docs:
            identifier = doc.get("identifier")
            if not identifier:
                continue
            title = doc.get("title") or identifier
            if isinstance(title, list):
                title = title[0] if title else identifier
            desc = doc.get("description") or f"Media type: {doc.get('mediatype', 'unknown')}"
            if isinstance(desc, list):
                desc = " ".join(str(x) for x in desc)
            hits.append(
                RawSourceHit(
                    source_id=self.source_id,
                    source_name=self.source_name,
                    url=f"https://archive.org/details/{identifier}",
                    title=clean_snippet(str(title), max_length=180),
                    snippet=clean_snippet(str(desc)),
                    category=self.category,
                    query_used=query_expr,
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
