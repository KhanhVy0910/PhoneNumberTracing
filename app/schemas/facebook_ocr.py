"""Pydantic schemas for Facebook Image OCR & Text Matching module."""

from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, Field


OcrProcessingStatus = Literal[
    "MATCHED",
    "PARTIAL_MATCH",
    "NO_MATCH",
    "OCR_FAILED",
    "UNSUPPORTED_IMAGE",
    "IMAGE_UNAVAILABLE",
]

OcrMatchType = Literal[
    "exact",
    "case_insensitive",
    "accent_insensitive",
    "token",
    "fuzzy",
    "none",
]


class FacebookOcrImageInput(BaseModel):
    """Reference to an eligible Facebook image URL or post."""

    source_id: str = Field(..., min_length=1, max_length=64)
    source_name: str = Field(default="Facebook (Public Index)", max_length=128)
    post_url: Optional[str] = Field(default=None, max_length=1024)
    image_url: Optional[str] = Field(default=None, max_length=2048)
    fallback_image_url: Optional[str] = Field(default=None, max_length=2048)


class FacebookOcrResultSchema(BaseModel):
    """Structured OCR extraction and text-matching result."""

    id: str
    source_id: str
    source_name: str
    post_url: Optional[str] = None
    image_url: str
    preview_data_url: Optional[str] = None
    extracted_text: str = ""
    normalized_text: str = ""
    matched_terms: list[str] = Field(default_factory=list)
    ocr_confidence: float = Field(default=0.0, ge=0.0, le=100.0)
    exact_match: bool = False
    text_similarity_score: float = Field(default=0.0, ge=0.0, le=100.0)
    match_type: OcrMatchType = "none"
    processing_status: OcrProcessingStatus
    image_hash: Optional[str] = None
    collected_at: str
    error_message: Optional[str] = None


class FacebookOcrJsonRequest(BaseModel):
    """JSON request schema when invoking Facebook OCR without multipart file uploads."""

    search_query: str = Field(..., min_length=2, max_length=160)
    images: list[FacebookOcrImageInput] = Field(default_factory=list, max_length=12)
    facebook_ocr_enabled: bool = True
    auto_discover: bool = True


class FacebookOcrSearchResponse(BaseModel):
    """Response payload for POST /api/facebook-ocr/search."""

    search_query: str
    ocr_enabled: bool
    discovered_image_count: int = 0
    processed_image_count: int
    matched_image_count: int
    results: list[FacebookOcrResultSchema] = Field(default_factory=list)
    processing_errors: list[str] = Field(default_factory=list)
    duration_seconds: float
    notice: str = (
        "Facebook-only OCR extracts text from publicly accessible or user-uploaded images. "
        "A text match never proves account ownership or a person's identity."
    )
