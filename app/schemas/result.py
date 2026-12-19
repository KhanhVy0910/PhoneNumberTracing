"""Schemas for search results, sources, diagnostics, and granular status classification."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class SourceCategory(str, Enum):
    SEARCH_ENGINES = "search_engines"
    SOCIAL_MEDIA = "social_media"
    MESSAGING = "messaging"
    RECRUITMENT = "recruitment"
    DOCUMENTS = "documents"
    FORUMS = "forums"
    CLASSIFIEDS = "classifieds"
    OTHER = "other"


class MatchType(str, Enum):
    EXACT = "exact"
    FORMAT = "format"
    CONTEXTUAL = "contextual"
    INDIRECT = "indirect"


class VerificationStatus(str, Enum):
    VERIFIED = "verified"
    UNVERIFIED = "unverified"
    NOT_ACCESSIBLE = "not_accessible"
    FAILED = "failed"


class SourceStatus(str, Enum):
    """Granular source availability & error classification."""

    AVAILABLE = "available"
    NO_RESULTS = "no_results"
    RATE_LIMITED = "rate_limited"
    ACCESS_FORBIDDEN = "access_forbidden"
    AUTH_REQUIRED = "auth_required"
    CAPTCHA_REQUIRED = "captcha_required"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    NOT_SUPPORTED = "not_supported"
    NETWORK_ERROR = "network_error"
    DNS_ERROR = "dns_error"
    SSL_ERROR = "ssl_error"
    TIMEOUT = "timeout"
    PARSING_ERROR = "parsing_error"
    CONFIGURATION_ERROR = "configuration_error"
    UNKNOWN_ERROR = "unknown_error"
    # Legacy/registry lifecycle labels preserved for registry metadata compatibility
    INTEGRATED = "integrated"
    NOT_TESTED = "not_tested"


class SourceOutcome(str, Enum):
    """Granular per-execution outcome of a source adapter."""

    AVAILABLE = "available"
    NO_RESULTS = "no_results"
    RATE_LIMITED = "rate_limited"
    ACCESS_FORBIDDEN = "access_forbidden"
    AUTH_REQUIRED = "auth_required"
    CAPTCHA_REQUIRED = "captcha_required"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    NOT_SUPPORTED = "not_supported"
    NETWORK_ERROR = "network_error"
    DNS_ERROR = "dns_error"
    SSL_ERROR = "ssl_error"
    TIMEOUT = "timeout"
    PARSING_ERROR = "parsing_error"
    CONFIGURATION_ERROR = "configuration_error"
    UNKNOWN_ERROR = "unknown_error"
    CANCELLED = "cancelled"


class SourceDiagnosticsSchema(BaseModel):
    """Sanitized diagnostic telemetry recorded per source execution."""

    source_id: str
    timestamp: str
    duration_ms: int = 0
    http_status_code: Optional[int] = None
    exception_class: Optional[str] = None
    sanitized_error_message: Optional[str] = None
    response_content_type: Optional[str] = None
    server_header: Optional[str] = None
    retry_after: Optional[str] = None
    provider_config_status: str = "public_endpoint"
    attempts: int = 1


class SearchResultSchema(BaseModel):
    id: str
    source_id: str
    source_name: str
    domain: str
    url: str
    title: str
    snippet: str
    category: SourceCategory
    trace_type: str = "webpage"  # post, account, comment, document, listing, webpage
    match_type: MatchType
    verification_status: VerificationStatus
    collected_at: str
    query_used: str = ""
    favicon_url: Optional[str] = None
    also_found_in: list[str] = Field(default_factory=list)


class SourceSchema(BaseModel):
    id: str
    name: str
    domain: str
    category: SourceCategory
    source_type: str
    integration_method: str
    enabled: bool = True
    availability: str = "available"
    status: SourceStatus = SourceStatus.NOT_TESTED
    priority: str = "P1"
    last_checked: Optional[datetime] = None
    description: str = ""


class SourceToggleRequest(BaseModel):
    enabled: bool


class SourceProgressSchema(BaseModel):
    source_id: str
    source_name: str
    category: SourceCategory
    state: str  # pending, running, completed, failed, cancelled
    outcome: Optional[SourceOutcome] = None
    result_count: int = 0
    error_message: Optional[str] = None
    duration_ms: Optional[int] = None
    diagnostics: Optional[SourceDiagnosticsSchema] = None
