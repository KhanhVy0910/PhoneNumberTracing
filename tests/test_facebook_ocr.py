"""Tests for Facebook-only Image OCR & Text Matching module."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.config import Settings
from app.core.facebook_ocr_service import (
    FacebookOcrService,
    UploadedImagePayload,
    is_eligible_facebook_source,
)
from app.core.image_preprocessor import (
    UnsupportedImageError,
    detect_image_signature,
    validate_and_preprocess_image,
)
from app.core.ocr_text_matcher import OcrTextMatcher
from app.core.paddle_ocr_engine import OcrExtractionOutput
from app.database.database import create_tables, init_engine
from app.main import create_app
from app.schemas.facebook_ocr import FacebookOcrImageInput


def _make_png_bytes(width: int = 320, height: int = 120, text: str = "TEST", low_quality: bool = False) -> bytes:
    """Create a synthetic in-memory PNG image without touching real user data."""
    bg = (220, 220, 220) if not low_quality else (125, 128, 126)
    fg = (15, 15, 15) if not low_quality else (105, 108, 106)
    img = Image.new("RGB", (width, height), color=bg)
    draw = ImageDraw.Draw(img)
    draw.text((16, 40), text, fill=fg)
    if low_quality:
        arr = np.array(img, dtype=np.int16)
        rng = np.random.default_rng(42)
        noise = rng.integers(-18, 19, size=arr.shape, dtype=np.int16)
        noisy = np.clip(arr + noise, 0, 255).astype(np.uint8)
        img = Image.fromarray(noisy)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _FakeOcrEngine:
    """Deterministic local stub simulating PaddleOCR output for unit tests."""

    def __init__(self, text: str = "", confidence: float = 93.5) -> None:
        self.text = text
        self.confidence = confidence
        self.calls = 0

    def extract(self, cv_image: Any) -> OcrExtractionOutput:
        self.calls += 1
        return OcrExtractionOutput(
            text=self.text,
            confidence=self.confidence,
            line_count=len([ln for ln in self.text.splitlines() if ln.strip()]),
        )


def test_ocr_text_matcher_exact_and_vietnamese():
    matcher = OcrTextMatcher()
    res = matcher.match(
        extracted_text="Tuyển dụng kỹ sư - Liên hệ Trần Quang Vinh - SĐT 0912 345 678",
        search_query="Trần Quang Vinh",
    )
    assert res.processing_status == "MATCHED"
    assert res.match_type == "exact"
    assert res.exact_match is True
    assert res.similarity_score == 100.0
    assert "trần" in res.matched_terms

    # Phone number with separators vs normalized query
    phone_res = matcher.match(
        extracted_text="Hotline hỗ trợ: 0912.345.678 (giờ hành chính)",
        search_query="0912345678",
    )
    assert phone_res.processing_status == "MATCHED"
    assert phone_res.match_type == "exact"
    assert phone_res.exact_match is True


def test_ocr_text_matcher_english():
    matcher = OcrTextMatcher()
    res = matcher.match(
        extracted_text="Senior Security Analyst - Johnathan Smith - Boston",
        search_query="Johnathan Smith",
    )
    assert res.processing_status == "MATCHED"
    assert res.exact_match is True
    assert res.similarity_score == 100.0


def test_ocr_text_matcher_accent_insensitive():
    matcher = OcrTextMatcher()
    res = matcher.match(
        extracted_text="HO SO NGHIEN CUU: TRAN QUANG VINH - DAI HOC BACH KHOA",
        search_query="Trần Quang Vinh",
    )
    assert res.processing_status == "MATCHED"
    assert res.match_type == "accent_insensitive"
    assert res.exact_match is False
    assert res.similarity_score >= 90.0


def test_ocr_text_matcher_fuzzy_and_no_match():
    matcher = OcrTextMatcher()
    # Slight OCR character recognition error -> RapidFuzz fuzzy partial match
    fuzzy_res = matcher.match(
        extracted_text="Lien he: Trsn Qvang Vnh tai phong lab",
        search_query="Trần Quang Vinh",
    )
    assert fuzzy_res.processing_status == "PARTIAL_MATCH"
    assert fuzzy_res.match_type in {"fuzzy", "token"}
    assert fuzzy_res.similarity_score >= 60.0

    # Completely unrelated content
    none_res = matcher.match(
        extracted_text="Thực đơn bún chả phở bò buổi sáng",
        search_query="0912345678",
    )
    assert none_res.processing_status == "NO_MATCH"
    assert none_res.exact_match is False


def test_image_preprocessor_low_quality_and_unsupported_formats():
    low_q_png = _make_png_bytes(width=180, height=60, text="LOW Q", low_quality=True)
    assert detect_image_signature(low_q_png) == "image/png"
    pre = validate_and_preprocess_image(low_q_png, declared_mime="image/png")
    assert pre.cv_image is not None
    assert pre.cv_image.shape[0] >= 120  # Small image was upscaled cleanly
    assert pre.preview_data_url.startswith("data:image/jpeg;base64,")

    # Unsupported non-image payload
    with pytest.raises(UnsupportedImageError):
        validate_and_preprocess_image(b"<html><body>Not an image</body></html>", declared_mime="text/html")

    # Corrupt signature
    with pytest.raises(UnsupportedImageError):
        validate_and_preprocess_image(b"MZ\x90\x00not_an_exe_allowed", declared_mime="image/png")

    # Oversized limit check
    with pytest.raises(UnsupportedImageError):
        validate_and_preprocess_image(low_q_png, max_bytes=32)


def test_facebook_only_source_restriction():
    for non_fb in ("google", "github", "linkedin", "topcv", "voz", "chotot", "scholar"):
        ok, reason = is_eligible_facebook_source(
            FacebookOcrImageInput(
                source_id=non_fb,
                post_url="https://example.com/item",
                image_url="https://example.com/img.png",
            )
        )
        assert not ok
        assert "Facebook" in reason

    # Non-Facebook post_url rejected even if source_id claims facebook
    ok_bad_post, _ = is_eligible_facebook_source(
        FacebookOcrImageInput(
            source_id="facebook",
            post_url="https://github.com/user/repo",
            image_url="https://scontent.fhan2-1.fna.fbcdn.net/v/test.jpg",
        )
    )
    assert not ok_bad_post

    ok_fb, _ = is_eligible_facebook_source(
        FacebookOcrImageInput(
            source_id="facebook",
            post_url="https://www.facebook.com/groups/123/posts/456",
            image_url="https://scontent.fhan2-1.fna.fbcdn.net/v/test.jpg",
        )
    )
    assert ok_fb


@pytest.mark.asyncio
async def test_service_duplicate_image_dedup_and_sqlite_cache(tmp_path: Path):
    db_file = tmp_path / "ocr_cache.db"
    init_engine(f"sqlite:///{db_file.as_posix()}")
    create_tables()

    fake_ocr = _FakeOcrEngine(text="Trần Quang Vinh 0912345678", confidence=95.2)
    service = FacebookOcrService(
        settings=Settings(
            database_url=f"sqlite:///{db_file.as_posix()}",
            serper_api_key="",
            google_cse_api_key="",
        ),
        ocr_engine=fake_ocr,  # type: ignore[arg-type]
    )
    png_bytes = _make_png_bytes(text="0912345678")

    # Two identical uploaded images in one request -> processed once, duplicate skipped
    resp1 = await service.process_search(
        search_query="0912345678",
        uploaded_images=[
            UploadedImagePayload(filename="shot1.png", content_type="image/png", raw_bytes=png_bytes),
            UploadedImagePayload(filename="shot2.png", content_type="image/png", raw_bytes=png_bytes),
        ],
        auto_discover=False,
    )
    assert fake_ocr.calls == 1
    assert resp1.processed_image_count == 1
    assert resp1.matched_image_count == 1
    assert len(resp1.results) == 1
    assert resp1.results[0].processing_status == "MATCHED"
    assert any("duplicate" in err.lower() for err in resp1.processing_errors)

    # New service instance sharing same SQLite DB -> hits persisted OcrCacheEntry (0 new OCR calls)
    fake_ocr_2 = _FakeOcrEngine(text="Should not be called", confidence=10.0)
    service2 = FacebookOcrService(
        settings=Settings(
            database_url=f"sqlite:///{db_file.as_posix()}",
            serper_api_key="",
            google_cse_api_key="",
        ),
        ocr_engine=fake_ocr_2,  # type: ignore[arg-type]
    )
    resp2 = await service2.process_search(
        search_query="Trần Quang Vinh",
        uploaded_images=[
            UploadedImagePayload(filename="shot1.png", content_type="image/png", raw_bytes=png_bytes),
        ],
        auto_discover=False,
    )
    assert fake_ocr_2.calls == 0
    assert resp2.matched_image_count == 1
    assert resp2.results[0].processing_status == "MATCHED"


@pytest.mark.asyncio
async def test_service_remote_ssrf_timeout_403_html_and_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # Stub DNS resolution check so public test hostnames resolve deterministically without internet
    monkeypatch.setattr(
        "app.core.facebook_ocr_service.is_safe_public_url",
        lambda url, resolve_dns=True: (
            False,
            "Blocked private host",
        )
        if ("127.0.0.1" in url or "169.254." in url or url.startswith("file://"))
        else (url.startswith(("http://", "https://")), "Invalid URL"),
    )

    png_bytes = _make_png_bytes(text="Trần Quang Vinh")

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "timeout.fbcdn.net" in u:
            raise httpx.ReadTimeout("Timed out", request=request)
        if "forbidden.fbcdn.net" in u:
            return httpx.Response(403, headers={"content-type": "text/html"}, text="Forbidden")
        if "loginwall.facebook.com" in u:
            return httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                text="<html><title>Log in to Facebook</title></html>",
            )
        if "ok.fbcdn.net" in u:
            return httpx.Response(200, headers={"content-type": "image/png"}, content=png_bytes)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    fake_ocr = _FakeOcrEngine(text="Trần Quang Vinh - HUST", confidence=91.0)
    db_file = tmp_path / "remote_ocr.db"
    init_engine(f"sqlite:///{db_file.as_posix()}")
    create_tables()

    service = FacebookOcrService(
        settings=Settings(
            database_url=f"sqlite:///{db_file.as_posix()}",
            facebook_ocr_max_images=8,
            serper_api_key="",
            google_cse_api_key="",
        ),
        ocr_engine=fake_ocr,  # type: ignore[arg-type]
        http_client_factory=lambda: httpx.AsyncClient(transport=transport),
    )

    resp = await service.process_search(
        search_query="Trần Quang Vinh",
        auto_discover=False,
        image_inputs=[
            # Non-Facebook source -> rejected strictly before any HTTP call
            FacebookOcrImageInput(
                source_id="google",
                post_url="https://google.com/search?q=test",
                image_url="https://ok.fbcdn.net/should_not_run.png",
            ),
            # SSRF local address -> blocked cleanly
            FacebookOcrImageInput(
                source_id="facebook",
                post_url="https://www.facebook.com/post/1",
                image_url="http://127.0.0.1:8000/internal.png",
            ),
            # Timeout -> IMAGE_UNAVAILABLE
            FacebookOcrImageInput(
                source_id="facebook",
                post_url="https://www.facebook.com/post/2",
                image_url="https://timeout.fbcdn.net/img.png",
            ),
            # HTTP 403 -> IMAGE_UNAVAILABLE
            FacebookOcrImageInput(
                source_id="facebook",
                post_url="https://www.facebook.com/post/3",
                image_url="https://forbidden.fbcdn.net/img.png",
            ),
            # HTML login page -> IMAGE_UNAVAILABLE
            FacebookOcrImageInput(
                source_id="facebook",
                post_url="https://www.facebook.com/post/4",
                image_url="https://loginwall.facebook.com/photo",
            ),
            # Publicly accessible image -> MATCHED
            FacebookOcrImageInput(
                source_id="facebook",
                post_url="https://www.facebook.com/post/5",
                image_url="https://ok.fbcdn.net/public.png",
            ),
        ],
    )

    # Google source must not have entered OCR results
    assert all(r.source_id == "facebook" for r in resp.results)
    assert any("Facebook" in e for e in resp.processing_errors)

    statuses = [r.processing_status for r in resp.results]
    assert statuses.count("IMAGE_UNAVAILABLE") == 4
    assert statuses.count("MATCHED") == 1
    assert resp.processed_image_count == 1
    assert resp.matched_image_count == 1


def test_api_facebook_ocr_endpoint_json_and_multipart(tmp_path: Path):
    db_file = tmp_path / "api_fb_ocr.db"
    settings = Settings(database_url=f"sqlite:///{db_file.as_posix()}")
    app = create_app(custom_settings=settings)
    fake_ocr = _FakeOcrEngine(text="Liên hệ: Tran Quang Vinh (0912 345 678)", confidence=94.0)

    with TestClient(app) as client:
        # Inject deterministic OCR stub into app state service
        app.state.facebook_ocr_service = FacebookOcrService(
            settings=settings,
            ocr_engine=fake_ocr,  # type: ignore[arg-type]
        )

        # 1. Multipart upload endpoint
        png_bytes = _make_png_bytes(text="0912345678")
        res = client.post(
            "/api/facebook-ocr/search",
            data={"search_query": "Trần Quang Vinh", "facebook_ocr_enabled": "true"},
            files=[("files", ("fb_post.png", png_bytes, "image/png"))],
        )
        assert res.status_code == 200
        body = res.json()
        assert body["ocr_enabled"] is True
        assert body["processed_image_count"] == 1
        assert body["matched_image_count"] == 1
        assert body["results"][0]["processing_status"] == "MATCHED"
        assert body["results"][0]["match_type"] == "accent_insensitive"

        # 2. Disabled setting returns cleanly with ocr_enabled=False
        res_disabled = client.post(
            "/api/facebook-ocr/search",
            json={
                "search_query": "0912345678",
                "images": [
                    {
                        "source_id": "facebook",
                        "post_url": "https://www.facebook.com/post/1",
                        "image_url": "https://scontent.fbcdn.net/img.png",
                    }
                ],
                "facebook_ocr_enabled": False,
            },
        )
        assert res_disabled.status_code == 200
        assert res_disabled.json()["ocr_enabled"] is False
        assert res_disabled.json()["processed_image_count"] == 0

        # 3. Non-Facebook JSON source with auto_discover=False is blocked cleanly
        res_non_fb = client.post(
            "/api/facebook-ocr/search",
            json={
                "search_query": "0912345678",
                "images": [
                    {
                        "source_id": "github",
                        "post_url": "https://github.com/test",
                        "image_url": "https://avatars.githubusercontent.com/u/1",
                    }
                ],
                "facebook_ocr_enabled": True,
                "auto_discover": False,
            },
        )
        assert res_non_fb.status_code == 200
        non_fb_body = res_non_fb.json()
        assert non_fb_body["processed_image_count"] == 0
        assert non_fb_body["results"] == []
        assert any("Facebook" in err for err in non_fb_body["processing_errors"])

        # 4. Unsupported non-image file uploaded returns UNSUPPORTED_IMAGE
        res_bad_file = client.post(
            "/api/facebook-ocr/search",
            data={"search_query": "0912345678", "facebook_ocr_enabled": "true"},
            files=[("files", ("bad.txt", b"plain text not an image", "text/plain"))],
        )
        assert res_bad_file.status_code == 200
        assert res_bad_file.json()["results"][0]["processing_status"] == "UNSUPPORTED_IMAGE"


@pytest.mark.asyncio
async def test_auto_discover_facebook_images_with_lookaside_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setattr(
        "app.core.facebook_ocr_service.is_safe_public_url",
        lambda url, resolve_dns=True: (url.startswith(("http://", "https://")), "Invalid URL"),
    )

    png_bytes = _make_png_bytes(text="Trần Quang Vinh 0912345678")

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u == "https://google.serper.dev/images":
            return httpx.Response(
                200,
                json={
                    "images": [
                        # Non-Facebook link should be ignored strictly
                        {
                            "link": "https://github.com/example/repo",
                            "imageUrl": "https://avatars.githubusercontent.com/u/99",
                            "thumbnailUrl": "https://encrypted-tbn0.gstatic.com/images?q=tbn:nonfb",
                        },
                        # Facebook post whose lookaside URL returns HTML -> should cleanly fall back to indexed thumbnailUrl
                        {
                            "link": "https://www.facebook.com/groups/123/posts/999/",
                            "imageUrl": "https://lookaside.fbsbx.com/lookaside/crawler/media/?media_id=999",
                            "thumbnailUrl": "https://encrypted-tbn0.gstatic.com/images?q=tbn:fbpost999",
                        },
                    ]
                },
            )
        if "lookaside.fbsbx.com" in u:
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text="<html>Blocked</html>")
        if "encrypted-tbn0.gstatic.com/images?q=tbn:fbpost999" in u:
            return httpx.Response(200, headers={"content-type": "image/png"}, content=png_bytes)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    db_file = tmp_path / "autodiscover_ocr.db"
    init_engine(f"sqlite:///{db_file.as_posix()}")
    create_tables()

    fake_ocr = _FakeOcrEngine(text="Liên hệ Trần Quang Vinh 0912 345 678", confidence=96.5)
    service = FacebookOcrService(
        settings=Settings(
            database_url=f"sqlite:///{db_file.as_posix()}",
            serper_api_key="dummy-test-serper-key",
        ),
        ocr_engine=fake_ocr,  # type: ignore[arg-type]
        http_client_factory=lambda: httpx.AsyncClient(transport=transport),
    )

    # Simulate search results returning a Facebook post URL without direct image_url
    resp = await service.process_search(
        search_query="0912345678",
        image_inputs=[
            FacebookOcrImageInput(
                source_id="facebook",
                post_url="https://www.facebook.com/groups/123/posts/999/",
                image_url=None,
            )
        ],
        auto_discover=True,
    )

    assert resp.discovered_image_count == 1
    assert resp.processed_image_count == 1
    assert resp.matched_image_count == 1
    assert len(resp.results) == 1
    assert resp.results[0].post_url == "https://www.facebook.com/groups/123/posts/999/"
    assert resp.results[0].image_url == "https://encrypted-tbn0.gstatic.com/images?q=tbn:fbpost999"
    assert resp.results[0].processing_status == "MATCHED"

