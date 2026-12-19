"""Async Search Orchestrator with bounded concurrency, timeouts, cancellation, and live progress."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Awaitable, Callable, Optional

import httpx

from app.config import Settings
from app.core.phone_parser import ParsedPhone
from app.core.query_generator import QueryGenerator
from app.schemas.result import (
    SourceCategory,
    SourceDiagnosticsSchema,
    SourceOutcome,
    SourceProgressSchema,
)
from app.sources.base import (
    BaseSearchProvider,
    BaseSourceAdapter,
    ExecutionContext,
    RawSourceHit,
    SourceExecutionResult,
)
from app.utils.http_client import (
    build_async_http_client,
    classify_exception,
    outcome_to_source_status,
    sanitize_message,
)
from app.utils.robots import RobotsTxtChecker
from app.utils.security import HostRateLimiter

logger = logging.getLogger("phonescope.orchestrator")

ProgressCallback = Callable[[SourceProgressSchema], Awaitable[None] | None]


class SearchOrchestrator:
    """Runs multiple OSINT source adapters concurrently with strict error isolation."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def run(
        self,
        phone: ParsedPhone,
        adapters: list[BaseSourceAdapter],
        provider_pool: list[BaseSearchProvider],
        cancel_event: Optional[asyncio.Event] = None,
        on_progress: Optional[ProgressCallback] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> tuple[list[RawSourceHit], list[SourceExecutionResult], bool]:
        """Execute all adapters concurrently, running P0 search providers first to warm health."""
        semaphore = asyncio.Semaphore(max(1, self._settings.max_concurrent_sources))
        per_host = {"researchgate.net": 5.0} if self._settings.rate_limit_delay_seconds > 0 else None
        rate_limiter = HostRateLimiter(
            self._settings.rate_limit_delay_seconds,
            per_host_intervals=per_host,
            jitter_seconds=1.5 if per_host else 0.0,
        )
        robots_checker = RobotsTxtChecker(
            user_agent=self._settings.user_agent,
            enabled=self._settings.respect_robots_txt,
        )
        query_gen = QueryGenerator()

        owns_client = client is None
        if owns_client:
            client = build_async_http_client(self._settings)

        ctx = ExecutionContext(
            client=client,
            settings=self._settings,
            query_generator=query_gen,
            rate_limiter=rate_limiter,
            robots_checker=robots_checker,
            search_provider_pool=provider_pool,
        )

        async def _emit(prog: SourceProgressSchema) -> None:
            if on_progress is None:
                return
            maybe = on_progress(prog)
            if asyncio.iscoroutine(maybe):
                await maybe

        async def _run_one(adapter: BaseSourceAdapter) -> SourceExecutionResult:
            if cancel_event and cancel_event.is_set():
                res = SourceExecutionResult(
                    source_id=adapter.source_id,
                    source_name=adapter.source_name,
                    category=adapter.category,
                    outcome=SourceOutcome.CANCELLED,
                    error_message="Search cancelled",
                )
                await _emit(
                    SourceProgressSchema(
                        source_id=adapter.source_id,
                        source_name=adapter.source_name,
                        category=adapter.category,
                        state="cancelled",
                        outcome=SourceOutcome.CANCELLED,
                    )
                )
                return res

            async with semaphore:
                if cancel_event and cancel_event.is_set():
                    res = SourceExecutionResult(
                        source_id=adapter.source_id,
                        source_name=adapter.source_name,
                        category=adapter.category,
                        outcome=SourceOutcome.CANCELLED,
                        error_message="Search cancelled",
                    )
                    await _emit(
                        SourceProgressSchema(
                            source_id=adapter.source_id,
                            source_name=adapter.source_name,
                            category=adapter.category,
                            state="cancelled",
                            outcome=SourceOutcome.CANCELLED,
                        )
                    )
                    return res

                await _emit(
                    SourceProgressSchema(
                        source_id=adapter.source_id,
                        source_name=adapter.source_name,
                        category=adapter.category,
                        state="running",
                    )
                )

                started = time.perf_counter()
                per_source_timeout = max(self._settings.request_timeout_seconds * 2.0, 15.0)
                try:
                    res = await asyncio.wait_for(
                        adapter.search(phone, ctx),
                        timeout=per_source_timeout,
                    )
                except asyncio.CancelledError:
                    res = SourceExecutionResult(
                        source_id=adapter.source_id,
                        source_name=adapter.source_name,
                        category=adapter.category,
                        outcome=SourceOutcome.CANCELLED,
                        error_message="Search cancelled",
                        duration_ms=int((time.perf_counter() - started) * 1000),
                    )
                except asyncio.TimeoutError:
                    duration_ms = int((time.perf_counter() - started) * 1000)
                    msg = f"Source timed out after {per_source_timeout:.0f}s"
                    res = SourceExecutionResult(
                        source_id=adapter.source_id,
                        source_name=adapter.source_name,
                        category=adapter.category,
                        outcome=SourceOutcome.TIMEOUT,
                        error_message=msg,
                        updated_status=outcome_to_source_status(SourceOutcome.TIMEOUT),
                        duration_ms=duration_ms,
                        diagnostics=SourceDiagnosticsSchema(
                            source_id=adapter.source_id,
                            timestamp=datetime.now(timezone.utc).isoformat(),
                            duration_ms=duration_ms,
                            exception_class="TimeoutError",
                            sanitized_error_message=msg,
                            provider_config_status="public_endpoint",
                        ),
                    )
                except Exception as exc:
                    duration_ms = int((time.perf_counter() - started) * 1000)
                    outcome = classify_exception(exc)
                    msg = sanitize_message(f"{type(exc).__name__}: {exc}")
                    logger.warning("Source %s raised unexpected %s: %s", adapter.source_id, outcome.value, msg)
                    res = SourceExecutionResult(
                        source_id=adapter.source_id,
                        source_name=adapter.source_name,
                        category=adapter.category,
                        outcome=outcome,
                        error_message=msg,
                        updated_status=outcome_to_source_status(outcome),
                        duration_ms=duration_ms,
                        diagnostics=SourceDiagnosticsSchema(
                            source_id=adapter.source_id,
                            timestamp=datetime.now(timezone.utc).isoformat(),
                            duration_ms=duration_ms,
                            exception_class=type(exc).__name__,
                            sanitized_error_message=msg,
                            provider_config_status="public_endpoint",
                        ),
                    )

                # Warm provider health cache when search engine providers finish
                if isinstance(adapter, BaseSearchProvider) and res.outcome not in (
                    SourceOutcome.AVAILABLE,
                    SourceOutcome.NO_RESULTS,
                    SourceOutcome.CANCELLED,
                ):
                    async with ctx.provider_lock:
                        ctx.provider_health[adapter.source_id] = (
                            res.outcome,
                            res.error_message or res.outcome.value,
                        )

                if res.outcome == SourceOutcome.CANCELLED:
                    state = "cancelled"
                elif res.outcome in (SourceOutcome.AVAILABLE, SourceOutcome.NO_RESULTS):
                    state = "completed"
                else:
                    state = "failed"

                await _emit(
                    SourceProgressSchema(
                        source_id=res.source_id,
                        source_name=res.source_name,
                        category=res.category,
                        state=state,
                        outcome=res.outcome,
                        result_count=len(res.hits),
                        error_message=res.error_message,
                        duration_ms=res.duration_ms,
                        diagnostics=res.diagnostics,
                    )
                )
                return res

        async def _run_batch(batch: list[BaseSourceAdapter]) -> list[SourceExecutionResult]:
            if not batch:
                return []
            tasks = [asyncio.create_task(_run_one(a)) for a in batch]
            if cancel_event is not None:
                gather_task = asyncio.gather(*tasks, return_exceptions=False)
                cancel_waiter = asyncio.create_task(cancel_event.wait())
                done, _ = await asyncio.wait(
                    {gather_task, cancel_waiter},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if cancel_waiter in done and not gather_task.done():
                    for t in tasks:
                        t.cancel()
                    return await asyncio.gather(*tasks, return_exceptions=False)
                cancel_waiter.cancel()
                return await gather_task
            return await asyncio.gather(*tasks, return_exceptions=False)

        try:
            # Stage 1: run search engines first so provider_health warms before site-indexed adapters
            p0_engines = [a for a in adapters if a.category == SourceCategory.SEARCH_ENGINES]
            other_adapters = [a for a in adapters if a.category != SourceCategory.SEARCH_ENGINES]

            execution_results = await _run_batch(p0_engines)
            if not (cancel_event and cancel_event.is_set()):
                execution_results.extend(await _run_batch(other_adapters))
            else:
                # Emit cancelled for remaining adapters if aborted during Stage 1
                for a in other_adapters:
                    execution_results.append(
                        SourceExecutionResult(
                            source_id=a.source_id,
                            source_name=a.source_name,
                            category=a.category,
                            outcome=SourceOutcome.CANCELLED,
                            error_message="Search cancelled",
                        )
                    )

            all_hits: list[RawSourceHit] = []
            for res in execution_results:
                all_hits.extend(res.hits)

            was_cancelled = bool(cancel_event and cancel_event.is_set())
            return all_hits, execution_results, was_cancelled
        finally:
            if owns_client and client is not None:
                await client.aclose()
