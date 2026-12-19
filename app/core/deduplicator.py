"""URL-based deduplicator preserving multi-source provenance and duplicate counts."""

from __future__ import annotations

from app.schemas.result import MatchType, SearchResultSchema, VerificationStatus

_MATCH_RANK = {
    MatchType.EXACT: 4,
    MatchType.FORMAT: 3,
    MatchType.CONTEXTUAL: 2,
    MatchType.INDIRECT: 1,
}

_VERIFY_RANK = {
    VerificationStatus.VERIFIED: 4,
    VerificationStatus.UNVERIFIED: 3,
    VerificationStatus.NOT_ACCESSIBLE: 2,
    VerificationStatus.FAILED: 1,
}


class Deduplicator:
    """Deduplicates validated results by canonical URL and tracks duplicate counts."""

    def deduplicate(
        self, results: list[SearchResultSchema]
    ) -> tuple[list[SearchResultSchema], int]:
        """Return (unique_results, duplicate_count)."""
        by_url: dict[str, SearchResultSchema] = {}
        duplicate_count = 0

        for item in results:
            key = item.url.lower()
            existing = by_url.get(key)
            if existing is None:
                by_url[key] = item
                continue

            duplicate_count += 1
            existing_score = (
                _VERIFY_RANK.get(existing.verification_status, 0),
                _MATCH_RANK.get(existing.match_type, 0),
                len(existing.snippet),
            )
            new_score = (
                _VERIFY_RANK.get(item.verification_status, 0),
                _MATCH_RANK.get(item.match_type, 0),
                len(item.snippet),
            )

            if new_score > existing_score:
                merged_sources = list(existing.also_found_in)
                if existing.source_name != item.source_name and existing.source_name not in merged_sources:
                    merged_sources.append(existing.source_name)
                for s in item.also_found_in:
                    if s != item.source_name and s not in merged_sources:
                        merged_sources.append(s)
                item.also_found_in = merged_sources
                by_url[key] = item
            else:
                if item.source_name != existing.source_name and item.source_name not in existing.also_found_in:
                    existing.also_found_in.append(item.source_name)

        return list(by_url.values()), duplicate_count
