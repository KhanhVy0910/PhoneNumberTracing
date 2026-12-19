"""Query expansion for public document discovery with safety guardrails."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from app.core.text_normalizer import normalize_whitespace, to_unaccented_vietnamese

_DISALLOWED_PRIVATE_INTENT_RE = re.compile(
    r"(?i)\b(doxx|leak|leaked\s+db|password\s+dump|private\s+account|reverse\s+contact)\b"
)
_DOMAIN_CLEAN_RE = re.compile(r"^[a-z0-9.-]+\.[a-z]{2,}$")


@dataclass(frozen=True)
class ExpandedDocumentQuery:
    """Represents a single deduplicated document search query."""

    query_string: str
    query_kind: str  # exact_phrase, accented, unaccented, context_document, domain_restricted
    target_domain: Optional[str] = None


class DocumentQueryExpander:
    """Generates exact phrase, accented/unaccented, context, and domain-scoped queries.

    Never generates queries intended to discover private accounts or link profiles to identities.
    """

    def expand(
        self,
        query: str,
        context: Optional[str] = None,
        domains: Optional[list[str]] = None,
        include_unaccented_variant: bool = True,
    ) -> list[ExpandedDocumentQuery]:
        clean_q = normalize_whitespace(query).strip('"').strip("'")
        if not clean_q:
            raise ValueError("Search query cannot be empty.")
        if _DISALLOWED_PRIVATE_INTENT_RE.search(clean_q):
            raise ValueError("Query pattern violates public-document-only policy.")

        clean_ctx = normalize_whitespace(context or "").strip('"').strip("'")
        if clean_ctx and _DISALLOWED_PRIVATE_INTENT_RE.search(clean_ctx):
            raise ValueError("Context pattern violates public-document-only policy.")

        expanded: list[ExpandedDocumentQuery] = []
        seen_strings: set[str] = set()

        def _add(q_str: str, kind: str, domain: Optional[str] = None) -> None:
            normalized_key = q_str.strip().lower()
            if normalized_key and normalized_key not in seen_strings:
                seen_strings.add(normalized_key)
                expanded.append(
                    ExpandedDocumentQuery(
                        query_string=q_str.strip(),
                        query_kind=kind,
                        target_domain=domain,
                    )
                )

        # Clean explicit domain list if provided
        clean_domains: list[str] = []
        for d in domains or []:
            host = normalize_whitespace(d).lower().removeprefix("https://").removeprefix("http://")
            host = host.split("/", 1)[0].lstrip("www.")
            if _DOMAIN_CLEAN_RE.match(host) and host not in clean_domains:
                clean_domains.append(host)

        unaccented_q = normalize_whitespace(to_unaccented_vietnamese(clean_q))

        if clean_domains:
            site_clause = (
                f"site:{clean_domains[0]}"
                if len(clean_domains) == 1
                else "(" + " OR ".join(f"site:{d}" for d in clean_domains) + ")"
            )
            base_expr = f'"{clean_q}"' if " " in clean_q and not clean_ctx else clean_q
            if clean_ctx:
                _add(f"{site_clause} {clean_q} {clean_ctx}", "domain_restricted", clean_domains[0])
            else:
                _add(f"{site_clause} {base_expr}", "domain_restricted", clean_domains[0])
                if include_unaccented_variant and unaccented_q.lower() != clean_q.lower():
                    _add(f"{site_clause} {unaccented_q}", "domain_restricted", clean_domains[0])
            return expanded

        # 1. Primary query: context-augmented if context given, else exact phrase / natural
        if clean_ctx:
            _add(f'"{clean_q}" {clean_ctx}', "context_document")
            _add(f"{clean_q} {clean_ctx}", "accented")
        else:
            if " " in clean_q:
                _add(f'"{clean_q}"', "exact_phrase")
                _add(clean_q, "accented")
            else:
                _add(clean_q, "exact_phrase")

        # 2. Unaccented Vietnamese variant (only if distinct from original)
        if include_unaccented_variant and unaccented_q.lower() != clean_q.lower():
            if clean_ctx:
                unaccented_ctx = normalize_whitespace(to_unaccented_vietnamese(clean_ctx))
                _add(f"{unaccented_q} {unaccented_ctx}", "unaccented")
            else:
                _add(unaccented_q, "unaccented")

        return expanded
