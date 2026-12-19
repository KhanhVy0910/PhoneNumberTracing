"""Base interfaces and data structures for PhoneScope source adapters."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import httpx

from app.config import Settings
from app.core.phone_parser import ParsedPhone
from app.core.query_generator import QueryGenerator
from app.schemas.result import (
    SourceCategory,
    SourceDiagnosticsSchema,
    SourceOutcome,
    SourceStatus,
)
from app.utils.robots import RobotsTxtChecker
from app.utils.security import HostRateLimiter


@dataclass(frozen=True)
class RawSourceHit:
    """Raw search hit returned by an adapter before validation and deduplication."""

    source_id: str
    source_name: str
    url: str
    title: str
    snippet: str
    category: SourceCategory
    query_used: str
    collected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class SourceExecutionResult:
    """Outcome of running a single source adapter, including sanitized diagnostics."""

    source_id: str
    source_name: str
    category: SourceCategory
    outcome: SourceOutcome
    hits: list[RawSourceHit] = field(default_factory=list)
    error_message: Optional[str] = None
    updated_status: Optional[SourceStatus] = None
    duration_ms: int = 0
    diagnostics: Optional[SourceDiagnosticsSchema] = None


@dataclass
class SourceDefinition:
    """Declarative metadata loaded from config/sources.json and synced with SQLite."""

    id: str
    name: str
    domain: str
    category: SourceCategory
    source_type: str
    integration_method: str
    enabled: bool
    availability: str
    status: SourceStatus
    priority: str
    description: str
    adapter_type: str


@dataclass
class ExecutionContext:
    """Shared async resources and per-session provider health cache passed to adapters."""

    client: httpx.AsyncClient
    settings: Settings
    query_generator: QueryGenerator
    rate_limiter: HostRateLimiter
    robots_checker: RobotsTxtChecker
    search_provider_pool: list["BaseSearchProvider"] = field(default_factory=list)
    provider_health: dict[str, tuple[SourceOutcome, Optional[str]]] = field(default_factory=dict)
    provider_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class BaseSourceAdapter(ABC):
    """Abstract base class for all PhoneScope source adapters."""

    def __init__(self, definition: SourceDefinition) -> None:
        self.definition = definition

    @property
    def source_id(self) -> str:
        return self.definition.id

    @property
    def source_name(self) -> str:
        return self.definition.name

    @property
    def category(self) -> SourceCategory:
        return self.definition.category

    @abstractmethod
    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        """Execute a static OSINT search for the parsed phone number."""


class BaseSearchProvider(BaseSourceAdapter):
    """Base class for general search engine providers that also support site: queries."""

    @abstractmethod
    async def search_query(
        self,
        query_string: str,
        ctx: ExecutionContext,
        limit: int = 10,
    ) -> tuple[SourceOutcome, list[RawSourceHit], Optional[str], Optional[SourceDiagnosticsSchema]]:
        """Run an arbitrary public query string and return outcome, raw hits, error, and diagnostics."""
