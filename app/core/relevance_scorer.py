"""Document-level relevance scorer: R = 0.35*T + 0.30*C + 0.20*K + 0.15*S."""

from __future__ import annotations

from typing import Optional

from app.core.document_processor import ProcessedDocument
from app.core.source_quality import SourceQualityEvaluator
from app.core.text_normalizer import normalize_text
from app.schemas.document import (
    DocumentRelevanceLabel,
    DocumentResultSchema,
    DocumentScoreBreakdown,
    DocumentVerificationStatus,
)

_DOC_CONTEXT_HINTS = (
    "pdf",
    "paper",
    "research",
    "study",
    "journal",
    "thesis",
    "report",
    "publication",
    "abstract",
    "doi",
    "tài liệu",
    "nghiên cứu",
    "báo cáo",
    "luận văn",
    "khoa học",
)


class DocumentRelevanceScorer:
    """Computes transparent 0-100 document relevance scores without inferring identity."""

    def __init__(self, quality_evaluator: Optional[SourceQualityEvaluator] = None) -> None:
        self._quality = quality_evaluator or SourceQualityEvaluator()

    def _score_text_match(
        self, query: str, title: str, snippet: str, url: str
    ) -> tuple[float, str, bool]:
        q_norm = normalize_text(query)
        t_norm = normalize_text(title)
        s_norm = normalize_text(snippet)
        u_norm = normalize_text(url)

        combined_norm = f"{t_norm.normalized} {s_norm.normalized} {u_norm.normalized}"
        combined_unacc = f"{t_norm.unaccented} {s_norm.unaccented} {u_norm.unaccented}"
        combined_tokens = set(t_norm.tokens) | set(s_norm.tokens) | set(u_norm.tokens)
        combined_unacc_tokens = (
            set(t_norm.unaccented_tokens)
            | set(s_norm.unaccented_tokens)
            | set(u_norm.unaccented_tokens)
        )

        # 1. Exact accented phrase match
        if q_norm.normalized and q_norm.normalized in combined_norm:
            in_title = q_norm.normalized in t_norm.normalized
            score = 100.0 if in_title else 92.0
            return score, f"Exact accented phrase match ({'in title' if in_title else 'in snippet/URL'}).", True

        # 2. Exact unaccented phrase match
        if q_norm.unaccented and q_norm.unaccented in combined_unacc:
            in_title = q_norm.unaccented in t_norm.unaccented
            score = 92.0 if in_title else 85.0
            return score, f"Exact unaccented phrase match ({'in title' if in_title else 'in snippet/URL'}).", True

        # 3. Token-level overlap (accented & unaccented)
        q_tokens = [t for t in q_norm.unaccented_tokens if len(t) >= 2] or list(q_norm.unaccented_tokens)
        if not q_tokens:
            return 0.0, "No searchable tokens in query.", False

        matched_exact = sum(1 for tok in q_norm.tokens if tok in combined_tokens)
        matched_unacc = sum(1 for tok in q_tokens if tok in combined_unacc_tokens)
        ratio = matched_unacc / len(q_tokens)

        if ratio >= 1.0:
            in_title_ratio = sum(1 for tok in q_tokens if tok in set(t_norm.unaccented_tokens)) / len(q_tokens)
            score = round(80.0 + (10.0 * in_title_ratio), 2)
            return score, f"All {len(q_tokens)} query tokens matched ({matched_exact} exact-accent).", True

        if ratio > 0:
            score = round(25.0 + (50.0 * ratio), 2)
            return score, f"Partial token match ({matched_unacc}/{len(q_tokens)} tokens).", False

        return 0.0, "No query terms matched in title, snippet, or URL.", False

    def _score_context(
        self,
        context: Optional[str],
        title: str,
        snippet: str,
        url: str,
        is_institutional: bool,
        has_pub_info: bool,
    ) -> tuple[float, str]:
        combined_norm = normalize_text(f"{title} {snippet} {url}")
        doc_tokens = set(combined_norm.unaccented_tokens)

        if context and context.strip():
            c_norm = normalize_text(context)
            c_tokens = [t for t in c_norm.unaccented_tokens if len(t) >= 2] or list(c_norm.unaccented_tokens)
            if c_norm.unaccented and c_norm.unaccented in combined_norm.unaccented:
                return 100.0, "Exact context phrase found in document text."
            if c_tokens:
                matched = sum(1 for tok in c_tokens if tok in doc_tokens)
                ratio = matched / len(c_tokens)
                if ratio > 0:
                    base = 40.0 + (55.0 * ratio)
                    if has_pub_info:
                        base += 5.0
                    return round(min(100.0, base), 2), f"Matched {matched}/{len(c_tokens)} context terms."
                # Context provided by user was NOT found at all
                return (20.0 if has_pub_info else 10.0), "Specified context terms absent from visible document text."

        # No explicit context supplied: score general document-context signals
        score = 35.0
        reasons: list[str] = []
        if is_institutional:
            score += 25.0
            reasons.append("institutional/academic context")
        if has_pub_info:
            score += 20.0
            reasons.append("publication metadata")
        hint_hits = sum(1 for h in _DOC_CONTEXT_HINTS if h in combined_norm.normalized)
        if hint_hits:
            score += min(20.0, hint_hits * 7.0)
            reasons.append("document/research terminology")
        return round(min(100.0, score), 2), (
            "No explicit context filter; scored document signals (" + ", ".join(reasons) + ")."
            if reasons
            else "No explicit context filter; general web document."
        )

    def _score_completeness(
        self, title: str, snippet: str, url: str, publication_date: Optional[str]
    ) -> tuple[float, str]:
        score = 0.0
        details: list[str] = []

        t_len = len((title or "").strip())
        if t_len >= 12:
            score += 30.0
            details.append("descriptive title")
        elif t_len >= 3:
            score += 18.0
            details.append("short title")

        s_len = len((snippet or "").strip())
        if s_len >= 100:
            score += 45.0
            details.append("full snippet")
        elif s_len >= 30:
            score += 30.0
            details.append("brief snippet")
        elif s_len > 0:
            score += 15.0
            details.append("minimal snippet")
        else:
            details.append("missing snippet")

        if publication_date:
            score += 15.0
            details.append(f"date {publication_date}")

        if len(url) > 25 and url.count("/") >= 3:
            score += 10.0
            details.append("deep document URL")

        return round(min(100.0, score), 2), ", ".join(details)

    def _classify_label_and_verification(
        self,
        relevance: float,
        text_score: float,
        exact_or_full: bool,
        has_snippet: bool,
        policy_accessible: bool,
    ) -> tuple[DocumentRelevanceLabel, DocumentVerificationStatus]:
        if not policy_accessible:
            return "Insufficient evidence", "inaccessible"
        if relevance >= 70.0 and text_score >= 60.0:
            label: DocumentRelevanceLabel = "High document relevance"
        elif relevance >= 40.0 and text_score >= 25.0:
            label = "Partial document relevance"
        else:
            label = "Insufficient evidence"

        if exact_or_full and has_snippet:
            ver: DocumentVerificationStatus = "verified"
        elif text_score >= 25.0:
            ver = "partial_match"
        else:
            ver = "unverified"
        return label, ver

    def score(
        self,
        doc: ProcessedDocument,
        query: str,
        context: Optional[str] = None,
        policy_accessible: bool = True,
    ) -> DocumentResultSchema:
        """Evaluate T, C, K, S and compute R = 0.35T + 0.30C + 0.20K + 0.15S."""
        t_score, t_expl, exact_or_full = self._score_text_match(
            query, doc.title, doc.snippet, doc.url
        )
        sq = self._quality.evaluate(
            url=doc.canonical_url,
            domain=doc.domain,
            title=doc.title,
            snippet=doc.snippet,
            publication_date=doc.publication_date,
            policy_accessible=policy_accessible,
        )
        c_score, c_expl = self._score_context(
            context=context,
            title=doc.title,
            snippet=doc.snippet,
            url=doc.url,
            is_institutional=sq.is_institutional,
            has_pub_info=sq.has_publication_info,
        )
        k_score, k_expl = self._score_completeness(
            title=doc.title,
            snippet=doc.snippet,
            url=doc.canonical_url,
            publication_date=doc.publication_date,
        )
        s_score = sq.score

        relevance = round(
            min(100.0, max(0.0, 0.35 * t_score + 0.30 * c_score + 0.20 * k_score + 0.15 * s_score)),
            2,
        )
        label, ver_status = self._classify_label_and_verification(
            relevance=relevance,
            text_score=t_score,
            exact_or_full=exact_or_full,
            has_snippet=bool((doc.snippet or "").strip()),
            policy_accessible=sq.policy_accessible,
        )

        return DocumentResultSchema(
            id=doc.id,
            title=doc.title,
            url=doc.url,
            domain=doc.domain,
            snippet=doc.snippet,
            provider=doc.provider,
            query_used=doc.query_used,
            text_match_score=t_score,
            context_score=c_score,
            completeness_score=k_score,
            source_quality_score=s_score,
            relevance_score=relevance,
            relevance_label=label,
            score_explanation=DocumentScoreBreakdown(
                text_match_explanation=t_expl,
                context_explanation=c_expl,
                completeness_explanation=k_expl,
                source_quality_explanation=sq.explanation,
            ),
            publication_date=doc.publication_date,
            collected_at=doc.collected_at,
            verification_status=ver_status,
            also_found_in=doc.also_found_in,
            is_institutional_source=sq.is_institutional,
            has_publication_info=sq.has_publication_info,
        )
