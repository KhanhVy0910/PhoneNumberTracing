"""Schemas for search requests, session status, overview, and exports."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field

from app.schemas.ai import AIAnalysisSchema
from app.schemas.result import SearchResultSchema, SourceCategory, SourceProgressSchema


class ParsedPhoneInfo(BaseModel):
    is_valid: bool
    input_masked: str
    e164: str
    national: str
    international_formatted: str
    national_formatted: str
    country_code: int
    region_code: str
    area_code: Optional[str] = None
    variants: list[str] = Field(default_factory=list)
    phone_hash: str


class SearchRequest(BaseModel):
    phone_number: str = Field(..., min_length=2, max_length=120)
    region: str = Field(default="VN", min_length=2, max_length=4)
    input_mode: Literal["phone", "keyword"] = "phone"
    source_ids: Optional[list[str]] = None
    categories: Optional[list[SourceCategory]] = None
    include_documents: bool = True
    search_mode: Literal["fast_grouped", "deep_persite"] = "fast_grouped"


class SearchOverview(BaseModel):
    phone_masked: str
    region_code: str
    e164_masked: str
    total_sources: int
    sources_searched: int
    sources_with_results: int
    total_results: int
    duplicate_results: int
    failed_sources: int
    search_duration_seconds: float
    category_counts: dict[str, int] = Field(default_factory=dict)
    notice: str = (
        "Static OSINT tracing queries public search engines and third-party public APIs. "
        "Results reflect public exposure only and do not establish ownership or identity."
    )


class SearchStartResponse(BaseModel):
    session_id: str
    status: str
    phone_masked: str
    total_sources: int


class SearchStatusResponse(BaseModel):
    session_id: str
    status: str  # running, completed, cancelled, failed
    phone_masked: str
    total_sources: int
    completed_sources: int
    progress_percent: float
    sources_with_results: int
    total_results: int
    duplicate_results: int
    failed_sources: int
    elapsed_seconds: float
    source_statuses: list[SourceProgressSchema] = Field(default_factory=list)


class SearchSessionResponse(BaseModel):
    session_id: str
    status: str
    created_at: str
    completed_at: Optional[str] = None
    overview: SearchOverview
    results: list[SearchResultSchema] = Field(default_factory=list)
    source_statuses: list[SourceProgressSchema] = Field(default_factory=list)
    ai_analysis: Optional[AIAnalysisSchema] = None


class ExportRequest(BaseModel):
    session_id: str
    format: Literal["json", "csv"] = "json"
    category: Optional[str] = None
    sort_by: Literal["relevance", "newest", "website"] = "relevance"


class SessionSummarySchema(BaseModel):
    session_id: str
    phone_masked: str
    region_code: str
    created_at: str
    status: str
    total_results: int
    duration_seconds: float
    exposure_level: Optional[str] = None


class FollowupRequest(BaseModel):
    query: str = Field(..., min_length=2, max_length=200)


class FollowupResponse(BaseModel):
    session_id: str
    query: str
    added_count: int
    new_results: list[SearchResultSchema] = Field(default_factory=list)
