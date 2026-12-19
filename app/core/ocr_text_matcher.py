"""Vietnamese-aware exact, token, and RapidFuzz approximate text matching for OCR output."""

from __future__ import annotations

import re
from dataclasses import dataclass

from rapidfuzz import fuzz

from app.core.text_normalizer import normalize_text
from app.schemas.facebook_ocr import OcrMatchType, OcrProcessingStatus

_DIGITS_RE = re.compile(r"\D")


@dataclass(frozen=True)
class OcrMatchResult:
    """Detailed comparison between OCR extracted text and search query."""

    processing_status: OcrProcessingStatus
    match_type: OcrMatchType
    exact_match: bool
    similarity_score: float
    matched_terms: list[str]
    normalized_text: str


class OcrTextMatcher:
    """Compares OCR-extracted text against a search query using 5 matching strategies."""

    def match(self, extracted_text: str, search_query: str) -> OcrMatchResult:
        raw_text = (extracted_text or "").strip()
        raw_query = (search_query or "").strip().strip('"').strip("'")

        norm_ocr = normalize_text(raw_text)
        norm_q = normalize_text(raw_query)

        if not raw_text or not raw_query:
            return OcrMatchResult(
                processing_status="NO_MATCH",
                match_type="none",
                exact_match=False,
                similarity_score=0.0,
                matched_terms=[],
                normalized_text=norm_ocr.normalized,
            )

        q_tokens = [t for t in norm_q.unaccented_tokens if len(t) >= 2] or list(norm_q.unaccented_tokens)
        ocr_token_set = set(norm_ocr.unaccented_tokens)

        matched_terms: list[str] = []
        for idx, tok in enumerate(norm_q.tokens):
            unacc_tok = norm_q.unaccented_tokens[idx] if idx < len(norm_q.unaccented_tokens) else tok
            if unacc_tok in ocr_token_set or unacc_tok in norm_ocr.unaccented:
                if tok not in matched_terms:
                    matched_terms.append(tok)

        # Digit-normalized check for phone-like queries (e.g., 0912345678 vs 0912.345.678)
        q_digits = _DIGITS_RE.sub("", raw_query)
        ocr_digits = _DIGITS_RE.sub("", raw_text)
        digit_exact = len(q_digits) >= 7 and q_digits in ocr_digits

        # RapidFuzz similarity across normalized and unaccented forms
        fuzz_scores = [
            fuzz.partial_ratio(norm_q.normalized, norm_ocr.normalized),
            fuzz.token_set_ratio(norm_q.normalized, norm_ocr.normalized),
            fuzz.partial_ratio(norm_q.unaccented, norm_ocr.unaccented),
            fuzz.token_set_ratio(norm_q.unaccented, norm_ocr.unaccented),
        ]
        best_fuzz = round(float(max(fuzz_scores)), 2)

        # 1. Exact phrase match (case-sensitive)
        if raw_query in raw_text or digit_exact:
            return OcrMatchResult(
                processing_status="MATCHED",
                match_type="exact",
                exact_match=True,
                similarity_score=100.0,
                matched_terms=matched_terms or [raw_query],
                normalized_text=norm_ocr.normalized,
            )

        # 2. Case-insensitive exact phrase match
        if norm_q.normalized and norm_q.normalized in norm_ocr.normalized:
            return OcrMatchResult(
                processing_status="MATCHED",
                match_type="case_insensitive",
                exact_match=True,
                similarity_score=max(96.0, best_fuzz),
                matched_terms=matched_terms or [raw_query],
                normalized_text=norm_ocr.normalized,
            )

        # 3. Vietnamese accent-insensitive phrase match
        if norm_q.unaccented and norm_q.unaccented in norm_ocr.unaccented:
            return OcrMatchResult(
                processing_status="MATCHED",
                match_type="accent_insensitive",
                exact_match=False,
                similarity_score=max(92.0, best_fuzz),
                matched_terms=matched_terms or list(norm_q.unaccented_tokens),
                normalized_text=norm_ocr.normalized,
            )

        # 4. Token matching
        if q_tokens:
            ratio = len(matched_terms) / len(q_tokens)
            if ratio >= 1.0:
                return OcrMatchResult(
                    processing_status="MATCHED",
                    match_type="token",
                    exact_match=False,
                    similarity_score=max(85.0, best_fuzz),
                    matched_terms=matched_terms,
                    normalized_text=norm_ocr.normalized,
                )
            if ratio > 0:
                return OcrMatchResult(
                    processing_status="PARTIAL_MATCH",
                    match_type="token",
                    exact_match=False,
                    similarity_score=round(max(best_fuzz, 40.0 + 40.0 * ratio), 2),
                    matched_terms=matched_terms,
                    normalized_text=norm_ocr.normalized,
                )

        # 5. Fuzzy matching using RapidFuzz (handles minor OCR character errors like 0 vs O, 1 vs l)
        if best_fuzz >= 78.0:
            return OcrMatchResult(
                processing_status="PARTIAL_MATCH",
                match_type="fuzzy",
                exact_match=False,
                similarity_score=best_fuzz,
                matched_terms=matched_terms,
                normalized_text=norm_ocr.normalized,
            )

        return OcrMatchResult(
            processing_status="NO_MATCH",
            match_type="none",
            exact_match=False,
            similarity_score=best_fuzz,
            matched_terms=matched_terms,
            normalized_text=norm_ocr.normalized,
        )
