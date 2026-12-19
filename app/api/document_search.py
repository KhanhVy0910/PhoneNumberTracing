"""FastAPI router for POST /api/document-search (Document Relevance Engine)."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.core.document_search_service import DocumentSearchService
from app.database.database import get_db
from app.schemas.document import DocumentSearchRequest, DocumentSearchResponse

logger = logging.getLogger("phonescope.document_search")

router = APIRouter(prefix="/api", tags=["document-search"])


@router.post("/document-search", response_model=DocumentSearchResponse)
async def document_search(
    payload: DocumentSearchRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> DocumentSearchResponse:
    """Search public documents across configured providers and rank by document relevance."""
    service: DocumentSearchService = request.app.state.document_search_service
    try:
        response = await service.search(db, payload)
        logger.info(
            "Document search %s completed in %.2fs (%d results, %d duplicates)",
            response.request_id,
            response.duration_seconds,
            response.total_results,
            response.duplicate_count,
        )
        return response
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
