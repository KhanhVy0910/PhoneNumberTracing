"""Source quality evaluation for public document reliability scoring."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.utils.security import is_safe_public_url

_INSTITUTIONAL_SUFFIXES = (
    ".edu.vn",
    ".gov.vn",
    ".ac.vn",
    ".edu",
    ".gov",
    ".ac.uk",
    ".ac.jp",
    ".edu.au",
)

_ACADEMIC_REPOSITORY_DOMAINS = {
    "arxiv.org",
    "pubmed.ncbi.nlm.nih.gov",
    "ncbi.nlm.nih.gov",
    "europepmc.org",
    "zenodo.org",
    "doaj.org",
    "openalex.org",
    "crossref.org",
    "archive.org",
    "scholar.google.com",
    "semanticscholar.org",
    "ieeexplore.ieee.org",
    "link.springer.com",
    "sciencedirect.com",
    "researchgate.net",
    "academia.edu",
    "ssrn.com",
    "dl.acm.org",
    "nature.com",
}

_DOCUMENT_PLATFORM_DOMAINS = {
    "scribd.com",
    "studocu.com",
    "slideshare.net",
    "issuu.com",
    "tailieu.vn",
    "luanvan.net.vn",
    "123docz.net",
    "github.com",
}

_LOW_TRUST_SPAM_MARKERS = (
    "tracuuso",
    "sodienthoai",
    "danhba",
    "batdongsan386.com",
    "batdongsan368.com.vn",
)

_PUB_URL_HINTS = (
    "/doi/",
    "/abs/",
    "/pdf",
    ".pdf",
    "/article",
    "/publication",
    "/citations",
    "/records/",
    "/details/",
    "/document",
    "/works/",
    "/paper",
)

_DATE_RE = re.compile(r"\b(19\d{2}|20[0-2]\d)(?:[-/]\d{1,2}(?:[-/]\d{1,2})?)?\b")


@dataclass(frozen=True)
class SourceQualityAssessment:
    """Evaluates technical/institutional signals of a public document source (0-100)."""

    score: float
    is_institutional: bool
    has_publication_info: bool
    has_valid_url: bool
    has_sufficient_context: bool
    policy_accessible: bool
    explanation: str


class SourceQualityEvaluator:
    """Evaluates source reliability independently from text matching.

    An institutional domain increases source-quality score but never asserts
    that every claim inside the document is factually accurate.
    """

    def evaluate(
        self,
        url: str,
        domain: str,
        title: str,
        snippet: str,
        publication_date: str | None = None,
        policy_accessible: bool = True,
    ) -> SourceQualityAssessment:
        safe_url, _ = is_safe_public_url(url, resolve_dns=False)
        dom = (domain or "").lower().strip()
        u_low = (url or "").lower()

        is_institutional = dom.endswith(_INSTITUTIONAL_SUFFIXES) or dom in _ACADEMIC_REPOSITORY_DOMAINS
        is_doc_platform = dom in _DOCUMENT_PLATFORM_DOMAINS
        is_spam_dir = any(marker in dom or marker in u_low for marker in _LOW_TRUST_SPAM_MARKERS)

        has_pub_info = bool(
            publication_date
            or any(hint in u_low for hint in _PUB_URL_HINTS)
            or _DATE_RE.search(f"{title} {snippet}")
        )
        has_sufficient_context = len((snippet or "").strip()) >= 40 and len((title or "").strip()) >= 5

        if not safe_url:
            return SourceQualityAssessment(
                score=0.0,
                is_institutional=False,
                has_publication_info=False,
                has_valid_url=False,
                has_sufficient_context=has_sufficient_context,
                policy_accessible=False,
                explanation="Invalid or unsafe URL rejected.",
            )

        # Base reliability score
        if is_spam_dir:
            score = 18.0
            tier = "low-signal directory"
        elif is_institutional:
            score = 72.0
            tier = "institutional/academic source"
        elif is_doc_platform:
            score = 58.0
            tier = "public document repository"
        else:
            score = 45.0
            tier = "general public domain"

        if has_pub_info:
            score += 12.0
        if has_sufficient_context:
            score += 10.0
        if policy_accessible:
            score += 6.0
        else:
            score = max(10.0, score - 20.0)

        final_score = round(min(100.0, max(0.0, score)), 2)
        notes = [tier]
        if has_pub_info:
            notes.append("identifiable publication metadata")
        if has_sufficient_context:
            notes.append("sufficient snippet context")
        if not policy_accessible:
            notes.append("restricted by site policy")
        notes.append("institutional status does not verify all document claims")

        return SourceQualityAssessment(
            score=final_score,
            is_institutional=is_institutional,
            has_publication_info=has_pub_info,
            has_valid_url=True,
            has_sufficient_context=has_sufficient_context,
            policy_accessible=policy_accessible,
            explanation="; ".join(notes),
        )
