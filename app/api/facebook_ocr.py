"""FastAPI endpoints for Facebook-only Image OCR & Text Matching."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request, UploadFile

from app.core.facebook_ocr_service import FacebookOcrService, UploadedImagePayload
from app.schemas.facebook_ocr import (
    FacebookOcrImageInput,
    FacebookOcrJsonRequest,
    FacebookOcrSearchResponse,
)

router = APIRouter(prefix="/api", tags=["facebook-ocr"])


def _get_facebook_ocr_service(request: Request) -> FacebookOcrService:
    svc = getattr(request.app.state, "facebook_ocr_service", None)
    if svc is None:
        svc = FacebookOcrService()
        request.app.state.facebook_ocr_service = svc
    return svc


def _parse_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


@router.post("/facebook-ocr/search", response_model=FacebookOcrSearchResponse)
async def facebook_ocr_search(request: Request) -> FacebookOcrSearchResponse:
    """Extract text from eligible Facebook public images or uploaded images and match against query."""
    service = _get_facebook_ocr_service(request)
    content_type = (request.headers.get("content-type") or "").lower()

    if "multipart/form-data" in content_type:
        form = await request.form()
        search_query = str(form.get("search_query") or "").strip()
        if len(search_query) < 2 or len(search_query) > 160:
            raise HTTPException(
                status_code=422,
                detail="search_query must be between 2 and 160 characters.",
            )

        facebook_ocr_enabled = _parse_bool(form.get("facebook_ocr_enabled"), default=True)
        auto_discover = _parse_bool(form.get("auto_discover"), default=False)

        image_inputs: list[FacebookOcrImageInput] = []
        raw_images_json = form.get("images_json")
        if raw_images_json:
            try:
                parsed = json.loads(str(raw_images_json))
                if not isinstance(parsed, list):
                    raise ValueError("images_json must be a JSON array.")
                image_inputs = [FacebookOcrImageInput.model_validate(item) for item in parsed]
            except Exception as exc:
                raise HTTPException(status_code=422, detail=f"Invalid images_json: {exc}") from exc

        uploaded_payloads: list[UploadedImagePayload] = []
        for field_key in ("files", "file"):
            for item in form.getlist(field_key):
                if isinstance(item, UploadFile) or (hasattr(item, "read") and hasattr(item, "filename")):
                    raw_bytes = await item.read()
                    if not raw_bytes and not getattr(item, "filename", ""):
                        continue
                    uploaded_payloads.append(
                        UploadedImagePayload(
                            filename=getattr(item, "filename", None) or "upload.png",
                            content_type=getattr(item, "content_type", None),
                            raw_bytes=raw_bytes,
                        )
                    )

        if not image_inputs and not uploaded_payloads and not auto_discover:
            raise HTTPException(
                status_code=422,
                detail="Provide at least one eligible Facebook image URL, uploaded image file, or enable auto_discover.",
            )

        return await service.process_search(
            search_query=search_query,
            image_inputs=image_inputs,
            uploaded_images=uploaded_payloads,
            facebook_ocr_enabled=facebook_ocr_enabled,
            auto_discover=auto_discover,
        )

    # JSON request body
    try:
        raw_body = await request.json()
        payload = FacebookOcrJsonRequest.model_validate(raw_body)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Invalid request payload: {exc}") from exc

    if not payload.images and not payload.auto_discover:
        raise HTTPException(
            status_code=422,
            detail="Provide at least one eligible Facebook image reference in 'images' or set auto_discover=true.",
        )

    return await service.process_search(
        search_query=payload.search_query,
        image_inputs=payload.images,
        uploaded_images=[],
        facebook_ocr_enabled=payload.facebook_ocr_enabled,
        auto_discover=payload.auto_discover,
    )
