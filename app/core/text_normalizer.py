"""Unicode and Vietnamese text normalization utilities preserving original text."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_WHITESPACE_RE = re.compile(r"\s+")
_PUNCTUATION_RE = re.compile(r"[^\w\s]", re.UNICODE)


def normalize_unicode(text: str) -> str:
    """Apply Unicode NFC normalization."""
    return unicodedata.normalize("NFC", text or "")


def normalize_whitespace(text: str) -> str:
    """Collapse consecutive whitespace into single spaces."""
    return _WHITESPACE_RE.sub(" ", text or "").strip()


def normalize_case(text: str) -> str:
    """Lowercase text cleanly for case-insensitive matching."""
    return (text or "").lower()


def normalize_punctuation(text: str) -> str:
    """Replace punctuation marks with spaces and collapse whitespace."""
    replaced = _PUNCTUATION_RE.sub(" ", text or "")
    return normalize_whitespace(replaced)


def to_unaccented_vietnamese(text: str) -> str:
    """Strip Vietnamese diacritics and fold đ/Đ while preserving ASCII characters."""
    decomposed = unicodedata.normalize("NFD", text or "")
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return stripped.replace("đ", "d").replace("Đ", "D")


@dataclass(frozen=True)
class NormalizedText:
    """Holds original source text separately alongside normalized and unaccented forms."""

    original: str
    normalized: str
    unaccented: str
    tokens: tuple[str, ...]
    unaccented_tokens: tuple[str, ...]


def normalize_text(raw_text: str | None) -> NormalizedText:
    """Produce a NormalizedText snapshot while preserving original text intact."""
    original = raw_text or ""
    nfc = normalize_whitespace(normalize_unicode(original))
    folded = normalize_case(nfc)
    no_punct = normalize_punctuation(folded)
    unaccented_full = normalize_whitespace(to_unaccented_vietnamese(folded))
    unaccented_no_punct = normalize_punctuation(unaccented_full)

    tokens = tuple(t for t in no_punct.split(" ") if t)
    unaccented_tokens = tuple(t for t in unaccented_no_punct.split(" ") if t)
    return NormalizedText(
        original=original,
        normalized=folded,
        unaccented=unaccented_full,
        tokens=tokens,
        unaccented_tokens=unaccented_tokens,
    )
