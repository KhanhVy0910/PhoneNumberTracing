"""Generates safe, structured OSINT search queries from normalized phone variants."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.core.phone_parser import ParsedPhone


@dataclass(frozen=True)
class SearchQuery:
    """Represents a single structured query for a search engine or direct source."""

    query_string: str
    query_kind: str  # exact_web, site_scoped, document_filetype, direct_keyword
    target_domain: Optional[str] = None


class QueryGenerator:
    """Builds exact, format-variant, domain-scoped, and document OSINT queries."""

    def build_exact_or_expression(self, phone: ParsedPhone, max_variants: int = 5) -> str:
        """Create a search expression covering formatting variants (quoted for phones, natural for keywords)."""
        if phone.info.region_code == "KW":
            raw = phone.national.strip()
            # Keep user-provided quotes as-is; otherwise send natural unquoted search string
            if len(phone.variants) > 1 and raw.startswith("@"):
                return "(" + " OR ".join(phone.variants[:2]) + ")"
            return raw

        selected = phone.variants[:max_variants]
        quoted = [f'"{variant}"' for variant in selected]
        if len(quoted) == 1:
            return quoted[0]
        return "(" + " OR ".join(quoted) + ")"

    def generate_web_queries(
        self, phone: ParsedPhone, include_documents: bool = True
    ) -> list[SearchQuery]:
        """Generate general web search queries (exact + VN variants + international + docs)."""
        queries: list[SearchQuery] = [
            SearchQuery(
                query_string=self.build_exact_or_expression(phone, max_variants=6),
                query_kind="exact_web",
            )
        ]

        # Secondary query covering international/remaining variants for phone mode only
        if phone.info.region_code != "KW":
            extra_variants = [v for v in phone.variants[6:11]]
            if extra_variants:
                quoted_extra = " OR ".join(f'"{v}"' for v in extra_variants)
                queries.append(
                    SearchQuery(
                        query_string=f"({quoted_extra})" if len(extra_variants) > 1 else quoted_extra,
                        query_kind="exact_web",
                    )
                )

        if include_documents:
            core_expr = self.build_exact_or_expression(phone, max_variants=4)
            queries.append(
                SearchQuery(
                    query_string=f"{core_expr} (filetype:pdf OR filetype:doc OR filetype:docx)",
                    query_kind="document_filetype",
                )
            )

        return queries

    def generate_site_query(self, phone: ParsedPhone, domain: str, max_variants: int = 6) -> SearchQuery:
        """Generate a domain-scoped public index query: site:domain ("v1" OR "v2"...)."""
        expr = self.build_exact_or_expression(phone, max_variants=max_variants)
        clean_domain = domain.lower().strip().lstrip("www.")
        return SearchQuery(
            query_string=f"site:{clean_domain} {expr}",
            query_kind="site_scoped",
            target_domain=clean_domain,
        )

    def generate_direct_terms(self, phone: ParsedPhone, max_terms: int = 4) -> list[str]:
        """Return plain unquoted search terms for direct APIs (GitHub, Chợ Tốt, StackOverflow, etc.)."""
        return phone.variants[:max_terms]
