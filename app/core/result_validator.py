"""Validates raw OSINT hits, checks SSRF safety, and classifies match/verification status."""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass

from app.core.phone_parser import ParsedPhone
from app.schemas.result import MatchType, SearchResultSchema, SourceCategory, VerificationStatus
from app.sources.base import RawSourceHit
from app.utils.normalization import canonicalize_url, clean_snippet, extract_domain
from app.utils.security import is_safe_public_url


def _strip_accents(text: str) -> str:
    """Fold Vietnamese/Unicode accents to plain ASCII lowercase for keyword matching."""
    norm = unicodedata.normalize("NFD", (text or "").lower())
    no_marks = "".join(ch for ch in norm if unicodedata.category(ch) != "Mn")
    return no_marks.replace("đ", "d")

_DIGITS_ONLY_RE = re.compile(r"\D")
_CONTEXT_KEYWORDS = (
    "phone",
    "tel",
    "hotline",
    "contact",
    "liên hệ",
    "điện thoại",
    "sdt",
    "sđt",
    "zalo",
    "tuyển dụng",
    "cv",
)

_DOC_URL_RE = re.compile(r"\.(pdf|docx?|pptx?|xlsx?)(?:$|\?)", re.I)


def classify_trace_type(url: str, title: str, snippet: str, category: SourceCategory) -> str:
    """Classify public hit as post, account, comment, document, listing, or webpage."""
    u = url.lower()
    text = f"{title} {snippet}".lower()

    if (
        "comment_id=" in u
        or "/comments/" in u
        or "#comment" in u
        or "/issues/" in u
        or "/pull/" in u
        or any(k in text for k in ("bình luận", "comment", "trả lời", "phản hồi"))
    ):
        return "comment"

    if (
        _DOC_URL_RE.search(u)
        or category == SourceCategory.DOCUMENTS
        or any(d in u for d in ("scribd.com", "studocu.com", "slideshare.net", "issuu.com", "archive.org"))
    ):
        return "document"

    if any(
        p in u
        for p in (
            "/posts/",
            "/permalink.php",
            "/reel/",
            "/videos/",
            "/video/",
            "/status/",
            "/post/",
            "/thread/",
            "/threads/",
            "/t/",
            "/story.php",
        )
    ):
        return "post"

    if category == SourceCategory.CLASSIFIEDS or "/viec-lam" in u or "/jobs/" in u:
        return "listing"

    if (
        category in (SourceCategory.SOCIAL_MEDIA, SourceCategory.MESSAGING)
        or any(p in u for p in ("tiktok.com/@", "linkedin.com/in/", "linkedin.com/company/", "t.me/", "zalo.me/"))
    ):
        return "account"

    if category == SourceCategory.FORUMS:
        return "post"

    return "webpage"


@dataclass
class ValidatedHit:
    result: SearchResultSchema
    canonical_url: str
    is_valid: bool
    rejection_reason: str = ""


class ResultValidator:
    """Validates URL safety, extracts domain, and evaluates match type and verification."""

    def evaluate_match(self, phone: ParsedPhone, title: str, snippet: str, url: str) -> tuple[MatchType, VerificationStatus]:
        """Classify how strongly the visible text confirms the target phone number."""
        haystack = f"{title}\n{snippet}\n{url}"
        haystack_lower = haystack.lower()

        # 1. Keyword mode: accent-insensitive phrase and token matching
        if phone.info.region_code == "KW":
            haystack_norm = _strip_accents(haystack)
            kw_norm = _strip_accents(phone.national.strip('"').strip("'"))
            if kw_norm and kw_norm in haystack_norm:
                return MatchType.EXACT, VerificationStatus.VERIFIED
            tokens = [t for t in re.split(r"[\s,.;:/\\\-_@]+", kw_norm) if len(t) >= 2]
            if tokens:
                matched_tokens = sum(1 for t in tokens if t in haystack_norm)
                if matched_tokens == len(tokens):
                    return MatchType.EXACT, VerificationStatus.VERIFIED
                if matched_tokens / len(tokens) >= 0.6:
                    return MatchType.FORMAT, VerificationStatus.VERIFIED
                if matched_tokens >= 1:
                    return MatchType.CONTEXTUAL, VerificationStatus.UNVERIFIED
            return MatchType.INDIRECT, VerificationStatus.UNVERIFIED

        if phone.national in haystack or phone.e164 in haystack:
            return MatchType.EXACT, VerificationStatus.VERIFIED

        # 2. Formatting variant match (spaced/dotted/dashed/84...)
        for variant in phone.variants:
            if variant and variant in haystack:
                return MatchType.FORMAT, VerificationStatus.VERIFIED

        # 3. Stripped digits match (handles arbitrary punctuation like 0912/345/678)
        haystack_digits = _DIGITS_ONLY_RE.sub("", haystack)
        national_digits = _DIGITS_ONLY_RE.sub("", phone.national)
        e164_digits = _DIGITS_ONLY_RE.sub("", phone.e164)
        if (national_digits and national_digits in haystack_digits) or (
            e164_digits and e164_digits in haystack_digits
        ):
            return MatchType.FORMAT, VerificationStatus.VERIFIED

        # 4. Contextual match: tail digits + contact keyword
        tail = national_digits[-6:] if len(national_digits) >= 6 else national_digits
        if tail and tail in haystack_digits and any(kw in haystack_lower for kw in _CONTEXT_KEYWORDS):
            return MatchType.CONTEXTUAL, VerificationStatus.UNVERIFIED

        # 5. Indirect match: returned by search engine without full digits in visible snippet
        return MatchType.INDIRECT, VerificationStatus.UNVERIFIED

    def validate(
        self,
        hit: RawSourceHit,
        phone: ParsedPhone,
        category_override: SourceCategory | None = None,
    ) -> ValidatedHit | None:
        """Validate a raw hit and convert it into a SearchResultSchema (or None if invalid/unsafe)."""
        safe, reason = is_safe_public_url(hit.url, resolve_dns=False)
        if not safe:
            return None

        canonical = canonicalize_url(hit.url)
        domain = extract_domain(canonical)
        if not canonical or not domain:
            return None

        title = clean_snippet(hit.title, max_length=180) or domain
        snippet = clean_snippet(hit.snippet, max_length=360)
        match_type, verification = self.evaluate_match(phone, title, snippet, canonical)
        effective_category = category_override or hit.category
        trace_type = classify_trace_type(canonical, title, snippet, effective_category)

        favicon_url = f"https://www.google.com/s2/favicons?domain={domain}&sz=32"
        schema = SearchResultSchema(
            id=f"res_{uuid.uuid4().hex[:12]}",
            source_id=hit.source_id,
            source_name=hit.source_name,
            domain=domain,
            url=canonical,
            title=title,
            snippet=snippet,
            category=effective_category,
            trace_type=trace_type,
            match_type=match_type,
            verification_status=verification,
            collected_at=hit.collected_at,
            query_used=hit.query_used,
            favicon_url=favicon_url,
        )
        return ValidatedHit(result=schema, canonical_url=canonical, is_valid=True)
