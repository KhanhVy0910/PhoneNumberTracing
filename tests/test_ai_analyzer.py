"""Unit & API tests for GeminiOSINTAnalyzer and /api/search/{session_id}/analyze."""

from __future__ import annotations

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.ai_analyzer import GeminiOSINTAnalyzer, select_meaningful_results
from app.main import create_app
from app.schemas.result import MatchType, SearchResultSchema, SourceCategory, VerificationStatus
from app.utils.http_client import sanitize_message


def _hit(
    idx: int,
    url: str,
    title: str,
    snippet: str,
    match_type: MatchType = MatchType.EXACT,
    verification: VerificationStatus = VerificationStatus.VERIFIED,
    trace_type: str = "post",
) -> SearchResultSchema:
    return SearchResultSchema(
        id=f"r_{idx}",
        source_id="google",
        source_name="Google Search",
        domain="facebook.com",
        url=url,
        title=title,
        snippet=snippet,
        category=SourceCategory.SOCIAL_MEDIA,
        trace_type=trace_type,
        match_type=match_type,
        verification_status=verification,
        collected_at="2026-12-19T12:00:00Z",
        query_used='"0912345678"',
    )


def test_select_meaningful_results_prefers_verified_posts_and_accounts():
    hits = [
        _hit(1, "https://example.com/noise", "Noise", "No match", MatchType.INDIRECT, VerificationStatus.UNVERIFIED, "webpage"),
        _hit(2, "https://facebook.com/groups/1/posts/2", "Recruitment Post", "Call 0912.345.678", MatchType.FORMAT, VerificationStatus.VERIFIED, "post"),
        _hit(3, "https://tiktok.com/@shop", "Shop Bio", "SĐT 0912345678", MatchType.EXACT, VerificationStatus.VERIFIED, "account"),
    ]
    selected = select_meaningful_results(hits)
    assert len(selected) == 2
    assert selected[0].id == "r_3"
    assert selected[1].id == "r_2"


@pytest.mark.asyncio
async def test_ai_analyzer_missing_key_and_insufficient_data(temp_settings):
    analyzer = GeminiOSINTAnalyzer(temp_settings)
    res_nokey = await analyzer.analyze("091****678", "VN", [])
    assert res_nokey.status == "unavailable"

    with_key = Settings(
        database_url=temp_settings.database_url,
        gemini_api_key="test-key",
        gemini_model="gemini-3.5-flash-lite",
        enable_ai_analysis=True,
    )
    analyzer2 = GeminiOSINTAnalyzer(with_key)
    res_empty = await analyzer2.analyze("091****678", "VN", [])
    assert res_empty.status == "insufficient_data"


@pytest.mark.asyncio
async def test_ai_analyzer_parses_gemini_json_and_filters_hallucinated_urls(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'ai.db').as_posix()}",
        gemini_api_key="AQ.FakeTestKeyForUnitTestingOnly12345",
        gemini_model="gemini-3.5-flash-lite",
        enable_ai_analysis=True,
    )
    hits = [
        _hit(
            1,
            "https://www.facebook.com/groups/dev/posts/101",
            "Tuyển Python Dev Hà Nội",
            "Liên hệ HR Ms. Lan 0912.345.678",
            trace_type="post",
        )
    ]

    gemini_payload = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "executive_summary": "Số điện thoại xuất hiện trong bài đăng tuyển dụng Python Dev tại Hà Nội.",
                                    "exposure_level": "moderate",
                                    "exposure_reason": "Xuất hiện công khai kèm thông tin liên hệ HR trên bài viết nhóm Facebook.",
                                    "inferred_entities": [
                                        {
                                            "label": "HR Ms. Lan / Tuyển Python Dev Hà Nội",
                                            "category": "role",
                                            "confidence": "high",
                                            "reasoning": "Snippet bài viết ghi rõ 'Liên hệ HR Ms. Lan 0912.345.678'.",
                                            "evidence_urls": [
                                                "https://www.facebook.com/groups/dev/posts/101",
                                                "https://hallucinated.example.com/fake",
                                            ],
                                        }
                                    ],
                                    "key_findings": [
                                        {
                                            "title": "Bài đăng tuyển dụng trên Facebook Group",
                                            "detail": "Nhắc tới vị trí Python Dev tại Hà Nội.",
                                            "trace_type": "post",
                                            "confidence": "high",
                                            "source_url": "https://www.facebook.com/groups/dev/posts/101",
                                        }
                                    ],
                                    "notable_patterns": ["Sử dụng làm số liên hệ tuyển dụng công khai"],
                                    "recommended_queries": ['"Ms. Lan" "0912.345.678"'],
                                }
                            )
                        }
                    ]
                }
            }
        ]
    }

    captured = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["x_goog_key"] = req.headers.get("x-goog-api-key")
        return httpx.Response(200, json=gemini_payload)

    analyzer = GeminiOSINTAnalyzer(settings)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await analyzer.analyze("091****678", "VN", hits, client=client)

    assert "gemini-3.5-flash-lite:generateContent" in captured["url"]
    assert captured["x_goog_key"] == "AQ.FakeTestKeyForUnitTestingOnly12345"
    assert res.status == "completed"
    assert res.exposure_level == "moderate"
    assert res.meaningful_hits_used == 1
    assert len(res.inferred_entities) == 1
    # Hallucinated URL outside evidence pool must be stripped
    assert res.inferred_entities[0].evidence_urls == ["https://www.facebook.com/groups/dev/posts/101"]
    assert len(res.key_findings) == 1


def test_analyze_endpoint_persists_and_returns_cached_result(tmp_path):
    mock_settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'ai_api.db').as_posix()}",
        enable_mock_provider=True,
        rate_limit_delay_seconds=0.0,
        respect_robots_txt=False,
        gemini_api_key="",
        enable_ai_analysis=True,
    )
    app = create_app(custom_settings=mock_settings)
    with TestClient(app) as client:
        client.patch("/api/sources/mock_provider", json={"enabled": True})
        start = client.post(
            "/api/search",
            json={"phone_number": "0912345678", "region": "VN", "source_ids": ["mock_provider"]},
        )
        sid = start.json()["session_id"]
        for _ in range(30):
            st = client.get(f"/api/search/{sid}/status").json()
            if st["status"] in ("completed", "cancelled", "failed"):
                break
            time.sleep(0.05)

        analyze = client.post(f"/api/search/{sid}/analyze", json={"force_refresh": False})
        assert analyze.status_code == 200
        assert analyze.json()["status"] == "unavailable"


def test_sanitize_message_redacts_aq_gemini_keys():
    msg = sanitize_message("Error calling Gemini with key AQ.FakeUnitTestKeyNotReal1234567890")
    assert "AQ.FakeUnitTestKey" not in msg
    assert "[REDACTED]" in msg


def test_parse_truncated_gemini_json_recovers_cleanly():
    from app.core.ai_analyzer import _parse_gemini_json

    truncated = (
        '{"executive_summary": "Tóm tắt kết quả công khai.", '
        '"exposure_level": "moderate", '
        '"inferred_entities": [{"label": "Shop ABC", "category": "organization", '
        '"confidence": "high", "reasoning": "Nội dung bị cắt giữa chừng'
    )
    parsed = _parse_gemini_json(truncated)
    assert parsed["executive_summary"] == "Tóm tắt kết quả công khai."
    assert parsed["exposure_level"] == "moderate"
    assert parsed["inferred_entities"][0]["label"] == "Shop ABC"
