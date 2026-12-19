"""Top-level Static Search Engine facade with session lifecycle and SSE progress streaming."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import AsyncGenerator, Optional

from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.core.ai_analyzer import GeminiOSINTAnalyzer
from app.core.phone_parser import ParsedPhone, parse_keyword_query, parse_phone_number
from app.core.result_aggregator import ResultAggregator
from app.core.result_validator import ResultValidator
from app.core.search_orchestrator import SearchOrchestrator
from app.database.database import get_session_factory
from app.database.models import SearchResult, SearchSession
from app.schemas.ai import AIAnalysisSchema
from app.schemas.result import (
    MatchType,
    SearchResultSchema,
    SourceCategory,
    SourceOutcome,
    SourceProgressSchema,
    VerificationStatus,
)
from app.schemas.search import (
    FollowupResponse,
    SearchOverview,
    SearchRequest,
    SearchSessionResponse,
    SearchStartResponse,
    SearchStatusResponse,
    SessionSummarySchema,
)
from app.sources.base import ExecutionContext
from app.sources.registry import SourceRegistry
from app.utils.http_client import build_async_http_client
from app.utils.robots import RobotsTxtChecker
from app.utils.security import HostRateLimiter

logger = logging.getLogger("phonescope.engine")


@dataclass
class LiveSessionState:
    """In-memory progress state for an active or recently completed search session."""

    session_id: str
    phone_masked: str
    region_code: str
    e164_masked: str
    total_sources: int
    started_at: float
    status: str = "running"
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    source_statuses: dict[str, SourceProgressSchema] = field(default_factory=dict)
    total_results: int = 0
    duplicate_results: int = 0
    subscribers: list[asyncio.Queue[dict]] = field(default_factory=list)
    task: Optional[asyncio.Task] = None

    def broadcast(self, event_type: str, data: dict) -> None:
        for queue in list(self.subscribers):
            try:
                queue.put_nowait({"event": event_type, "data": data})
            except asyncio.QueueFull:
                pass


class StaticSearchEngine:
    """Coordinates Static OSINT Phone Tracing sessions.

    Designed with modular pipeline stages (Parser -> QueryGen -> Orchestrator ->
    Validator -> Aggregator -> Deduplicator) so future Reasoning Tracing or
    Knowledge Graph modules can attach without rewriting adapters or UI.
    """

    def __init__(self, settings: Optional[Settings] = None) -> None:
        self._settings = settings or get_settings()
        self._registry = SourceRegistry(settings=self._settings)
        self._orchestrator = SearchOrchestrator(settings=self._settings)
        self._ai_analyzer = GeminiOSINTAnalyzer(settings=self._settings)
        self._live_sessions: dict[str, LiveSessionState] = {}

    @property
    def registry(self) -> SourceRegistry:
        return self._registry

    def start_session(self, db: Session, req: SearchRequest) -> SearchStartResponse:
        """Validate phone/keyword, create SQLite SearchSession, and launch async background search."""
        if req.input_mode == "keyword":
            parsed = parse_keyword_query(req.phone_number)
        else:
            parsed = parse_phone_number(req.phone_number, default_region=req.region)
        adapters, provider_pool = self._registry.get_active_adapters(
            db,
            source_ids=req.source_ids,
            categories=req.categories,
            search_mode=req.search_mode,
        )

        session_id = f"ps_{uuid.uuid4().hex[:14]}"
        initial_statuses = {
            a.source_id: SourceProgressSchema(
                source_id=a.source_id,
                source_name=a.source_name,
                category=a.category,
                state="pending",
            )
            for a in adapters
        }

        e164_masked = (
            f"{parsed.e164[:4]}{'*' * max(4, len(parsed.e164) - 7)}{parsed.e164[-3:]}"
        )

        db_session = SearchSession(
            id=session_id,
            status="running",
            phone_masked=parsed.info.input_masked,
            phone_hash=parsed.info.phone_hash,
            region_code=parsed.info.region_code,
            total_sources=len(adapters),
            source_statuses_json=json.dumps(
                [s.model_dump(mode="json") for s in initial_statuses.values()]
            ),
        )
        db.add(db_session)
        db.commit()

        live = LiveSessionState(
            session_id=session_id,
            phone_masked=parsed.info.input_masked,
            region_code=parsed.info.region_code,
            e164_masked=e164_masked,
            total_sources=len(adapters),
            started_at=time.perf_counter(),
            source_statuses=initial_statuses,
        )
        self._live_sessions[session_id] = live

        live.task = asyncio.create_task(
            self._execute_session(
                session_id=session_id,
                parsed=parsed,
                adapters=adapters,
                provider_pool=provider_pool,
                live=live,
            )
        )

        logger.info(
            "Started search session %s for %s (%d sources)",
            session_id,
            parsed.info.input_masked,
            len(adapters),
        )
        return SearchStartResponse(
            session_id=session_id,
            status="running",
            phone_masked=parsed.info.input_masked,
            total_sources=len(adapters),
        )

    async def _execute_session(
        self,
        session_id: str,
        parsed: ParsedPhone,
        adapters,
        provider_pool,
        live: LiveSessionState,
    ) -> None:
        async def _on_progress(prog: SourceProgressSchema) -> None:
            live.source_statuses[prog.source_id] = prog
            live.broadcast("source_update", prog.model_dump(mode="json"))

        try:
            raw_hits, exec_results, was_cancelled = await self._orchestrator.run(
                phone=parsed,
                adapters=adapters,
                provider_pool=provider_pool,
                cancel_event=live.cancel_event,
                on_progress=_on_progress,
            )

            aggregator = ResultAggregator(
                source_definitions=[a.definition for a in adapters]
            )
            final_results, duplicate_count, category_counts = aggregator.aggregate(
                raw_hits, parsed
            )

            elapsed = round(time.perf_counter() - live.started_at, 2)
            sources_with_results = sum(
                1 for r in exec_results if r.outcome == SourceOutcome.AVAILABLE and len(r.hits) > 0
            )
            failed_sources = sum(
                1
                for r in exec_results
                if r.outcome
                not in (
                    SourceOutcome.AVAILABLE,
                    SourceOutcome.NO_RESULTS,
                    SourceOutcome.CANCELLED,
                )
            )
            sources_searched = sum(
                1 for r in exec_results if r.outcome != SourceOutcome.CANCELLED
            )
            final_status = "cancelled" if was_cancelled else "completed"

            live.status = final_status
            live.total_results = len(final_results)
            live.duplicate_results = duplicate_count

            # Persist session results & status to SQLite
            session_factory = get_session_factory()
            with session_factory() as db:
                db_sess = db.query(SearchSession).filter(SearchSession.id == session_id).first()
                if db_sess is not None:
                    db_sess.status = final_status
                    db_sess.completed_at = datetime.now(timezone.utc)
                    db_sess.duration = elapsed
                    db_sess.sources_searched = sources_searched
                    db_sess.sources_with_results = sources_with_results
                    db_sess.total_results = len(final_results)
                    db_sess.duplicate_results = duplicate_count
                    db_sess.failed_sources = failed_sources
                    db_sess.source_statuses_json = json.dumps(
                        [s.model_dump(mode="json") for s in live.source_statuses.values()]
                    )

                for item in final_results:
                    db.add(
                        SearchResult(
                            id=item.id,
                            session_id=session_id,
                            source_id=item.source_id,
                            source_name=item.source_name,
                            domain=item.domain,
                            url=item.url,
                            title=item.title,
                            snippet=item.snippet,
                            category=item.category.value,
                            trace_type=item.trace_type,
                            match_type=item.match_type.value,
                            verification_status=item.verification_status.value,
                            collected_at=item.collected_at,
                            query_used=item.query_used,
                            favicon_url=item.favicon_url,
                            also_found_in_json=json.dumps(item.also_found_in),
                        )
                    )

                # Update source registry statuses from real execution outcomes
                for res in exec_results:
                    if res.updated_status is not None:
                        self._registry.update_source_status(db, res.source_id, res.updated_status)

                db.commit()

            live.broadcast(
                "session_done",
                {
                    "session_id": session_id,
                    "status": final_status,
                    "total_results": len(final_results),
                    "duplicate_results": duplicate_count,
                    "elapsed_seconds": elapsed,
                    "category_counts": category_counts,
                },
            )
            logger.info(
                "Session %s %s in %.2fs (%d unique results, %d duplicates)",
                session_id,
                final_status,
                elapsed,
                len(final_results),
                duplicate_count,
            )
        except Exception as exc:
            logger.exception("Session %s failed unexpectedly: %s", session_id, exc)
            live.status = "failed"
            session_factory = get_session_factory()
            with session_factory() as db:
                db_sess = db.query(SearchSession).filter(SearchSession.id == session_id).first()
                if db_sess is not None:
                    db_sess.status = "failed"
                    db_sess.completed_at = datetime.now(timezone.utc)
                    db_sess.duration = round(time.perf_counter() - live.started_at, 2)
                    db.commit()
            live.broadcast(
                "session_done",
                {"session_id": session_id, "status": "failed", "error": str(exc)},
            )

    def cancel_session(self, session_id: str) -> bool:
        """Signal cancellation for an active search session."""
        live = self._live_sessions.get(session_id)
        if live is None:
            return False
        live.cancel_event.set()
        if live.status == "running":
            live.status = "cancelling"
        return True

    def get_status(self, db: Session, session_id: str) -> Optional[SearchStatusResponse]:
        """Return real-time or persisted progress status for a session."""
        live = self._live_sessions.get(session_id)
        if live is not None and live.status in ("running", "cancelling"):
            statuses = list(live.source_statuses.values())
            done = sum(
                1 for s in statuses if s.state in ("completed", "failed", "cancelled")
            )
            total = len(statuses)
            pct = round((done / total) * 100, 1) if total else 100.0
            with_res = sum(1 for s in statuses if s.result_count > 0)
            failed = sum(1 for s in statuses if s.state == "failed")
            return SearchStatusResponse(
                session_id=session_id,
                status=live.status,
                phone_masked=live.phone_masked,
                total_sources=total,
                completed_sources=done,
                progress_percent=pct,
                sources_with_results=with_res,
                total_results=sum(s.result_count for s in statuses),
                duplicate_results=live.duplicate_results,
                failed_sources=failed,
                elapsed_seconds=round(time.perf_counter() - live.started_at, 2),
                source_statuses=statuses,
            )

        db_sess = db.query(SearchSession).filter(SearchSession.id == session_id).first()
        if db_sess is None:
            return None
        raw_statuses = json.loads(db_sess.source_statuses_json or "[]")
        statuses = [SourceProgressSchema(**s) for s in raw_statuses]
        return SearchStatusResponse(
            session_id=db_sess.id,
            status=db_sess.status,
            phone_masked=db_sess.phone_masked,
            total_sources=db_sess.total_sources,
            completed_sources=db_sess.total_sources,
            progress_percent=100.0,
            sources_with_results=db_sess.sources_with_results,
            total_results=db_sess.total_results,
            duplicate_results=db_sess.duplicate_results,
            failed_sources=db_sess.failed_sources,
            elapsed_seconds=db_sess.duration,
            source_statuses=statuses,
        )

    def get_session(self, db: Session, session_id: str) -> Optional[SearchSessionResponse]:
        """Return full session overview and results from SQLite."""
        db_sess = db.query(SearchSession).filter(SearchSession.id == session_id).first()
        if db_sess is None:
            return None

        rows = db.query(SearchResult).filter(SearchResult.session_id == session_id).all()
        results: list[SearchResultSchema] = []
        cat_counts: dict[str, int] = {}
        for row in rows:
            cat_counts[row.category] = cat_counts.get(row.category, 0) + 1
            results.append(
                SearchResultSchema(
                    id=row.id,
                    source_id=row.source_id,
                    source_name=row.source_name,
                    domain=row.domain,
                    url=row.url,
                    title=row.title,
                    snippet=row.snippet,
                    category=SourceCategory(row.category),
                    trace_type=getattr(row, "trace_type", None) or "webpage",
                    match_type=row.match_type,
                    verification_status=row.verification_status,
                    collected_at=row.collected_at,
                    query_used=row.query_used,
                    favicon_url=row.favicon_url,
                    also_found_in=json.loads(row.also_found_in_json or "[]"),
                )
            )

        raw_statuses = json.loads(db_sess.source_statuses_json or "[]")
        statuses = [SourceProgressSchema(**s) for s in raw_statuses]
        ai_data = None
        if getattr(db_sess, "ai_analysis_json", None):
            try:
                ai_data = AIAnalysisSchema(**json.loads(db_sess.ai_analysis_json))
            except Exception:
                ai_data = None

        overview = SearchOverview(
            phone_masked=db_sess.phone_masked,
            region_code=db_sess.region_code,
            e164_masked=f"{db_sess.region_code} • {db_sess.phone_masked}",
            total_sources=db_sess.total_sources,
            sources_searched=db_sess.sources_searched,
            sources_with_results=db_sess.sources_with_results,
            total_results=db_sess.total_results,
            duplicate_results=db_sess.duplicate_results,
            failed_sources=db_sess.failed_sources,
            search_duration_seconds=db_sess.duration,
            category_counts=cat_counts,
        )
        return SearchSessionResponse(
            session_id=db_sess.id,
            status=db_sess.status,
            created_at=db_sess.created_at.isoformat(),
            completed_at=db_sess.completed_at.isoformat() if db_sess.completed_at else None,
            overview=overview,
            results=results,
            source_statuses=statuses,
            ai_analysis=ai_data,
        )

    async def analyze_session(
        self,
        db: Session,
        session_id: str,
        force_refresh: bool = False,
    ) -> Optional[AIAnalysisSchema]:
        """Run or return cached Gemini AI OSINT synthesis for a search session."""
        session_data = self.get_session(db, session_id)
        if session_data is None:
            return None

        if session_data.ai_analysis is not None and not force_refresh:
            return session_data.ai_analysis

        analysis = await self._ai_analyzer.analyze(
            phone_masked=session_data.overview.phone_masked,
            region_code=session_data.overview.region_code,
            results=session_data.results,
        )

        db_sess = db.query(SearchSession).filter(SearchSession.id == session_id).first()
        if db_sess is not None and analysis.status in ("completed", "insufficient_data"):
            db_sess.ai_analysis_json = analysis.model_dump_json()
            db.commit()

        return analysis

    def list_sessions(self, db: Session, limit: int = 15) -> list[SessionSummarySchema]:
        """Return recent search sessions stored in SQLite (masked phones only)."""
        rows = (
            db.query(SearchSession)
            .order_by(SearchSession.created_at.desc())
            .limit(max(1, min(limit, 50)))
            .all()
        )
        summaries: list[SessionSummarySchema] = []
        for row in rows:
            exp_level = None
            if getattr(row, "ai_analysis_json", None):
                try:
                    exp_level = json.loads(row.ai_analysis_json).get("exposure_level")
                except Exception:
                    exp_level = None
            summaries.append(
                SessionSummarySchema(
                    session_id=row.id,
                    phone_masked=row.phone_masked,
                    region_code=row.region_code,
                    created_at=row.created_at.isoformat(),
                    status=row.status,
                    total_results=row.total_results,
                    duration_seconds=row.duration,
                    exposure_level=exp_level,
                )
            )
        return summaries

    async def run_followup(
        self,
        db: Session,
        session_id: str,
        query: str,
    ) -> Optional[FollowupResponse]:
        """Execute a static OSINT follow-up query and merge new hits into the session."""
        session_data = self.get_session(db, session_id)
        if session_data is None:
            return None

        clean_query = query.strip()
        _, provider_pool = self._registry.get_active_adapters(db)
        existing_urls = {r.url.lower() for r in session_data.results}
        validator = ResultValidator()
        all_defs = list(self._registry._definitions.values())
        aggregator = ResultAggregator(source_definitions=all_defs)

        from app.core.query_generator import QueryGenerator

        ctx = ExecutionContext(
            client=build_async_http_client(self._settings),
            settings=self._settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(self._settings.rate_limit_delay_seconds),
            robots_checker=RobotsTxtChecker(
                user_agent=self._settings.user_agent,
                enabled=self._settings.respect_robots_txt,
            ),
            search_provider_pool=provider_pool,
        )

        new_results: list[SearchResultSchema] = []
        try:
            for provider in provider_pool:
                if hasattr(provider, "is_configured") and not provider.is_configured(ctx):
                    continue
                outcome, hits, _, _ = await provider.search_query(clean_query, ctx, limit=10)
                if outcome in (SourceOutcome.AVAILABLE, SourceOutcome.NO_RESULTS):
                    for hit in hits:
                        cat = aggregator.infer_category(hit)
                        # Validate URL safety & canonicalize without requiring full phone digits in follow-up query
                        from app.core.result_validator import classify_trace_type
                        from app.utils.normalization import canonicalize_url, clean_snippet, extract_domain
                        from app.utils.security import is_safe_public_url
                        import uuid

                        safe, _ = is_safe_public_url(hit.url, resolve_dns=False)
                        if not safe:
                            continue
                        canon = canonicalize_url(hit.url)
                        dom = extract_domain(canon)
                        if not canon or not dom or canon.lower() in existing_urls:
                            continue
                        existing_urls.add(canon.lower())
                        title = clean_snippet(hit.title, max_length=180) or dom
                        snippet = clean_snippet(hit.snippet, max_length=360)
                        ttype = classify_trace_type(canon, title, snippet, cat)
                        new_results.append(
                            SearchResultSchema(
                                id=f"res_{uuid.uuid4().hex[:12]}",
                                source_id=hit.source_id,
                                source_name=f"{hit.source_name} (Follow-up)",
                                domain=dom,
                                url=canon,
                                title=title,
                                snippet=snippet,
                                category=cat,
                                trace_type=ttype,
                                match_type=MatchType.CONTEXTUAL,
                                verification_status=VerificationStatus.UNVERIFIED,
                                collected_at=hit.collected_at,
                                query_used=clean_query,
                                favicon_url=f"https://www.google.com/s2/favicons?domain={dom}&sz=32",
                            )
                        )
                    break
        finally:
            await ctx.client.aclose()

        if new_results:
            for item in new_results:
                db.add(
                    SearchResult(
                        id=item.id,
                        session_id=session_id,
                        source_id=item.source_id,
                        source_name=item.source_name,
                        domain=item.domain,
                        url=item.url,
                        title=item.title,
                        snippet=item.snippet,
                        category=item.category.value,
                        trace_type=item.trace_type,
                        match_type=item.match_type.value,
                        verification_status=item.verification_status.value,
                        collected_at=item.collected_at,
                        query_used=item.query_used,
                        favicon_url=item.favicon_url,
                        also_found_in_json="[]",
                    )
                )
            db_sess = db.query(SearchSession).filter(SearchSession.id == session_id).first()
            if db_sess is not None:
                db_sess.total_results = (db_sess.total_results or 0) + len(new_results)
            db.commit()

        return FollowupResponse(
            session_id=session_id,
            query=clean_query,
            added_count=len(new_results),
            new_results=new_results,
        )

    async def stream_events(self, session_id: str) -> AsyncGenerator[str, None]:
        """Yield Server-Sent Events (SSE) for real-time per-source progress."""
        live = self._live_sessions.get(session_id)
        if live is None:
            yield f"event: session_done\ndata: {json.dumps({'session_id': session_id, 'status': 'unknown'})}\n\n"
            return

        queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=256)
        live.subscribers.append(queue)
        try:
            # Send initial snapshot
            snapshot = {
                "session_id": session_id,
                "status": live.status,
                "source_statuses": [s.model_dump(mode="json") for s in live.source_statuses.values()],
            }
            yield f"event: snapshot\ndata: {json.dumps(snapshot)}\n\n"

            if live.status in ("completed", "cancelled", "failed"):
                yield f"event: session_done\ndata: {json.dumps({'session_id': session_id, 'status': live.status})}\n\n"
                return

            while True:
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"event: {msg['event']}\ndata: {json.dumps(msg['data'])}\n\n"
                    if msg["event"] == "session_done":
                        break
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    if live.status in ("completed", "cancelled", "failed"):
                        yield f"event: session_done\ndata: {json.dumps({'session_id': session_id, 'status': live.status})}\n\n"
                        break
        finally:
            if queue in live.subscribers:
                live.subscribers.remove(queue)
