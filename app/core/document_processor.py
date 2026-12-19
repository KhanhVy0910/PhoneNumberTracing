"""Normalizes, validates, and deduplicates raw search hits into candidate documents."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from app.sources.base import RawSourceHit
from app.utils.normalization import canonicalize_url, clean_snippet, extract_domain
from app.utils.security import is_safe_public_url

_DATE_EXTRACT_RE = re.compile(
    r"\b(20[0-2]\d[-/](?:0?[1-9]|1[0-2])(?:[-/](?:0?[1-9]|[12]\d|3[01]))?|19\d{2}|20[0-2]\d)\b"
)


@dataclass
class ProcessedDocument:
    """Validated and deduplicated public document ready for relevance scoring."""

    id: str
    title: str
    url: str
    canonical_url: str
    domain: str
    snippet: str
    provider: str
    query_used: str
    collected_at: str
    publication_date: Optional[str] = None
    also_found_in: list[str] = field(default_factory=list)


def _extract_publication_date(title: str, snippet: str, url: str) -> Optional[str]:
    match = _DATE_EXTRACT_RE.search(f"{title} {snippet} {url}")
    return match.group(1) if match else None


class DocumentProcessor:
    """Normalizes provider hits, validates URLs, preserves evidence, and deduplicates."""

    def process(self, raw_hits: list[RawSourceHit]) -> tuple[list[ProcessedDocument], int, int]:
        """Return (unique_documents, duplicate_count, rejected_invalid_count)."""
        by_url: dict[str, ProcessedDocument] = {}
        duplicate_count = 0
        rejected_count = 0

        for hit in raw_hits:
            if not isinstance(hit, RawSourceHit):
                rejected_count += 1
                continue

            raw_url = (hit.url or "").strip()
            safe, _ = is_safe_public_url(raw_url, resolve_dns=False)
            if not safe:
                rejected_count += 1
                continue

            canon = canonicalize_url(raw_url)
            domain = extract_domain(canon)
            if not canon or not domain:
                rejected_count += 1
                continue

            title = clean_snippet(hit.title, max_length=200) or domain
            snippet = clean_snippet(hit.snippet, max_length=420)
            pub_date = _extract_publication_date(title, snippet, raw_url)
            collected_at = hit.collected_at or datetime.now(timezone.utc).isoformat()

            key = canon.lower()
            existing = by_url.get(key)
            if existing is None:
                by_url[key] = ProcessedDocument(
                    id=f"doc_{uuid.uuid4().hex[:12]}",
                    title=title,
                    url=raw_url,
                    canonical_url=canon,
                    domain=domain,
                    snippet=snippet,
                    provider=hit.source_name,
                    query_used=hit.query_used,
                    collected_at=collected_at,
                    publication_date=pub_date,
                )
                continue

            duplicate_count += 1
            if len(snippet) > len(existing.snippet):
                merged = list(existing.also_found_in)
                if existing.provider != hit.source_name and existing.provider not in merged:
                    merged.append(existing.provider)
                by_url[key] = ProcessedDocument(
                    id=existing.id,
                    title=title or existing.title,
                    url=raw_url,
                    canonical_url=canon,
                    domain=domain,
                    snippet=snippet,
                    provider=hit.source_name,
                    query_used=hit.query_used,
                    collected_at=collected_at,
                    publication_date=pub_date or existing.publication_date,
                    also_found_in=merged,
                )
            elif hit.source_name != existing.provider and hit.source_name not in existing.also_found_in:
                existing.also_found_in.append(hit.source_name)

        return list(by_url.values()), duplicate_count, rejected_count
