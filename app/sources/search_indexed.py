"""Search-engine-indexed domain adapter for public websites without direct APIs."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import Optional

from app.core.phone_parser import ParsedPhone
from app.schemas.result import (
    SourceDiagnosticsSchema,
    SourceOutcome,
)
from app.sources.base import (
    BaseSourceAdapter,
    ExecutionContext,
    RawSourceHit,
    SourceExecutionResult,
)
from app.utils.http_client import outcome_to_source_status
from app.utils.normalization import extract_domain


def _domain_matches(url: str, target_domain: str) -> bool:
    host = extract_domain(url)
    target = target_domain.lower().strip().lstrip("www.")
    if not host or not target:
        return False
    return host == target or host.endswith(f".{target}")


class SearchIndexedDomainAdapter(BaseSourceAdapter):
    """Queries configured search providers with `site:<domain>` for publicly indexed content.

    Uses per-session provider_health cache so broken/unconfigured search providers
    are not hammered repeatedly across 37+ adapters.
    """

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        providers = ctx.search_provider_pool
        if not providers:
            msg = "No search provider enabled in Source Registry for site-indexed queries."
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=SourceOutcome.CONFIGURATION_ERROR,
                error_message=msg,
                updated_status=outcome_to_source_status(SourceOutcome.CONFIGURATION_ERROR),
                duration_ms=int((time.perf_counter() - started) * 1000),
                diagnostics=SourceDiagnosticsSchema(
                    source_id=self.source_id,
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    duration_ms=0,
                    sanitized_error_message=msg,
                    provider_config_status="via_search_provider",
                    attempts=0,
                ),
            )

        if ctx.rate_limiter.has_override(self.definition.domain):
            await ctx.rate_limiter.acquire(self.definition.domain)

        query = ctx.query_generator.generate_site_query(phone, self.definition.domain, max_variants=6)
        matched_hits: list[RawSourceHit] = []
        provider_failures: list[tuple[SourceOutcome, str]] = []
        last_diag: Optional[SourceDiagnosticsSchema] = None
        any_provider_succeeded = False

        for provider in providers:
            # Fast-skip providers known to be unconfigured or already failed in this session
            if hasattr(provider, "is_configured") and not provider.is_configured(ctx):
                provider_failures.append(
                    (
                        SourceOutcome.CONFIGURATION_ERROR,
                        f"{provider.source_name}: API key not configured",
                    )
                )
                continue

            async with ctx.provider_lock:
                cached = ctx.provider_health.get(provider.source_id)

            if cached is not None:
                cached_outcome, cached_msg = cached
                provider_failures.append((cached_outcome, f"{provider.source_name}: {cached_msg}"))
                continue

            outcome, hits, err, diag = await provider.search_query(query.query_string, ctx, limit=10)
            last_diag = diag
            if outcome in (SourceOutcome.AVAILABLE, SourceOutcome.NO_RESULTS):
                any_provider_succeeded = True
                for hit in hits:
                    if _domain_matches(hit.url, self.definition.domain):
                        matched_hits.append(
                            replace(
                                hit,
                                source_id=self.source_id,
                                source_name=self.source_name,
                                category=self.category,
                            )
                        )
                # Once an authoritative configured provider (e.g. Google/Serper or keyed Bing)
                # returns cleanly, stop instead of probing unkeyed fallback engines
                if matched_hits or (hasattr(provider, "is_configured") and provider.is_configured(ctx)):
                    break
            else:
                # Cache session-wide upstream provider outage/config/captcha/timeout failures
                if outcome in (
                    SourceOutcome.CONFIGURATION_ERROR,
                    SourceOutcome.AUTH_REQUIRED,
                    SourceOutcome.CAPTCHA_REQUIRED,
                    SourceOutcome.RATE_LIMITED,
                    SourceOutcome.TIMEOUT,
                    SourceOutcome.DNS_ERROR,
                    SourceOutcome.SSL_ERROR,
                ):
                    async with ctx.provider_lock:
                        ctx.provider_health[provider.source_id] = (outcome, err or outcome.value)
                provider_failures.append((outcome, f"{provider.source_name}: {err or outcome.value}"))

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if last_diag is not None:
            diag_copy = last_diag.model_copy(
                update={
                    "source_id": self.source_id,
                    "provider_config_status": "via_search_provider",
                }
            )
        else:
            diag_copy = SourceDiagnosticsSchema(
                source_id=self.source_id,
                timestamp=datetime.now(timezone.utc).isoformat(),
                duration_ms=elapsed_ms,
                provider_config_status="via_search_provider",
                attempts=0,
            )

        if matched_hits:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=SourceOutcome.AVAILABLE,
                hits=matched_hits,
                updated_status=outcome_to_source_status(SourceOutcome.AVAILABLE),
                duration_ms=elapsed_ms,
                diagnostics=diag_copy,
            )

        if any_provider_succeeded:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=SourceOutcome.NO_RESULTS,
                updated_status=outcome_to_source_status(SourceOutcome.NO_RESULTS),
                duration_ms=elapsed_ms,
                diagnostics=diag_copy,
            )

        # Pick most informative upstream failure outcome (prefer CONFIGURATION_ERROR if no provider keyed)
        outcomes = [o for o, _ in provider_failures]
        if outcomes and all(
            o in (SourceOutcome.CONFIGURATION_ERROR, SourceOutcome.CAPTCHA_REQUIRED, SourceOutcome.TIMEOUT)
            for o in outcomes
        ) and SourceOutcome.CONFIGURATION_ERROR in outcomes:
            final_outcome = SourceOutcome.CONFIGURATION_ERROR
            summary = (
                "No configured search provider available for site-indexed lookup "
                "(configure GOOGLE_CSE_API_KEY+CX, SERPER_API_KEY, or BING_SEARCH_API_KEY in .env)"
            )
        else:
            final_outcome = outcomes[0] if outcomes else SourceOutcome.CONFIGURATION_ERROR
            summary = "; ".join(m for _, m in provider_failures) or "Search providers unavailable"

        diag_copy.sanitized_error_message = summary
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=final_outcome,
            error_message=summary,
            updated_status=outcome_to_source_status(final_outcome),
            duration_ms=elapsed_ms,
            diagnostics=diag_copy,
        )
