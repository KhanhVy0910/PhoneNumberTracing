"""Unit and integration tests for grouped dorks, page enrichment, sessions history, and follow-up API."""

from __future__ import annotations

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.ai_analyzer import GeminiOSINTAnalyzer
from app.core.page_enricher import PublicPageEnricher, _extract_focused_excerpt
from app.core.phone_parser import parse_phone_number
from app.core.query_generator import QueryGenerator
from app.main import create_app
from app.schemas.result import MatchType, SearchResultSchema, SourceCategory, SourceOutcome, VerificationStatus
from app.sources.base import ExecutionContext
from app.sources.registry import SourceRegistry
from app.utils.robots import RobotsTxtChecker
from app.utils.security import HostRateLimiter


def test_registry_fast_grouped_collapses_search_indexed_adapters(temp_settings, db_session):
    reg = SourceRegistry(settings=temp_settings)
    reg.sync_to_db(db_session)

    grouped, _ = reg.get_active_adapters(db_session, search_mode="fast_grouped")
    deep, _ = reg.get_active_adapters(db_session, search_mode="deep_persite")

    grouped_ids = {a.source_id for a in grouped}
    assert "group_social" in grouped_ids
    assert "group_zalo_mentions" in grouped_ids
    assert "group_forums" in grouped_ids
    assert "group_comments_discuss" in grouped_ids
    assert len(grouped) < len(deep)


@pytest.mark.asyncio
async def test_grouped_search_adapter_attributes_hits_to_original_domains(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'grp.db').as_posix()}",
        serper_api_key="test-key",
        rate_limit_delay_seconds=0.0,
        respect_robots_txt=False,
    )
    reg = SourceRegistry(settings=settings)
    db = _init_tmp_db(settings)
    social_grp = next(
        a
        for a in reg.get_active_adapters(db, search_mode="fast_grouped")[0]
        if a.source_id == "group_social"
    )
    google_provider = reg.build_adapter(reg._definitions["google"])
    phone = parse_phone_number("0912345678", "VN")

    serper_resp = {
        "organic": [
            {
                "title": "Shop ABC Facebook",
                "link": "https://www.facebook.com/shopabc/posts/123",
                "snippet": "Zalo 0912.345.678",
            },
            {
                "title": "Shop ABC TikTok",
                "link": "https://www.tiktok.com/@shopabc",
                "snippet": "0912345678",
            },
        ]
    }
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=serper_resp))
    async with httpx.AsyncClient(transport=transport) as c:
        ctx = ExecutionContext(
            client=c,
            settings=settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
            search_provider_pool=[google_provider],
        )
        res = await social_grp.search(phone, ctx)

    assert res.outcome == SourceOutcome.AVAILABLE
    assert len(res.hits) == 2
    assert {h.source_id for h in res.hits} == {"facebook", "tiktok"}


def _init_tmp_db(settings: Settings):
    from app.database.database import create_tables, get_session_factory, init_engine

    init_engine(settings.database_url)
    create_tables()
    db = get_session_factory()()
    SourceRegistry(settings=settings).sync_to_db(db)
    return db


def test_extract_focused_excerpt_finds_phone_context():
    html = """
    <html><head><meta name="description" content="Công ty ABC tuyển dụng" /></head>
    <body>
      <div>Giới thiệu chung rất dài...</div>
      <div>Thông tin liên hệ trực tiếp: Ms. Hương - Phòng Nhân Sự - SĐT/Zalo 0912.345.678 tại Quận 1.</div>
    </body></html>
    """
    excerpt = _extract_focused_excerpt(html, "091****678")
    assert "Công ty ABC tuyển dụng" in excerpt
    assert "Ms. Hương" in excerpt


@pytest.mark.asyncio
async def test_page_enricher_skips_walled_and_private_urls(temp_settings):
    enricher = PublicPageEnricher(temp_settings)
    hits = [
        SearchResultSchema(
            id="1",
            source_id="facebook",
            source_name="Facebook",
            domain="facebook.com",
            url="https://www.facebook.com/posts/1",
            title="FB",
            snippet="0912345678",
            category=SourceCategory.SOCIAL_MEDIA,
            trace_type="post",
            match_type=MatchType.EXACT,
            verification_status=VerificationStatus.VERIFIED,
            collected_at="2026-12-19T12:00:00Z",
        ),
        SearchResultSchema(
            id="2",
            source_id="google",
            source_name="Google",
            domain="127.0.0.1",
            url="http://127.0.0.1:8000/secret",
            title="Local",
            snippet="0912345678",
            category=SourceCategory.OTHER,
            trace_type="webpage",
            match_type=MatchType.EXACT,
            verification_status=VerificationStatus.VERIFIED,
            collected_at="2026-12-19T12:00:00Z",
        ),
    ]
    out = await enricher.enrich(hits, "091****678")
    assert out == {}


@pytest.mark.asyncio
async def test_ai_analyzer_parses_context_clusters_and_zalo_clues(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'ai_v2.db').as_posix()}",
        gemini_api_key="AQ.TestKey1234567890",
        gemini_model="gemini-3.5-flash-lite",
        enable_ai_analysis=True,
    )
    hits = [
        SearchResultSchema(
            id="1",
            source_id="facebook",
            source_name="Facebook",
            domain="facebook.com",
            url="https://www.facebook.com/shopxyz/posts/55",
            title="Shop XYZ",
            snippet="Zalo tên Thảo Vy: 0912.345.678",
            category=SourceCategory.SOCIAL_MEDIA,
            trace_type="post",
            match_type=MatchType.FORMAT,
            verification_status=VerificationStatus.VERIFIED,
            collected_at="2026-12-19T12:00:00Z",
        )
    ]
    resp_json = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {
                            "text": json.dumps(
                                {
                                    "executive_summary": "Liên quan Shop XYZ.",
                                    "exposure_level": "moderate",
                                    "exposure_reason": "Công khai trên Facebook.",
                                    "context_clusters": [
                                        {
                                            "cluster_name": "Bán hàng / Shop XYZ",
                                            "summary": "Bài đăng nhắc tới Zalo Thảo Vy.",
                                            "confidence": "high",
                                            "evidence_urls": ["https://www.facebook.com/shopxyz/posts/55"],
                                        }
                                    ],
                                    "inferred_entities": [],
                                    "key_findings": [],
                                    "zalo_public_clues": ["Bài viết Facebook ghi: 'Zalo tên Thảo Vy: 0912.345.678'"],
                                    "notable_patterns": [],
                                    "recommended_queries": ['"Shop XYZ" "Thảo Vy"'],
                                }
                            )
                        }
                    ]
                }
            }
        ]
    }
    analyzer = GeminiOSINTAnalyzer(settings)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=resp_json))
    ) as c:
        res = await analyzer.analyze("091****678", "VN", hits, client=c, enrich_pages=False)

    assert res.status == "completed"
    assert len(res.context_clusters) == 1
    assert res.context_clusters[0].cluster_name == "Bán hàng / Shop XYZ"
    assert len(res.zalo_public_clues) == 1


def test_sessions_history_and_followup_endpoints(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'hist.db').as_posix()}",
        enable_mock_provider=True,
        rate_limit_delay_seconds=0.0,
        respect_robots_txt=False,
        gemini_api_key="",
    )
    app = create_app(custom_settings=settings)
    with TestClient(app) as client:
        client.patch("/api/sources/mock_provider", json={"enabled": True})
        start = client.post(
            "/api/search",
            json={"phone_number": "0912345678", "region": "VN", "source_ids": ["mock_provider"]},
        )
        sid = start.json()["session_id"]
        for _ in range(30):
            if client.get(f"/api/search/{sid}/status").json()["status"] == "completed":
                break
            time.sleep(0.05)

        hist = client.get("/api/sessions?limit=5")
        assert hist.status_code == 200
        items = hist.json()
        assert len(items) == 1
        assert items[0]["session_id"] == sid
        assert "0912345678" not in items[0]["phone_masked"]


def test_keyword_mode_validation_matching_and_search(tmp_path):
    from app.core.phone_parser import parse_keyword_query
    from app.core.result_validator import ResultValidator
    from app.sources.base import RawSourceHit

    kw = parse_keyword_query("@shop_abc_demo")
    assert kw.info.region_code == "KW"
    assert kw.variants == ["@shop_abc_demo", "shop_abc_demo"]

    validator = ResultValidator()
    hit = RawSourceHit(
        source_id="google",
        source_name="Google Search",
        url="https://www.tiktok.com/@shop_abc_demo",
        title="Shop ABC Demo Official",
        snippet="Contact SHOP_ABC_DEMO for orders",
        category=SourceCategory.SOCIAL_MEDIA,
        query_used='"@shop_abc_demo"',
    )
    validated = validator.validate(hit, kw)
    assert validated is not None
    assert validated.result.match_type == MatchType.EXACT
    assert validated.result.verification_status == VerificationStatus.VERIFIED

    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'kw.db').as_posix()}",
        enable_mock_provider=True,
        rate_limit_delay_seconds=0.0,
        respect_robots_txt=False,
        gemini_api_key="",
    )
    app = create_app(custom_settings=settings)
    with TestClient(app) as client:
        client.patch("/api/sources/mock_provider", json={"enabled": True})
        val = client.post(
            "/api/search/validate",
            json={"phone_number": "khanhvy_osint_test", "input_mode": "keyword"},
        )
        assert val.status_code == 200
        assert val.json()["input_mode"] == "keyword"
        assert val.json()["region_code"] == "KW"

        start = client.post(
            "/api/search",
            json={
                "phone_number": "khanhvy_osint_test",
                "input_mode": "keyword",
                "source_ids": ["mock_provider"],
            },
        )
        assert start.status_code == 200
        sid = start.json()["session_id"]
        for _ in range(30):
            if client.get(f"/api/search/{sid}/status").json()["status"] == "completed":
                break
            time.sleep(0.05)

        sess = client.get(f"/api/search/{sid}").json()
        assert sess["overview"]["phone_masked"] == "khanhvy_osint_test"
        assert sess["overview"]["total_results"] == 1


def test_keyword_unquoted_query_and_vietnamese_accent_matching():
    from app.core.phone_parser import parse_keyword_query
    from app.core.result_validator import ResultValidator
    from app.sources.base import RawSourceHit

    kw = parse_keyword_query("Tran Quang Vinh hust")
    gen = QueryGenerator()
    queries = gen.generate_web_queries(kw, include_documents=False)
    assert queries[0].query_string == "Tran Quang Vinh hust"

    site_q = gen.generate_site_query(kw, "hust.edu.vn")
    assert site_q.query_string == "site:hust.edu.vn Tran Quang Vinh hust"

    validator = ResultValidator()
    hust_hit = RawSourceHit(
        source_id="google",
        source_name="Google Search",
        url="https://research.hust.edu.vn/vinh.tranquang1",
        title="PGS. TS. Trần Quang Vinh - Bách Khoa - HUST",
        snippet="Trường Đại học Bách khoa Hà Nội",
        category=SourceCategory.DOCUMENTS,
        query_used="Tran Quang Vinh hust",
    )
    res = validator.validate(hust_hit, kw)
    assert res is not None
    assert res.result.match_type == MatchType.EXACT
    assert res.result.verification_status == VerificationStatus.VERIFIED
