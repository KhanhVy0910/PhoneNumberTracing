"""DocumentSearchService orchestrating Serper, Brave, and optional providers for document discovery."""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Optional

import httpx
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.document_processor import DocumentProcessor
from app.core.query_expansion import DocumentQueryExpander, ExpandedDocumentQuery
from app.core.query_generator import QueryGenerator
from app.core.relevance_scorer import DocumentRelevanceScorer
from app.schemas.document import (
    DocumentProviderStatus,
    DocumentSearchRequest,
    DocumentSearchResponse,
)
from app.schemas.result import SourceOutcome
from app.sources.base import BaseSearchProvider, ExecutionContext, RawSourceHit
from app.sources.registry import SourceRegistry
from app.utils.http_client import build_async_http_client
from app.utils.robots import RobotsTxtChecker
from app.utils.security import HostRateLimiter


class DocumentSearchService:
    """Coordinates search providers, normalization, deduplication, and relevance ranking."""

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self._registry = SourceRegistry(settings=self._settings)
        self._expander = DocumentQueryExpander()
        self._processor = DocumentProcessor()
        self._scorer = DocumentRelevanceScorer()

    def _select_providers(
        self,
        db: Session,
        requested_providers: Optional[list[str]],
    ) -> list[BaseSearchProvider]:
        _, pool = self._registry.get_active_adapters(db)
        by_id = {p.source_id: p for p in pool}

        if requested_providers:
            selected = [by_id[pid] for pid in requested_providers if pid in by_id]
            return selected

        # Default priority: Serper/Google & Brave first, then other configured providers
        ordered: list[BaseSearchProvider] = []
        for pid in ("google", "brave"):
            if pid in by_id:
                ordered.append(by_id[pid])
        return ordered

    async def search(
        self,
        db: Session,
        req: DocumentSearchRequest,
        client: Optional[httpx.AsyncClient] = None,
    ) -> DocumentSearchResponse:
        started = time.perf_counter()
        request_id = f"docreq_{uuid.uuid4().hex[:12]}"

        expanded_queries: list[ExpandedDocumentQuery] = self._expander.expand(
            query=req.query,
            context=req.context,
            domains=req.domains,
            include_unaccented_variant=req.include_unaccented_variant,
        )
        providers = self._select_providers(db, req.providers)

        owns_client = client is None
        if owns_client:
            client = build_async_http_client(self._settings)

        ctx = ExecutionContext(
            client=client,
            settings=self._settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(self._settings.rate_limit_delay_seconds),
            robots_checker=RobotsTxtChecker(
                user_agent=self._settings.user_agent,
                enabled=self._settings.respect_robots_txt,
            ),
            search_provider_pool=providers,
        )

        # Cap queries per provider to avoid unnecessary duplicate/excess quota calls
        queries_to_run = expanded_queries[:3]
        executed_query_strings = [q.query_string for q in queries_to_run]

        async def _run_provider(
            provider: BaseSearchProvider,
        ) -> tuple[DocumentProviderStatus, list[RawSourceHit]]:
            t0 = time.perf_counter()
            if hasattr(provider, "is_configured") and not provider.is_configured(ctx):
                return (
                    DocumentProviderStatus(
                        provider_id=provider.source_id,
                        provider_name=provider.source_name,
                        status=SourceOutcome.CONFIGURATION_ERROR.value,
                        result_count=0,
                        error_message=f"{provider.source_name} API key is not configured.",
                        duration_ms=int((time.perf_counter() - t0) * 1000),
                    ),
                    [],
                )

            provider_hits: list[RawSourceHit] = []
            last_err: Optional[str] = None
            last_status = SourceOutcome.NO_RESULTS.value
            any_ok = False

            for q in queries_to_run:
                try:
                    outcome, hits, err, _ = await asyncio.wait_for(
                        provider.search_query(q.query_string, ctx, limit=10),
                        timeout=max(self._settings.request_timeout_seconds * 1.5, 10.0),
                    )
                except asyncio.TimeoutError:
                    last_status = SourceOutcome.TIMEOUT.value
                    last_err = f"{provider.source_name} timed out"
                    break
                except Exception as exc:
                    last_status = SourceOutcome.UNKNOWN_ERROR.value
                    last_err = str(exc)
                    break

                if outcome in (SourceOutcome.AVAILABLE, SourceOutcome.NO_RESULTS):
                    any_ok = True
                    provider_hits.extend(hits)
                    if hits:
                        last_status = SourceOutcome.AVAILABLE.value
                else:
                    last_status = outcome.value
                    last_err = err
                    if outcome in (
                        SourceOutcome.CONFIGURATION_ERROR,
                        SourceOutcome.AUTH_REQUIRED,
                        SourceOutcome.RATE_LIMITED,
                        SourceOutcome.TIMEOUT,
                    ):
                        break

            final_status = (
                SourceOutcome.AVAILABLE.value
                if provider_hits
                else (SourceOutcome.NO_RESULTS.value if any_ok else last_status)
            )
            return (
                DocumentProviderStatus(
                    provider_id=provider.source_id,
                    provider_name=provider.source_name,
                    status=final_status,
                    result_count=len(provider_hits),
                    error_message=None if any_ok else last_err,
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                ),
                provider_hits,
            )

        try:
            provider_outcomes = await asyncio.gather(
                *(_run_provider(p) for p in providers),
                return_exceptions=False,
            )
        finally:
            if owns_client and client is not None:
                await client.aclose()

        provider_statuses: list[DocumentProviderStatus] = []
        all_raw_hits: list[RawSourceHit] = []
        for p_status, p_hits in provider_outcomes:
            provider_statuses.append(p_status)
            all_raw_hits.extend(p_hits)

        processed_docs, duplicate_count, _ = self._processor.process(all_raw_hits)
        scored_docs = [
            self._scorer.score(doc, query=req.query, context=req.context)
            for doc in processed_docs
        ]
        scored_docs.sort(
            key=lambda d: (
                -d.relevance_score,
                -d.text_match_score,
                -d.source_quality_score,
                d.title.lower(),
            )
        )
        ranked = scored_docs[: req.max_results]

        elapsed = round(time.perf_counter() - started, 2)
        return DocumentSearchResponse(
            request_id=request_id,
            query=req.query,
            context=req.context,
            queries_executed=executed_query_strings,
            total_results=len(ranked),
            duplicate_count=duplicate_count,
            duration_seconds=elapsed,
            provider_statuses=provider_statuses,
            results=ranked,
        )
