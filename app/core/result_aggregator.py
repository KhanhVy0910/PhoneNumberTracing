"""Aggregates, categorizes, and ranks OSINT search results across all sources."""

from __future__ import annotations

from collections import Counter

from app.core.deduplicator import Deduplicator
from app.core.phone_parser import ParsedPhone
from app.core.result_validator import ResultValidator
from app.schemas.result import MatchType, SearchResultSchema, SourceCategory, VerificationStatus
from app.sources.base import RawSourceHit, SourceDefinition
from app.utils.normalization import extract_domain

_DOC_EXTENSIONS = (".pdf", ".doc", ".docx", ".ppt", ".pptx", ".xls", ".xlsx")
_LOW_SIGNAL_DOMAINS = (
    "batdongsan386.com",
    "batdongsan368.com.vn",
    "tracuuso",
    "sodienthoai",
    "danhba",
)


def _is_low_signal_directory(url: str, domain: str) -> bool:
    u = url.lower()
    d = domain.lower()
    return any(marker in d or marker in u for marker in _LOW_SIGNAL_DOMAINS)


class ResultAggregator:
    """Normalizes, categorizes, validates, deduplicates, and sorts collected hits."""

    def __init__(
        self,
        source_definitions: list[SourceDefinition],
        validator: ResultValidator | None = None,
        deduplicator: Deduplicator | None = None,
    ) -> None:
        self._validator = validator or ResultValidator()
        self._deduplicator = deduplicator or Deduplicator()
        self._domain_categories: dict[str, SourceCategory] = {}
        for defn in source_definitions:
            if defn.category != SourceCategory.SEARCH_ENGINES:
                self._domain_categories[defn.domain.lower().lstrip("www.")] = defn.category

    def infer_category(self, hit: RawSourceHit) -> SourceCategory:
        """Infer the most specific category for a hit, especially when returned by a search engine."""
        if hit.category != SourceCategory.SEARCH_ENGINES:
            return hit.category

        domain = extract_domain(hit.url)
        for known_domain, cat in self._domain_categories.items():
            if domain == known_domain or domain.endswith(f".{known_domain}"):
                return cat

        lower_url = hit.url.lower().split("?", 1)[0]
        if lower_url.endswith(_DOC_EXTENSIONS) or "filetype:pdf" in hit.query_used.lower():
            return SourceCategory.DOCUMENTS

        return SourceCategory.OTHER

    def aggregate(
        self,
        raw_hits: list[RawSourceHit],
        phone: ParsedPhone,
    ) -> tuple[list[SearchResultSchema], int, dict[str, int]]:
        """Validate, categorize, deduplicate, and sort results by relevance."""
        validated: list[SearchResultSchema] = []
        for hit in raw_hits:
            inferred_cat = self.infer_category(hit)
            checked = self._validator.validate(hit, phone, category_override=inferred_cat)
            if checked is not None and checked.is_valid:
                validated.append(checked.result)

        unique_results, duplicate_count = self._deduplicator.deduplicate(validated)

        # Sort by relevance: verified first, exact -> format -> contextual -> indirect
        verify_order = {
            VerificationStatus.VERIFIED: 0,
            VerificationStatus.UNVERIFIED: 1,
            VerificationStatus.NOT_ACCESSIBLE: 2,
            VerificationStatus.FAILED: 3,
        }
        match_order = {
            MatchType.EXACT: 0,
            MatchType.FORMAT: 1,
            MatchType.CONTEXTUAL: 2,
            MatchType.INDIRECT: 3,
        }
        type_order = {
            "post": 0,
            "account": 1,
            "comment": 2,
            "listing": 3,
            "document": 4,
            "webpage": 5,
        }
        unique_results.sort(
            key=lambda r: (
                1 if _is_low_signal_directory(r.url, r.domain) else 0,
                verify_order.get(r.verification_status, 9),
                match_order.get(r.match_type, 9),
                type_order.get(r.trace_type, 9),
                r.source_name.lower(),
            )
        )

        counts = dict(Counter(r.category.value for r in unique_results))
        return unique_results, duplicate_count, counts
