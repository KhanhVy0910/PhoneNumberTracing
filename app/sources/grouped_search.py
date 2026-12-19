"""Grouped search-indexed OSINT adapter for quota-efficient multi-domain queries."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import Optional

from app.core.phone_parser import ParsedPhone
from app.schemas.result import SourceCategory, SourceDiagnosticsSchema, SourceOutcome
from app.sources.base import (
    BaseSourceAdapter,
    ExecutionContext,
    RawSourceHit,
    SourceDefinition,
    SourceExecutionResult,
)
from app.utils.http_client import outcome_to_source_status
from app.utils.normalization import extract_domain


class GroupedSearchAdapter(BaseSourceAdapter):
    """Runs a grouped multi-domain or thematic OSINT query through the active search provider pool.

    Dramatically reduces Serper/API quota usage (~6 calls instead of ~37) while still
    covering social media, Zalo public mentions, forums/comments, recruitment, documents,
    and classifieds.
    """

    def __init__(
        self,
        definition: SourceDefinition,
        domains: list[str],
        domain_source_map: dict[str, SourceDefinition],
        extra_query_suffix: str = "",
        strict_domain_filter: bool = True,
    ) -> None:
        super().__init__(definition)
        self._domains = [d.lower().strip().lstrip("www.") for d in domains if d]
        self._domain_source_map = domain_source_map
        self._extra_query_suffix = extra_query_suffix.strip()
        self._strict_domain_filter = strict_domain_filter

    def _attribute_source(self, url: str) -> tuple[str, str, SourceCategory]:
        host = extract_domain(url)
        for domain, defn in self._domain_source_map.items():
            if host == domain or host.endswith(f".{domain}"):
                return defn.id, defn.name, defn.category
        return self.source_id, self.source_name, self.category

    def _matches_any_target_domain(self, url: str) -> bool:
        if not self._strict_domain_filter or not self._domains:
            return True
        host = extract_domain(url)
        return any(host == d or host.endswith(f".{d}") for d in self._domains)

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        providers = ctx.search_provider_pool
        if not providers:
            msg = "No search provider enabled in Source Registry."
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

        expr = ctx.query_generator.build_exact_or_expression(phone, max_variants=6)
        parts: list[str] = []
        if self._domains:
            sites = " OR ".join(f"site:{d}" for d in self._domains)
            parts.append(f"({sites})" if len(self._domains) > 1 else sites)
        parts.append(expr)
        if self._extra_query_suffix:
            parts.append(self._extra_query_suffix)
        query_string = " ".join(parts)

        matched_hits: list[RawSourceHit] = []
        provider_failures: list[tuple[SourceOutcome, str]] = []
        last_diag: Optional[SourceDiagnosticsSchema] = None
        any_succeeded = False

        for provider in providers:
            if hasattr(provider, "is_configured") and not provider.is_configured(ctx):
                provider_failures.append(
                    (SourceOutcome.CONFIGURATION_ERROR, f"{provider.source_name}: API key not configured")
                )
                continue

            async with ctx.provider_lock:
                cached = ctx.provider_health.get(provider.source_id)
            if cached is not None:
                provider_failures.append((cached[0], f"{provider.source_name}: {cached[1]}"))
                continue

            outcome, hits, err, diag = await provider.search_query(query_string, ctx, limit=10)
            last_diag = diag
            if outcome in (SourceOutcome.AVAILABLE, SourceOutcome.NO_RESULTS):
                any_succeeded = True
                for hit in hits:
                    if not self._matches_any_target_domain(hit.url):
                        continue
                    sid, sname, cat = self._attribute_source(hit.url)
                    matched_hits.append(
                        replace(
                            hit,
                            source_id=sid,
                            source_name=sname,
                            category=cat,
                        )
                    )
                if matched_hits or (hasattr(provider, "is_configured") and provider.is_configured(ctx)):
                    break
            else:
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
        diag_copy = (
            last_diag.model_copy(
                update={"source_id": self.source_id, "provider_config_status": "via_search_provider"}
            )
            if last_diag is not None
            else SourceDiagnosticsSchema(
                source_id=self.source_id,
                timestamp=datetime.now(timezone.utc).isoformat(),
                duration_ms=elapsed_ms,
                provider_config_status="via_search_provider",
                attempts=0,
            )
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
        if any_succeeded:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=SourceOutcome.NO_RESULTS,
                updated_status=outcome_to_source_status(SourceOutcome.NO_RESULTS),
                duration_ms=elapsed_ms,
                diagnostics=diag_copy,
            )
        final_outcome = provider_failures[0][0] if provider_failures else SourceOutcome.CONFIGURATION_ERROR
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
