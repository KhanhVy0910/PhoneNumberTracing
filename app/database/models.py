"""SQLite ORM models for SearchSession, SearchResult, and Source."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class SearchSession(Base):
    """Stores metadata for a static OSINT search session without plaintext phone numbers."""

    __tablename__ = "search_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="running")
    duration: Mapped[float] = mapped_column(Float, default=0.0)
    phone_masked: Mapped[str] = mapped_column(String(32), default="")
    phone_hash: Mapped[str] = mapped_column(String(64), default="")
    region_code: Mapped[str] = mapped_column(String(8), default="VN")
    total_sources: Mapped[int] = mapped_column(Integer, default=0)
    sources_searched: Mapped[int] = mapped_column(Integer, default=0)
    sources_with_results: Mapped[int] = mapped_column(Integer, default=0)
    total_results: Mapped[int] = mapped_column(Integer, default=0)
    duplicate_results: Mapped[int] = mapped_column(Integer, default=0)
    failed_sources: Mapped[int] = mapped_column(Integer, default=0)
    source_statuses_json: Mapped[str] = mapped_column(Text, default="[]")
    ai_analysis_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    results: Mapped[list["SearchResult"]] = relationship(
        "SearchResult", back_populates="session", cascade="all, delete-orphan"
    )


class SearchResult(Base):
    """Stores individual verified/unverified OSINT evidence entries."""

    __tablename__ = "search_results"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("search_sessions.id", ondelete="CASCADE"), index=True
    )
    source_id: Mapped[str] = mapped_column(String(64), index=True)
    source_name: Mapped[str] = mapped_column(String(128))
    domain: Mapped[str] = mapped_column(String(255), index=True)
    url: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text, default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    category: Mapped[str] = mapped_column(String(64), index=True)
    trace_type: Mapped[str] = mapped_column(String(32), default="webpage")
    match_type: Mapped[str] = mapped_column(String(32))
    verification_status: Mapped[str] = mapped_column(String(32))
    collected_at: Mapped[str] = mapped_column(String(64))
    query_used: Mapped[str] = mapped_column(Text, default="")
    favicon_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    also_found_in_json: Mapped[str] = mapped_column(Text, default="[]")

    session: Mapped["SearchSession"] = relationship("SearchSession", back_populates="results")


class Source(Base):
    """Persists Source Registry state (enabled/disabled, availability, last_checked)."""

    __tablename__ = "sources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    domain: Mapped[str] = mapped_column(String(255))
    category: Mapped[str] = mapped_column(String(64), index=True)
    source_type: Mapped[str] = mapped_column(String(64), default="web")
    integration_method: Mapped[str] = mapped_column(String(64))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(32), default="not_tested")
    availability: Mapped[str] = mapped_column(String(32), default="available")
    priority: Mapped[str] = mapped_column(String(16), default="P1")
    last_checked: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")


class OcrCacheEntry(Base):
    """Caches normalized local OCR text extraction by SHA-256 image hash."""

    __tablename__ = "ocr_cache_entries"

    image_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    extracted_text: Mapped[str] = mapped_column(Text, default="")
    ocr_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    language: Mapped[str] = mapped_column(String(16), default="vi")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
