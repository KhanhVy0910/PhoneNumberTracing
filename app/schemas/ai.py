"""Pydantic schemas for Gemini AI OSINT synthesis & reasoning over search results."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


class AIInferredEntity(BaseModel):
    label: str
    category: str = "context"  # organization, person_or_handle, role, location, service, topic
    confidence: Literal["high", "medium", "low"] = "medium"
    reasoning: str = ""
    evidence_urls: list[str] = Field(default_factory=list)


class AIKeyFinding(BaseModel):
    title: str
    detail: str
    trace_type: str = "webpage"
    confidence: Literal["high", "medium", "low"] = "medium"
    source_url: Optional[str] = None


class AIContextCluster(BaseModel):
    cluster_name: str
    summary: str
    confidence: Literal["high", "medium", "low"] = "medium"
    evidence_urls: list[str] = Field(default_factory=list)


class AIAnalysisSchema(BaseModel):
    status: Literal["completed", "insufficient_data", "unavailable", "error"] = "completed"
    model: str = "gemini-3.5-flash-lite"
    analyzed_at: str = ""
    meaningful_hits_used: int = 0
    enriched_pages_used: int = 0
    executive_summary: str = ""
    exposure_level: Literal["none", "low", "moderate", "high"] = "none"
    exposure_reason: str = ""
    context_clusters: list[AIContextCluster] = Field(default_factory=list)
    inferred_entities: list[AIInferredEntity] = Field(default_factory=list)
    key_findings: list[AIKeyFinding] = Field(default_factory=list)
    zalo_public_clues: list[str] = Field(default_factory=list)
    notable_patterns: list[str] = Field(default_factory=list)
    recommended_queries: list[str] = Field(default_factory=list)
    caveats: str = (
        "AI synthesis is derived strictly from public search snippets and public page metadata. "
        "Co-occurrence of a phone number with a name, page, or post does not prove current ownership."
    )
    error_message: Optional[str] = None


class AIAnalyzeRequest(BaseModel):
    force_refresh: bool = False
