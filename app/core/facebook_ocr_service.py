"""Facebook-only Image OCR & Text Matching orchestration service."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import httpx

from app.config import Settings, get_settings
from app.core.image_preprocessor import (
    ALLOWED_MIME_TYPES,
    UnsupportedImageError,
    validate_and_preprocess_image,
)
from app.core.ocr_text_matcher import OcrTextMatcher
from app.core.paddle_ocr_engine import OcrExtractionOutput, PaddleOcrEngine
from app.core.phone_parser import PhoneValidationError, parse_phone_number
from app.database.database import get_session_factory
from app.database.models import OcrCacheEntry
from app.schemas.facebook_ocr import (
    FacebookOcrImageInput,
    FacebookOcrResultSchema,
    FacebookOcrSearchResponse,
)
from app.utils.http_client import build_async_http_client, sanitize_message
from app.utils.security import is_safe_public_url

logger = logging.getLogger("phonescope.facebook_ocr")

_FACEBOOK_ALLOWED_DOMAINS = (
    "facebook.com",
    "fb.com",
    "fbcdn.net",
    "fbsbx.com",
    "messenger.com",
)
_LOGIN_WALL_URL_HINTS = (
    "/login",
    "/checkpoint",
    "/recover",
    "login.php",
    "challenge",
)


@dataclass
class UploadedImagePayload:
    """In-memory representation of a user-uploaded image."""

    filename: str
    content_type: Optional[str]
    raw_bytes: bytes
    post_url: Optional[str] = None


def _host_matches_facebook(hostname: str) -> bool:
    host = (hostname or "").strip().lower().rstrip(".")
    return any(host == dom or host.endswith(f".{dom}") for dom in _FACEBOOK_ALLOWED_DOMAINS)


def is_eligible_facebook_source(item: FacebookOcrImageInput) -> tuple[bool, str]:
    """Enforce strict Facebook-only OCR eligibility without affecting other sources."""
    if (item.source_id or "").strip().lower() != "facebook":
        return False, (
            f"OCR is restricted strictly to Facebook sources (rejected source_id='{item.source_id}')."
        )

    if item.post_url:
        safe_post, reason = is_safe_public_url(item.post_url, resolve_dns=False)
        if not safe_post:
            return False, f"Invalid Facebook post URL: {reason}"
        parsed_post = urlparse(item.post_url)
        if not _host_matches_facebook(parsed_post.hostname or ""):
            return False, "Post URL must belong to a public Facebook domain."

    if not item.image_url or not item.image_url.strip():
        return False, "No directly accessible public image URL was exposed by this Facebook result."

    return True, ""


class FacebookOcrService:
    """Coordinates Facebook-only image retrieval, preprocessing, PaddleOCR, caching, and matching."""

    def __init__(
        self,
        settings: Optional[Settings] = None,
        ocr_engine: Optional[PaddleOcrEngine] = None,
        matcher: Optional[OcrTextMatcher] = None,
        http_client_factory: Optional[Callable[[], httpx.AsyncClient]] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._ocr_engine = ocr_engine or PaddleOcrEngine(lang=self._settings.facebook_ocr_lang)
        self._matcher = matcher or OcrTextMatcher()
        self._http_client_factory = http_client_factory
        self._session_factory = session_factory or get_session_factory
        self._ocr_semaphore = asyncio.Semaphore(1)
        self._memory_cache: dict[str, tuple[str, float]] = {}

    def _build_facebook_image_query(self, search_query: str) -> str:
        """Build a Facebook-restricted public image search query."""
        raw = (search_query or "").strip().strip('"').strip("'")
        try:
            parsed = parse_phone_number(raw, default_region=self._settings.default_region)
            variants = [v for v in parsed.variants[:4] if v]
            if variants:
                joined = " OR ".join(f'"{v}"' for v in variants)
                return f"site:facebook.com ({joined})"
        except PhoneValidationError:
            pass
        return f"site:facebook.com {raw}"

    async def _discover_public_facebook_images(
        self,
        search_query: str,
        hint_post_urls: list[str],
        client: httpx.AsyncClient,
        max_items: int,
    ) -> tuple[list[FacebookOcrImageInput], Optional[str]]:
        """Automatically discover public Facebook images via configured Search Image APIs."""
        query = self._build_facebook_image_query(search_query)
        discovered: list[FacebookOcrImageInput] = []
        seen_keys: set[str] = set()
        hint_set = {u.rstrip("/") for u in hint_post_urls if u}
        timeout = httpx.Timeout(self._settings.facebook_ocr_timeout_seconds)

        if self._settings.serper_api_key:
            gl = (self._settings.default_region or "vn").lower()
            body: dict[str, Any] = {
                "q": query,
                "gl": gl,
                "num": min(max(max_items, 5), 10),
            }
            if gl == "vn":
                body["hl"] = "vi"
            try:
                resp = await client.post(
                    "https://google.serper.dev/images",
                    headers={
                        "X-API-KEY": self._settings.serper_api_key,
                        "Content-Type": "application/json",
                    },
                    json=body,
                    timeout=timeout,
                )
                if resp.status_code == 200:
                    for item in (resp.json().get("images") or []):
                        post_link = (item.get("link") or "").strip()
                        img_url = (item.get("imageUrl") or "").strip()
                        thumb_url = (item.get("thumbnailUrl") or "").strip()
                        if not post_link or not (img_url or thumb_url):
                            continue
                        parsed_link = urlparse(post_link)
                        if not _host_matches_facebook(parsed_link.hostname or ""):
                            continue
                        key = f"{post_link.rstrip('/')}|{img_url or thumb_url}"
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                        discovered.append(
                            FacebookOcrImageInput(
                                source_id="facebook",
                                source_name="Facebook (Public Image Index)",
                                post_url=post_link,
                                image_url=img_url or thumb_url,
                                fallback_image_url=thumb_url if (thumb_url and thumb_url != img_url) else None,
                            )
                        )
                elif resp.status_code >= 400:
                    return [], f"Facebook image discovery unavailable (Serper HTTP {resp.status_code})."
            except Exception as exc:
                return [], sanitize_message(f"Facebook image discovery error: {exc}")

        elif self._settings.google_cse_api_key and self._settings.google_cse_cx:
            try:
                resp = await client.get(
                    "https://www.googleapis.com/customsearch/v1",
                    params={
                        "key": self._settings.google_cse_api_key,
                        "cx": self._settings.google_cse_cx,
                        "q": query,
                        "searchType": "image",
                        "num": min(max_items, 10),
                    },
                    timeout=timeout,
                )
                if resp.status_code == 200:
                    for item in (resp.json().get("items") or []):
                        img_url = (item.get("link") or "").strip()
                        img_meta = item.get("image") or {}
                        post_link = (img_meta.get("contextLink") or "").strip()
                        thumb_url = (img_meta.get("thumbnailLink") or "").strip()
                        if not post_link or not (img_url or thumb_url):
                            continue
                        parsed_link = urlparse(post_link)
                        if not _host_matches_facebook(parsed_link.hostname or ""):
                            continue
                        key = f"{post_link.rstrip('/')}|{img_url or thumb_url}"
                        if key in seen_keys:
                            continue
                        seen_keys.add(key)
                        discovered.append(
                            FacebookOcrImageInput(
                                source_id="facebook",
                                source_name="Facebook (Public Image Index)",
                                post_url=post_link,
                                image_url=img_url or thumb_url,
                                fallback_image_url=thumb_url if (thumb_url and thumb_url != img_url) else None,
                            )
                        )
            except Exception as exc:
                return [], sanitize_message(f"Facebook image discovery error: {exc}")

        # Prioritize images whose post_url matched the current search session hits
        if hint_set and discovered:
            discovered.sort(
                key=lambda x: 0 if (x.post_url or "").rstrip("/") in hint_set else 1
            )
        return discovered[:max_items], None

    def _get_cached_ocr(self, image_hash: str) -> Optional[tuple[str, float]]:
        if image_hash in self._memory_cache:
            return self._memory_cache[image_hash]
        try:
            factory = self._session_factory()
            with factory() as db:
                row = db.get(OcrCacheEntry, image_hash)
                if row is not None:
                    val = (row.extracted_text or "", float(row.ocr_confidence or 0.0))
                    self._memory_cache[image_hash] = val
                    return val
        except Exception:
            # Never fail OCR if SQLite cache lookup is unavailable
            return None
        return None

    def _store_cached_ocr(self, image_hash: str, text: str, confidence: float) -> None:
        self._memory_cache[image_hash] = (text, confidence)
        try:
            factory = self._session_factory()
            with factory() as db:
                existing = db.get(OcrCacheEntry, image_hash)
                if existing is None:
                    db.add(
                        OcrCacheEntry(
                            image_hash=image_hash,
                            extracted_text=text,
                            ocr_confidence=confidence,
                            language=self._settings.facebook_ocr_lang,
                        )
                    )
                    db.commit()
        except Exception:
            pass

    async def _download_public_image(
        self,
        client: httpx.AsyncClient,
        image_url: str,
    ) -> tuple[Optional[bytes], Optional[str], Optional[str], Optional[str]]:
        """Download an image from a public SSRF-verified URL without bypassing auth/CAPTCHA.

        Returns:
            (raw_bytes, declared_mime, failure_status, failure_reason)
        """
        safe_url, reason = is_safe_public_url(image_url, resolve_dns=True)
        if not safe_url:
            return None, None, "IMAGE_UNAVAILABLE", f"Blocked unsafe or invalid image URL: {reason}"

        max_bytes = max(1024, int(self._settings.facebook_ocr_max_image_bytes))
        timeout = httpx.Timeout(self._settings.facebook_ocr_timeout_seconds)

        try:
            async with client.stream("GET", image_url, timeout=timeout, follow_redirects=True) as resp:
                final_url_str = str(resp.url)
                safe_final, final_reason = is_safe_public_url(final_url_str, resolve_dns=True)
                if not safe_final:
                    return None, None, "IMAGE_UNAVAILABLE", f"Blocked redirect URL: {final_reason}"

                final_lower = final_url_str.lower()
                if any(hint in final_lower for hint in _LOGIN_WALL_URL_HINTS):
                    return (
                        None,
                        None,
                        "IMAGE_UNAVAILABLE",
                        "Facebook redirected to authentication or checkpoint; login bypass is disabled.",
                    )

                if resp.status_code in (401, 403, 404, 410, 429):
                    return (
                        None,
                        None,
                        "IMAGE_UNAVAILABLE",
                        f"Public image not accessible (HTTP {resp.status_code}).",
                    )
                if resp.status_code >= 400:
                    return (
                        None,
                        None,
                        "IMAGE_UNAVAILABLE",
                        f"Failed to retrieve image (HTTP {resp.status_code}).",
                    )

                content_type = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                if content_type.startswith("text/html") or content_type == "application/xhtml+xml":
                    return (
                        None,
                        content_type,
                        "IMAGE_UNAVAILABLE",
                        "Source returned HTML instead of a publicly accessible image.",
                    )
                if content_type and not content_type.startswith("image/") and content_type != "application/octet-stream":
                    return (
                        None,
                        content_type,
                        "UNSUPPORTED_IMAGE",
                        f"Unsupported remote content type: {content_type}",
                    )

                content_len_hdr = resp.headers.get("content-length")
                if content_len_hdr and content_len_hdr.isdigit() and int(content_len_hdr) > max_bytes:
                    return (
                        None,
                        content_type,
                        "UNSUPPORTED_IMAGE",
                        f"Remote image exceeds max size limit ({max_bytes} bytes).",
                    )

                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes(chunk_size=65536):
                    total += len(chunk)
                    if total > max_bytes:
                        return (
                            None,
                            content_type,
                            "UNSUPPORTED_IMAGE",
                            f"Remote image stream exceeds max size limit ({max_bytes} bytes).",
                        )
                    chunks.append(chunk)
                return b"".join(chunks), content_type or None, None, None

        except httpx.TimeoutException:
            return None, None, "IMAGE_UNAVAILABLE", "Timed out waiting for image download."
        except httpx.RequestError as exc:
            msg = sanitize_message(str(exc)) or "Network error downloading image."
            return None, None, "IMAGE_UNAVAILABLE", msg

    async def _run_ocr_and_match(
        self,
        *,
        result_id: str,
        source_id: str,
        source_name: str,
        post_url: Optional[str],
        image_url: str,
        raw_bytes: bytes,
        declared_mime: Optional[str],
        search_query: str,
        seen_hashes: set[str],
        dedup_lock: asyncio.Lock,
    ) -> tuple[Optional[FacebookOcrResultSchema], Optional[str]]:
        collected_at = datetime.now(timezone.utc).isoformat()
        try:
            preprocessed = validate_and_preprocess_image(
                raw_bytes=raw_bytes,
                declared_mime=declared_mime,
                max_bytes=self._settings.facebook_ocr_max_image_bytes,
            )
        except UnsupportedImageError as exc:
            return (
                FacebookOcrResultSchema(
                    id=result_id,
                    source_id=source_id,
                    source_name=source_name,
                    post_url=post_url,
                    image_url=image_url,
                    processing_status="UNSUPPORTED_IMAGE",
                    collected_at=collected_at,
                    error_message=str(exc),
                ),
                None,
            )
        except Exception as exc:
            return (
                FacebookOcrResultSchema(
                    id=result_id,
                    source_id=source_id,
                    source_name=source_name,
                    post_url=post_url,
                    image_url=image_url,
                    processing_status="OCR_FAILED",
                    collected_at=collected_at,
                    error_message=sanitize_message(str(exc)) or "Image preprocessing error.",
                ),
                None,
            )

        async with dedup_lock:
            if preprocessed.image_hash in seen_hashes:
                return None, f"Skipped duplicate image ({preprocessed.image_hash[:12]}...)."
            seen_hashes.add(preprocessed.image_hash)

        cached = self._get_cached_ocr(preprocessed.image_hash)
        if cached is not None:
            extracted_text, confidence = cached
        else:
            try:
                async with self._ocr_semaphore:
                    ocr_out: OcrExtractionOutput = await asyncio.to_thread(
                        self._ocr_engine.extract,
                        preprocessed.cv_image,
                    )
                extracted_text = ocr_out.text
                confidence = ocr_out.confidence
                self._store_cached_ocr(preprocessed.image_hash, extracted_text, confidence)
            except Exception as exc:
                logger.warning("PaddleOCR extraction failed: %s", sanitize_message(str(exc)))
                return (
                    FacebookOcrResultSchema(
                        id=result_id,
                        source_id=source_id,
                        source_name=source_name,
                        post_url=post_url,
                        image_url=image_url,
                        preview_data_url=preprocessed.preview_data_url,
                        processing_status="OCR_FAILED",
                        image_hash=preprocessed.image_hash,
                        collected_at=collected_at,
                        error_message=sanitize_message(str(exc)) or "PaddleOCR execution failed.",
                    ),
                    None,
                )

        match_res = self._matcher.match(extracted_text=extracted_text, search_query=search_query)
        return (
            FacebookOcrResultSchema(
                id=result_id,
                source_id=source_id,
                source_name=source_name,
                post_url=post_url,
                image_url=image_url,
                preview_data_url=preprocessed.preview_data_url,
                extracted_text=extracted_text,
                normalized_text=match_res.normalized_text,
                matched_terms=match_res.matched_terms,
                ocr_confidence=confidence,
                exact_match=match_res.exact_match,
                text_similarity_score=match_res.similarity_score,
                match_type=match_res.match_type,
                processing_status=match_res.processing_status,
                image_hash=preprocessed.image_hash,
                collected_at=collected_at,
            ),
            None,
        )

    async def process_search(
        self,
        *,
        search_query: str,
        image_inputs: list[FacebookOcrImageInput] | None = None,
        uploaded_images: list[UploadedImagePayload] | None = None,
        facebook_ocr_enabled: bool = True,
        auto_discover: bool = True,
    ) -> FacebookOcrSearchResponse:
        """Run Facebook-only OCR & text matching across eligible URLs, auto-discovered public images, and uploads."""
        started = time.perf_counter()
        image_inputs = list(image_inputs or [])
        uploaded_images = list(uploaded_images or [])

        if not self._settings.enable_facebook_ocr or not facebook_ocr_enabled:
            return FacebookOcrSearchResponse(
                search_query=search_query,
                ocr_enabled=False,
                discovered_image_count=0,
                processed_image_count=0,
                matched_image_count=0,
                results=[],
                processing_errors=["Facebook Image OCR is currently disabled in settings."],
                duration_seconds=round(time.perf_counter() - started, 3),
            )

        max_images = max(1, int(self._settings.facebook_ocr_max_images))
        processing_errors: list[str] = []
        results: list[FacebookOcrResultSchema] = []
        seen_hashes: set[str] = set()
        dedup_lock = asyncio.Lock()

        # Filter Facebook-only URL inputs first; collect post_urls without direct images for auto-discovery
        eligible_remote: list[FacebookOcrImageInput] = []
        hint_post_urls: list[str] = []
        for item in image_inputs:
            if (item.source_id or "").strip().lower() != "facebook":
                ok, reason = is_eligible_facebook_source(item)
                processing_errors.append(reason)
                continue
            if not (item.image_url or "").strip() and item.post_url:
                safe_post, reason = is_safe_public_url(item.post_url, resolve_dns=False)
                if safe_post and _host_matches_facebook(urlparse(item.post_url).hostname or ""):
                    hint_post_urls.append(item.post_url)
                    if not auto_discover:
                        results.append(
                            FacebookOcrResultSchema(
                                id=f"fb_ocr_{uuid.uuid4().hex[:10]}",
                                source_id="facebook",
                                source_name=item.source_name or "Facebook (Public Index)",
                                post_url=item.post_url,
                                image_url=item.post_url,
                                processing_status="IMAGE_UNAVAILABLE",
                                collected_at=datetime.now(timezone.utc).isoformat(),
                                error_message="No directly accessible public image URL was exposed by this Facebook result.",
                            )
                        )
                else:
                    processing_errors.append(f"Invalid Facebook post URL: {reason or 'non-Facebook domain'}")
                continue
            ok, reason = is_eligible_facebook_source(item)
            if not ok:
                processing_errors.append(reason)
                results.append(
                    FacebookOcrResultSchema(
                        id=f"fb_ocr_{uuid.uuid4().hex[:10]}",
                        source_id="facebook",
                        source_name=item.source_name or "Facebook (Public Index)",
                        post_url=item.post_url,
                        image_url=item.image_url or (item.post_url or ""),
                        processing_status="IMAGE_UNAVAILABLE",
                        collected_at=datetime.now(timezone.utc).isoformat(),
                        error_message=reason,
                    )
                )
                continue
            eligible_remote.append(item)

        discovered_image_count = 0
        discovery_client_cm = None
        client_cm_reusable = (
            self._http_client_factory()
            if self._http_client_factory is not None
            else build_async_http_client(self._settings)
        )

        async def _discover_and_run() -> list[Any]:
            nonlocal discovered_image_count, eligible_remote
            if auto_discover and (
                self._settings.serper_api_key
                or (self._settings.google_cse_api_key and self._settings.google_cse_cx)
            ):
                slots_left = max(0, max_images - len(uploaded_images) - len(eligible_remote))
                if slots_left > 0:
                    async with client_cm_reusable as disc_client:
                        disc_items, disc_err = await self._discover_public_facebook_images(
                            search_query=search_query,
                            hint_post_urls=hint_post_urls,
                            client=disc_client,
                            max_items=slots_left,
                        )
                        if disc_err:
                            processing_errors.append(disc_err)
                        existing_urls = {(e.image_url or "") for e in eligible_remote}
                        for d in disc_items:
                            if d.image_url and d.image_url not in existing_urls:
                                existing_urls.add(d.image_url)
                                eligible_remote.append(d)
                                discovered_image_count += 1

            total_requested = len(uploaded_images) + len(eligible_remote)
            if total_requested > max_images:
                processing_errors.append(
                    f"Session image limit ({max_images}) reached; extra images were skipped."
                )
            capped_uploads = uploaded_images[:max_images]
            remaining_slots = max(0, max_images - len(capped_uploads))
            capped_remote = eligible_remote[:remaining_slots]

            async def handle_upload(up: UploadedImagePayload) -> tuple[Optional[FacebookOcrResultSchema], Optional[str]]:
                safe_name = Path(up.filename or "upload.png").name
                return await self._run_ocr_and_match(
                    result_id=f"fb_ocr_{uuid.uuid4().hex[:10]}",
                    source_id="facebook",
                    source_name="Facebook (User Upload)",
                    post_url=up.post_url,
                    image_url=f"upload://{safe_name}",
                    raw_bytes=up.raw_bytes,
                    declared_mime=up.content_type if (up.content_type in ALLOWED_MIME_TYPES or not up.content_type) else up.content_type,
                    search_query=search_query,
                    seen_hashes=seen_hashes,
                    dedup_lock=dedup_lock,
                )

            async def handle_remote(
                client: httpx.AsyncClient,
                item: FacebookOcrImageInput,
            ) -> tuple[Optional[FacebookOcrResultSchema], Optional[str]]:
                assert item.image_url is not None
                used_url = item.image_url
                raw_bytes, declared_mime, fail_status, fail_reason = await self._download_public_image(
                    client, item.image_url
                )
                if (fail_status or raw_bytes is None) and item.fallback_image_url and item.fallback_image_url != item.image_url:
                    fb_bytes, fb_mime, fb_status, fb_reason = await self._download_public_image(
                        client, item.fallback_image_url
                    )
                    if not fb_status and fb_bytes is not None:
                        raw_bytes, declared_mime, fail_status, fail_reason = fb_bytes, fb_mime, None, None
                        used_url = item.fallback_image_url

                if fail_status or raw_bytes is None:
                    return (
                        FacebookOcrResultSchema(
                            id=f"fb_ocr_{uuid.uuid4().hex[:10]}",
                            source_id="facebook",
                            source_name=item.source_name or "Facebook (Public Index)",
                            post_url=item.post_url,
                            image_url=used_url,
                            processing_status=fail_status or "IMAGE_UNAVAILABLE",  # type: ignore[arg-type]
                            collected_at=datetime.now(timezone.utc).isoformat(),
                            error_message=fail_reason or "Image unavailable.",
                        ),
                        None,
                    )
                return await self._run_ocr_and_match(
                    result_id=f"fb_ocr_{uuid.uuid4().hex[:10]}",
                    source_id="facebook",
                    source_name=item.source_name or "Facebook (Public Index)",
                    post_url=item.post_url,
                    image_url=used_url,
                    raw_bytes=raw_bytes,
                    declared_mime=declared_mime,
                    search_query=search_query,
                    seen_hashes=seen_hashes,
                    dedup_lock=dedup_lock,
                )

            tasks = [handle_upload(up) for up in capped_uploads]
            if capped_remote:
                remote_cm = (
                    self._http_client_factory()
                    if self._http_client_factory is not None
                    else build_async_http_client(self._settings)
                )
                async with remote_cm as client:
                    remote_tasks = [handle_remote(client, item) for item in capped_remote]
                    return await asyncio.gather(*(tasks + remote_tasks), return_exceptions=True)
            return await asyncio.gather(*tasks, return_exceptions=True)

        outcomes = await _discover_and_run()

        for outcome in outcomes:
            if isinstance(outcome, Exception):
                processing_errors.append(sanitize_message(str(outcome)) or "Unexpected OCR task failure.")
                continue
            res_item, note = outcome
            if note:
                processing_errors.append(note)
            if res_item is not None:
                results.append(res_item)

        matched_count = sum(
            1 for r in results if r.processing_status in ("MATCHED", "PARTIAL_MATCH")
        )
        processed_count = sum(
            1
            for r in results
            if r.processing_status in ("MATCHED", "PARTIAL_MATCH", "NO_MATCH")
        )
        return FacebookOcrSearchResponse(
            search_query=search_query,
            ocr_enabled=True,
            discovered_image_count=discovered_image_count,
            processed_image_count=processed_count,
            matched_image_count=matched_count,
            results=results,
            processing_errors=processing_errors,
            duration_seconds=round(time.perf_counter() - started, 3),
        )
