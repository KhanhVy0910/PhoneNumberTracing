"""GitHub public REST API adapter (issues, repositories, and optional code search)."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Optional

from app.core.phone_parser import ParsedPhone
from app.schemas.result import SourceDiagnosticsSchema, SourceOutcome
from app.sources.base import (
    BaseSourceAdapter,
    ExecutionContext,
    RawSourceHit,
    SourceExecutionResult,
)
from app.utils.http_client import (
    classify_exception,
    fetch_with_retry,
    outcome_to_source_status,
    sanitize_message,
)
from app.utils.normalization import clean_snippet


class GitHubAdapter(BaseSourceAdapter):
    """Searches public GitHub issues/PRs, repositories, and code (when GITHUB_TOKEN is set)."""

    _ISSUES_URL = "https://api.github.com/search/issues"
    _REPOS_URL = "https://api.github.com/search/repositories"
    _CODE_URL = "https://api.github.com/search/code"

    async def search(
        self, phone: ParsedPhone, ctx: ExecutionContext
    ) -> SourceExecutionResult:
        started = time.perf_counter()
        has_token = bool(ctx.settings.github_token)
        headers = {
            "Accept": "application/vnd.github.text-match+json",
            "User-Agent": ctx.settings.user_agent,
        }
        if has_token:
            headers["Authorization"] = f"Bearer {ctx.settings.github_token}"

        terms = ctx.query_generator.generate_direct_terms(phone, max_terms=2)
        query_expr = " OR ".join(f'"{t}"' for t in terms)

        endpoints = [
            (self._ISSUES_URL, "issues"),
            (self._REPOS_URL, "repositories"),
        ]
        if has_token:
            endpoints.append((self._CODE_URL, "code"))

        hits: list[RawSourceHit] = []
        failures: list[tuple[SourceOutcome, str]] = []
        last_diag: Optional[SourceDiagnosticsSchema] = None
        any_succeeded = False

        for url, kind in endpoints:
            res = await fetch_with_retry(
                ctx.client,
                "GET",
                url,
                source_id=self.source_id,
                provider_config_status="configured" if has_token else "public_endpoint",
                params={"q": query_expr, "per_page": 6},
                headers=headers,
                timeout=ctx.settings.request_timeout_seconds,
                max_retries=1,
                rate_limiter=ctx.rate_limiter,
                rate_limit_host="api.github.com",
            )
            last_diag = res.diagnostics
            if res.outcome is not None:
                failures.append((res.outcome, res.error_message or res.outcome.value))
                continue

            assert res.response is not None
            try:
                items = res.response.json().get("items") or []
            except Exception as exc:
                outcome = classify_exception(exc)
                msg = sanitize_message(f"GitHub {kind} invalid JSON: {exc}")
                failures.append((outcome, msg or "GitHub invalid JSON"))
                continue

            any_succeeded = True
            for item in items:
                html_url = item.get("html_url")
                if not html_url:
                    continue
                if kind == "issues":
                    title = clean_snippet(item.get("title", "GitHub Issue"), max_length=180)
                    snippet = clean_snippet(item.get("body", ""))
                elif kind == "repositories":
                    title = clean_snippet(item.get("full_name", "GitHub Repository"), max_length=180)
                    snippet = clean_snippet(item.get("description", ""))
                else:
                    repo = (item.get("repository") or {}).get("full_name", "")
                    title = clean_snippet(f"{repo}: {item.get('path', '')}", max_length=180)
                    fragments = [
                        tm.get("fragment", "")
                        for tm in (item.get("text_matches") or [])
                        if isinstance(tm, dict) and tm.get("fragment")
                    ]
                    snippet = clean_snippet(
                        " | ".join(fragments) if fragments else f"Public code file match in {repo}"
                    )
                hits.append(
                    RawSourceHit(
                        source_id=self.source_id,
                        source_name=self.source_name,
                        url=html_url,
                        title=title,
                        snippet=snippet,
                        category=self.category,
                        query_used=query_expr,
                    )
                )

        elapsed_ms = int((time.perf_counter() - started) * 1000)
        if last_diag is None:
            last_diag = SourceDiagnosticsSchema(
                source_id=self.source_id,
                timestamp=datetime.now(timezone.utc).isoformat(),
                duration_ms=elapsed_ms,
                provider_config_status="configured" if has_token else "public_endpoint",
            )

        if hits:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=SourceOutcome.AVAILABLE,
                hits=hits,
                updated_status=outcome_to_source_status(SourceOutcome.AVAILABLE),
                duration_ms=elapsed_ms,
                diagnostics=last_diag,
            )
        if any_succeeded:
            return SourceExecutionResult(
                source_id=self.source_id,
                source_name=self.source_name,
                category=self.category,
                outcome=SourceOutcome.NO_RESULTS,
                updated_status=outcome_to_source_status(SourceOutcome.NO_RESULTS),
                duration_ms=elapsed_ms,
                diagnostics=last_diag,
            )
        final_outcome = failures[0][0] if failures else SourceOutcome.UNKNOWN_ERROR
        summary = "; ".join(m for _, m in failures)
        return SourceExecutionResult(
            source_id=self.source_id,
            source_name=self.source_name,
            category=self.category,
            outcome=final_outcome,
            error_message=summary,
            updated_status=outcome_to_source_status(final_outcome),
            duration_ms=elapsed_ms,
            diagnostics=last_diag,
        )
