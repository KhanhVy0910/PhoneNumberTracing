"""Chợ Tốt public ad-listing gateway API adapter."""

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


class ChototAdapter(BaseSourceAdapter):
    """Searches public classifieds listings on chotot.com via its public gateway API."""

    _ENDPOINT = "https://gateway.chotot.com/v1/public/ad-listing"

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        terms = ctx.query_generator.generate_direct_terms(phone, max_terms=2)
        hits: list[RawSourceHit] = []
        failures: list[tuple[SourceOutcome, str]] = []
        last_diag: Optional[SourceDiagnosticsSchema] = None
        any_succeeded = False

        for term in terms:
            res = await fetch_with_retry(
                ctx.client,
                "GET",
                self._ENDPOINT,
                source_id=self.source_id,
                provider_config_status="public_endpoint",
                params={"q": term, "limit": 10},
                headers={"User-Agent": ctx.settings.user_agent},
                timeout=ctx.settings.request_timeout_seconds,
                max_retries=1,
                rate_limiter=ctx.rate_limiter,
                rate_limit_host="gateway.chotot.com",
            )
            last_diag = res.diagnostics
            if res.outcome is not None:
                failures.append((res.outcome, res.error_message or res.outcome.value))
                continue

            assert res.response is not None
            try:
                ads = res.response.json().get("ads") or []
            except Exception as exc:
                outcome = classify_exception(exc)
                msg = sanitize_message(f"Chợ Tốt invalid JSON: {exc}")
                failures.append((outcome, msg or "Chợ Tốt invalid JSON"))
                continue

            any_succeeded = True
            for ad in ads:
                list_id = ad.get("list_id")
                if not list_id:
                    continue
                url = f"https://www.chotot.com/{list_id}.htm"
                title = clean_snippet(ad.get("subject") or f"Chợ Tốt #{list_id}", max_length=180)
                body = ad.get("body") or ""
                price = ad.get("price_string") or ""
                area = ad.get("area_name") or ""
                snippet = clean_snippet(f"{body} | {price} | {area}".strip(" |"))
                hits.append(
                    RawSourceHit(
                        source_id=self.source_id,
                        source_name=self.source_name,
                        url=url,
                        title=title,
                        snippet=snippet,
                        category=self.category,
                        query_used=term,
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
