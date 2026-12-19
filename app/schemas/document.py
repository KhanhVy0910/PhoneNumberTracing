"""Pydantic schemas for the Document Relevance Engine and POST /api/document-search."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


DocumentRelevanceLabel = Literal[
    "High document relevance",
    "Partial document relevance",
    "Insufficient evidence",
]

DocumentVerificationStatus = Literal[
    "verified",
    "partial_match",
    "unverified",
    "inaccessible",
    "invalid",
]


class DocumentScoreBreakdown(BaseModel):
    """Transparent breakdown explaining document-level relevance scoring."""

    formula: str = "R = 0.35*T + 0.30*C + 0.20*K + 0.15*S"
    text_match_explanation: str
    context_explanation: str
    completeness_explanation: str
    source_quality_explanation: str


class DocumentResultSchema(BaseModel):
    """Normalized and scored public document result."""

    id: str
    title: str
    url: str
    domain: str
    snippet: str
    provider: str
    query_used: str
    text_match_score: float = Field(..., ge=0.0, le=100.0)
    context_score: float = Field(..., ge=0.0, le=100.0)
    completeness_score: float = Field(..., ge=0.0, le=100.0)
    source_quality_score: float = Field(..., ge=0.0, le=100.0)
    relevance_score: float = Field(..., ge=0.0, le=100.0)
    relevance_label: DocumentRelevanceLabel
    score_explanation: DocumentScoreBreakdown
    publication_date: Optional[str] = None
    collected_at: str
    verification_status: DocumentVerificationStatus
    also_found_in: list[str] = Field(default_factory=list)
    is_institutional_source: bool = False
    has_publication_info: bool = False


class DocumentProviderStatus(BaseModel):
    """Execution status for each search provider queried by the Document Relevance Engine."""

    provider_id: str
    provider_name: str
    status: str
    result_count: int = 0
    error_message: Optional[str] = None
    duration_ms: int = 0


class DocumentSearchRequest(BaseModel):
    """Request payload for POST /api/document-search."""

    query: str = Field(..., min_length=2, max_length=160)
    context: Optional[str] = Field(default=None, max_length=160)
    domains: Optional[list[str]] = Field(default=None, max_length=10)
    providers: Optional[list[str]] = Field(default=None)
    max_results: int = Field(default=20, ge=1, le=50)
    include_unaccented_variant: bool = True


class DocumentSearchResponse(BaseModel):
    """Structured response returned by POST /api/document-search."""

    request_id: str
    query: str
    context: Optional[str] = None
    queries_executed: list[str] = Field(default_factory=list)
    total_results: int
    duplicate_count: int
    duration_seconds: float
    provider_statuses: list[DocumentProviderStatus] = Field(default_factory=list)
    results: list[DocumentResultSchema] = Field(default_factory=list)
    notice: str = (
        "Scores measure public document relevance only (text, context, completeness, source quality) "
        "and never establish individual identity or claim ownership."
    )
