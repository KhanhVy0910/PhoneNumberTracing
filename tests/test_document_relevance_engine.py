"""Comprehensive tests for Document Relevance Engine (all 12 scenarios + API + Brave/Serper)."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.document_processor import DocumentProcessor
from app.core.document_search_service import DocumentSearchService
from app.core.query_expansion import DocumentQueryExpander
from app.core.relevance_scorer import DocumentRelevanceScorer
from app.core.source_quality import SourceQualityEvaluator
from app.core.text_normalizer import normalize_text
from app.database.database import create_tables, get_session_factory, init_engine
from app.main import create_app
from app.schemas.document import DocumentSearchRequest
from app.sources.base import RawSourceHit
from app.sources.registry import SourceRegistry
from app.schemas.result import SourceCategory


def _make_doc(
    title: str,
    url: str,
    snippet: str,
    provider: str = "Google Search",
    query_used: str = "Trần Quang Vinh",
):
    proc = DocumentProcessor()
    docs, _, _ = proc.process(
        [
            RawSourceHit(
                source_id="google",
                source_name=provider,
                url=url,
                title=title,
                snippet=snippet,
                category=SourceCategory.DOCUMENTS,
                query_used=query_used,
            )
        ]
    )
    return docs[0]


# 1 & 2. Vietnamese accented and unaccented text normalization & query expansion
def test_vietnamese_accented_and_unaccented_normalization_and_expansion():
    nt = normalize_text("  PGS. TS. Trần Quang Vinh — Đại học Bách Khoa!  ")
    assert nt.original == "  PGS. TS. Trần Quang Vinh — Đại học Bách Khoa!  "
    assert "trần quang vinh" in nt.normalized
    assert "tran quang vinh" in nt.unaccented
    assert "dai" in nt.unaccented_tokens

    expander = DocumentQueryExpander()
    queries = expander.expand("Trần Quang Vinh", context="HUST", include_unaccented_variant=True)
    q_strs = [q.query_string for q in queries]
    assert any("Trần Quang Vinh" in s for s in q_strs)
    assert any("Tran Quang Vinh" in s for s in q_strs)

    # Domain-restricted query
    dom_q = expander.expand("Trần Quang Vinh", domains=["https://www.hust.edu.vn/path"])
    assert dom_q[0].query_string.startswith("site:hust.edu.vn ")


# 3 & 4. Exact phrase matching vs partial text matching
def test_exact_phrase_vs_partial_text_matching():
    scorer = DocumentRelevanceScorer()

    exact_doc = _make_doc(
        title="Hồ sơ giảng viên Trần Quang Vinh",
        url="https://research.hust.edu.vn/vinh.tranquang1",
        snippet="Công bố khoa học năm 2025 tại Đại học Bách khoa Hà Nội.",
    )
    unacc_exact_doc = _make_doc(
        title="Vinh Tran Quang - Lab Member",
        url="https://research.hust.edu.vn/member",
        snippet="Tran Quang Vinh teaches wireless sensor networks.",
    )
    partial_doc = _make_doc(
        title="Danh sách đề tài của Trần Văn A và nhóm Quang",
        url="https://example.org/list",
        snippet="Thông tin đề tài tổng hợp năm 2024.",
    )

    s_exact = scorer.score(exact_doc, query="Trần Quang Vinh")
    s_unacc = scorer.score(unacc_exact_doc, query="Trần Quang Vinh")
    s_partial = scorer.score(partial_doc, query="Trần Quang Vinh")

    assert s_exact.text_match_score == 100.0
    assert s_exact.relevance_label == "High document relevance"
    assert s_exact.verification_status == "verified"

    assert s_unacc.text_match_score >= 85.0
    assert s_partial.text_match_score < s_unacc.text_match_score
    assert s_partial.verification_status == "partial_match"


# 5. Context matching
def test_context_matching_boosts_matching_context():
    scorer = DocumentRelevanceScorer()
    doc = _make_doc(
        title="Trần Quang Vinh — Công bố khoa học",
        url="https://research.hust.edu.vn/paper-2025.pdf",
        snippet="Nghiên cứu an toàn mạng và Wireless Sensor Networks tại HUST năm 2025.",
    )
    with_match = scorer.score(doc, query="Trần Quang Vinh", context="HUST an toàn mạng")
    with_mismatch = scorer.score(doc, query="Trần Quang Vinh", context="y sinh bệnh viện")

    assert with_match.context_score > with_mismatch.context_score
    assert with_match.relevance_score > with_mismatch.relevance_score


# 6 & 8. Duplicate URLs and Invalid URLs
def test_document_processor_deduplicates_and_rejects_invalid_urls():
    proc = DocumentProcessor()
    hits = [
        RawSourceHit("google", "Google Search", "https://research.hust.edu.vn/doc1?utm_source=x", "Doc 1", "Short", SourceCategory.DOCUMENTS, "q"),
        RawSourceHit("brave", "Brave Search", "https://research.hust.edu.vn/doc1/", "Doc 1", "Much longer informative snippet about HUST paper", SourceCategory.DOCUMENTS, "q"),
        RawSourceHit("google", "Google Search", "http://127.0.0.1:8000/admin", "Local SSRF", "0912345678", SourceCategory.DOCUMENTS, "q"),
        RawSourceHit("google", "Google Search", "javascript:alert(1)", "XSS", "bad", SourceCategory.DOCUMENTS, "q"),
        RawSourceHit("google", "Google Search", "not-a-valid-url", "Bad", "bad", SourceCategory.DOCUMENTS, "q"),
    ]
    docs, dup_count, rejected = proc.process(hits)
    assert len(docs) == 1
    assert dup_count == 1
    assert rejected == 3
    assert "Much longer informative snippet" in docs[0].snippet
    assert "Google Search" in docs[0].also_found_in or docs[0].provider == "Google Search"


# 7. Missing snippets
def test_missing_snippet_lowers_completeness_and_verification():
    scorer = DocumentRelevanceScorer()
    no_snip = _make_doc(
        title="Trần Quang Vinh",
        url="https://example.org/page",
        snippet="",
    )
    with_snip = _make_doc(
        title="Trần Quang Vinh — Public Research Record",
        url="https://example.org/research/2025/paper",
        snippet="Published report in 2025 discussing Trần Quang Vinh and distributed network protocols in detail.",
    )
    r_no = scorer.score(no_snip, query="Trần Quang Vinh")
    r_yes = scorer.score(with_snip, query="Trần Quang Vinh")

    assert r_no.completeness_score < r_yes.completeness_score
    assert r_no.verification_status != "verified"


# 11 & 12. Official institutional documents vs unknown public domains
def test_institutional_source_vs_unknown_public_domain():
    evaluator = SourceQualityEvaluator()
    inst = evaluator.evaluate(
        url="https://research.hust.edu.vn/vinh.tranquang1",
        domain="research.hust.edu.vn",
        title="PGS. TS. Trần Quang Vinh - HUST",
        snippet="Trường Đại học Bách khoa Hà Nội, công bố khoa học 2025.",
        publication_date="2025",
    )
    unknown = evaluator.evaluate(
        url="https://random-public-blog-99.example.org/post",
        domain="random-public-blog-99.example.org",
        title="Random post",
        snippet="Short note mentioning a name.",
        publication_date=None,
    )
    assert inst.is_institutional is True
    assert unknown.is_institutional is False
    assert inst.score > unknown.score
    assert "does not verify all document claims" in inst.explanation


# 9 & 10. Search provider timeout and empty results + Serper + Brave integration
@pytest.mark.asyncio
async def test_document_search_service_timeout_isolation_and_empty_results(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'docsvc.db').as_posix()}",
        serper_api_key="test-serper",
        brave_search_api_key="test-brave",
        request_timeout_seconds=5.0,
        rate_limit_delay_seconds=0.0,
        respect_robots_txt=False,
    )
    init_engine(settings.database_url)
    create_tables()
    db = get_session_factory()()
    SourceRegistry(settings=settings).sync_to_db(db)

    def handler_timeout_and_ok(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if "api.search.brave.com" in url:
            raise httpx.ReadTimeout("Brave timed out")
        if "google.serper.dev" in url:
            return httpx.Response(
                200,
                json={
                    "organic": [
                        {
                            "title": "PGS. TS. Trần Quang Vinh - HUST",
                            "link": "https://research.hust.edu.vn/vinh.tranquang1",
                            "snippet": "Công bố khoa học tại Đại học Bách khoa Hà Nội 2025.",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    svc = DocumentSearchService(settings=settings)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_timeout_and_ok)) as client:
        res = await svc.search(
            db,
            DocumentSearchRequest(query="Trần Quang Vinh", context="HUST"),
            client=client,
        )

    assert res.total_results == 1
    assert res.results[0].is_institutional_source is True
    assert res.results[0].relevance_score >= 70.0
    statuses = {s.provider_id: s.status for s in res.provider_statuses}
    assert statuses["google"] == "available"
    assert statuses["brave"] == "timeout"

    # Empty results case
    empty_transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"organic": [], "web": {"results": []}})
    )
    async with httpx.AsyncClient(transport=empty_transport) as client:
        empty_res = await svc.search(
            db,
            DocumentSearchRequest(query="nonexistent_xyz_token_999"),
            client=client,
        )
    assert empty_res.total_results == 0
    assert empty_res.results == []


def test_document_search_api_endpoint_and_validation(tmp_path):
    settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'docapi.db').as_posix()}",
        rate_limit_delay_seconds=0.0,
        respect_robots_txt=False,
        serper_api_key="",
        brave_search_api_key="",
    )
    app = create_app(custom_settings=settings)
    with TestClient(app) as client:
        bad = client.post("/api/document-search", json={"query": "leaked db dump"})
        assert bad.status_code == 422

        ok = client.post("/api/document-search", json={"query": "Trần Quang Vinh", "context": "HUST"})
        assert ok.status_code == 200
        body = ok.json()
        assert body["total_results"] == 0
        assert len(body["provider_statuses"]) >= 2
        assert all(p["status"] == "configuration_error" for p in body["provider_statuses"])
