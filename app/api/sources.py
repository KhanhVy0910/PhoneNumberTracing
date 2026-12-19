"""Source Registry API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database.database import get_db
from app.schemas.result import SourceSchema, SourceToggleRequest

router = APIRouter(prefix="/api/sources", tags=["sources"])


@router.get("", response_model=list[SourceSchema])
def list_sources(request: Request, db: Session = Depends(get_db)) -> list[SourceSchema]:
    """List all configured OSINT data sources and their live status."""
    engine = request.app.state.search_engine
    return engine.registry.list_sources(db)


@router.patch("/{source_id}", response_model=SourceSchema)
def toggle_source(
    source_id: str,
    payload: SourceToggleRequest,
    request: Request,
    db: Session = Depends(get_db),
) -> SourceSchema:
    """Enable or disable a specific OSINT data source."""
    engine = request.app.state.search_engine
    updated = engine.registry.set_enabled(db, source_id, payload.enabled)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Source '{source_id}' not found")
    return updated
