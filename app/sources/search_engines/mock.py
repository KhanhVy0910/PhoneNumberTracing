"""Mock search provider strictly for UI/integration testing when ENABLE_MOCK_PROVIDER=true."""

from __future__ import annotations

import time
from datetime import datetime, timezone

from app.core.phone_parser import ParsedPhone
from app.schemas.result import (
    SourceCategory,
    SourceDiagnosticsSchema,
    SourceOutcome,
    SourceStatus,
)
from app.sources.base import (
    BaseSourceAdapter,
    ExecutionContext,
    RawSourceHit,
    SourceExecutionResult,
)


class MockSearchProvider(BaseSourceAdapter):
    """Returns synthetic test hits only when ENABLE_MOCK_PROVIDER=true."""

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        now_iso = datetime.now(timezone.utc).isoformat()
        if not ctx.settings.enable_mock_provider:
            msg = "Mock provider is disabled (ENABLE_MOCK_PROVIDER=false)."
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=SourceOutcome.NOT_SUPPORTED,
                error_message=msg,
                updated_status=SourceStatus.NOT_TESTED,
                duration_ms=int((time.perf_counter() - started) * 1000),
                diagnostics=SourceDiagnosticsSchema(
                    source_id=self.source_id,
                    timestamp=now_iso,
                    duration_ms=0,
                    sanitized_error_message=msg,
                    provider_config_status="disabled",
                    attempts=0,
                ),
            )

        hits = [
            RawSourceHit(
                source_id=self.source_id,
                source_name=self.source_name,
                url=f"https://example.org/public-contact/{phone.info.phone_hash[:8]}",
                title=f"[MOCK TEST] Public Contact Notice ({phone.national})",
                snippet=f"Synthetic mock trace entry containing {phone.national} for UI verification.",
                category=SourceCategory.OTHER,
                query_used=f'"{phone.national}"',
            )
        ]
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=SourceOutcome.AVAILABLE,
            hits=hits,
            updated_status=SourceStatus.AVAILABLE,
            duration_ms=int((time.perf_counter() - started) * 1000),
            diagnostics=SourceDiagnosticsSchema(
                source_id=self.source_id,
                timestamp=now_iso,
                duration_ms=1,
                http_status_code=200,
                provider_config_status="testing_only",
                attempts=1,
            ),
        )
