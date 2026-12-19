"""Search execution, status, SSE stream, cancellation, and export endpoints."""

from __future__ import annotations

import csv
import io
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.phone_parser import (
    PhoneValidationError,
    parse_keyword_query,
    parse_phone_number,
)
from app.database.database import get_db
from app.schemas.ai import AIAnalysisSchema, AIAnalyzeRequest
from app.schemas.result import MatchType, SearchResultSchema, VerificationStatus
from app.schemas.search import (
    ExportRequest,
    FollowupRequest,
    FollowupResponse,
    SearchRequest,
    SearchSessionResponse,
    SearchStartResponse,
    SearchStatusResponse,
    SessionSummarySchema,
)

router = APIRouter(prefix="/api", tags=["search"])


class ValidatePhoneRequest(BaseModel):
    phone_number: str
    region: str = "VN"
    input_mode: str = "phone"


@router.post("/search/validate")
def validate_phone(payload: ValidatePhoneRequest) -> dict:
    """Validate and normalize a phone number or keyword query prior to launching a search."""
    try:
        if payload.input_mode == "keyword":
            parsed = parse_keyword_query(payload.phone_number)
        else:
            parsed = parse_phone_number(payload.phone_number, default_region=payload.region)
        return {
            "valid": True,
            "input_mode": payload.input_mode,
            "phone_masked": parsed.info.input_masked,
            "region_code": parsed.info.region_code,
            "country_code": parsed.info.country_code,
            "area_code": parsed.info.area_code,
            "variant_count": len(parsed.variants),
        }
    except PhoneValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/search", response_model=SearchStartResponse)
async def start_search(
    payload: SearchRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> SearchStartResponse:
    """Start an asynchronous static OSINT search session."""
    engine = request.app.state.search_engine
    try:
        return engine.start_session(db, payload)
    except PhoneValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/search/{session_id}", response_model=SearchSessionResponse)
def get_search_results(
    session_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> SearchSessionResponse:
    """Retrieve aggregated overview and results for a search session."""
    engine = request.app.state.search_engine
    session_data = engine.get_session(db, session_id)
    if session_data is None:
        raise HTTPException(status_code=404, detail="Search session not found")
    return session_data


@router.get("/search/{session_id}/status", response_model=SearchStatusResponse)
def get_search_status(
    session_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> SearchStatusResponse:
    """Retrieve real-time progress and per-source status for a search session."""
    engine = request.app.state.search_engine
    status = engine.get_status(db, session_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Search session not found")
    return status


@router.get("/search/{session_id}/stream")
async def stream_search_progress(session_id: str, request: Request):
    """Server-Sent Events stream emitting live per-source progress updates."""
    engine = request.app.state.search_engine
    return StreamingResponse(
        engine.stream_events(session_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/search/{session_id}/cancel")
def cancel_search(session_id: str, request: Request) -> dict:
    """Cancel an active search session."""
    engine = request.app.state.search_engine
    cancelled = engine.cancel_session(session_id)
    if not cancelled:
        raise HTTPException(status_code=404, detail="Active search session not found")
    return {"session_id": session_id, "status": "cancelling"}


@router.post("/search/{session_id}/analyze", response_model=AIAnalysisSchema)
async def analyze_search_session(
    session_id: str,
    payload: Optional[AIAnalyzeRequest] = None,
    request: Request = None,
    db: Session = Depends(get_db),
) -> AIAnalysisSchema:
    """Synthesize meaningful public OSINT findings using Gemini AI."""
    engine = request.app.state.search_engine
    force = bool(payload.force_refresh) if payload else False
    result = await engine.analyze_session(db, session_id, force_refresh=force)
    if result is None:
        raise HTTPException(status_code=404, detail="Search session not found")
    return result


@router.get("/sessions", response_model=list[SessionSummarySchema])
def list_recent_sessions(
    limit: int = 15,
    request: Request = None,
    db: Session = Depends(get_db),
) -> list[SessionSummarySchema]:
    """List recent search sessions (masked numbers only)."""
    engine = request.app.state.search_engine
    return engine.list_sessions(db, limit=limit)


@router.post("/search/{session_id}/followup", response_model=FollowupResponse)
async def run_followup_query(
    session_id: str,
    payload: FollowupRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> FollowupResponse:
    """Execute a 1-click follow-up query suggested by AI and merge new results."""
    engine = request.app.state.search_engine
    res = await engine.run_followup(db, session_id, payload.query)
    if res is None:
        raise HTTPException(status_code=404, detail="Search session not found")
    return res


def _filter_and_sort_results(
    results: list[SearchResultSchema],
    category: Optional[str],
    sort_by: str,
) -> list[SearchResultSchema]:
    filtered = results
    if category and category != "all":
        filtered = [r for r in results if r.category.value == category]

    if sort_by == "newest":
        return sorted(filtered, key=lambda r: r.collected_at, reverse=True)
    if sort_by == "website":
        return sorted(filtered, key=lambda r: (r.source_name.lower(), r.domain.lower()))

    verify_rank = {
        VerificationStatus.VERIFIED: 0,
        VerificationStatus.UNVERIFIED: 1,
        VerificationStatus.NOT_ACCESSIBLE: 2,
        VerificationStatus.FAILED: 3,
    }
    match_rank = {
        MatchType.EXACT: 0,
        MatchType.FORMAT: 1,
        MatchType.CONTEXTUAL: 2,
        MatchType.INDIRECT: 3,
    }
    return sorted(
        filtered,
        key=lambda r: (
            verify_rank.get(r.verification_status, 9),
            match_rank.get(r.match_type, 9),
            r.source_name.lower(),
        ),
    )


@router.post("/export")
def export_results(
    payload: ExportRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    """Export session results as downloadable JSON or CSV."""
    engine = request.app.state.search_engine
    session_data = engine.get_session(db, payload.session_id)
    if session_data is None:
        raise HTTPException(status_code=404, detail="Search session not found")

    items = _filter_and_sort_results(
        session_data.results, payload.category, payload.sort_by
    )
    filename_base = f"phonescope_{payload.session_id}"

    if payload.format == "json":
        export_doc = {
            "session_id": session_data.session_id,
            "status": session_data.status,
            "overview": session_data.overview.model_dump(mode="json"),
            "ai_analysis": session_data.ai_analysis.model_dump(mode="json") if session_data.ai_analysis else None,
            "exported_count": len(items),
            "results": [item.model_dump(mode="json") for item in items],
        }
        return Response(
            content=json.dumps(export_doc, ensure_ascii=False, indent=2),
            media_type="application/json; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{filename_base}.json"'
            },
        )

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "id",
            "source_id",
            "source_name",
            "domain",
            "url",
            "title",
            "snippet",
            "category",
            "match_type",
            "verification_status",
            "collected_at",
            "query_used",
            "also_found_in",
        ]
    )
    for item in items:
        writer.writerow(
            [
                item.id,
                item.source_id,
                item.source_name,
                item.domain,
                item.url,
                item.title,
                item.snippet,
                item.category.value,
                item.match_type.value,
                item.verification_status.value,
                item.collected_at,
                item.query_used,
                "; ".join(item.also_found_in),
            ]
        )

    # Prepend UTF-8 BOM for clean Vietnamese display in Excel on Windows
    csv_bytes = ("\ufeff" + buf.getvalue()).encode("utf-8")
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename_base}.csv"'
        },
    )
