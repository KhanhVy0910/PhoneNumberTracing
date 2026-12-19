"""Unit tests for query_generator."""

from app.core.phone_parser import parse_phone_number
from app.core.query_generator import QueryGenerator


def test_generate_web_queries_includes_exact_and_documents():
    parsed = parse_phone_number("0912345678", default_region="VN")
    gen = QueryGenerator()
    queries = gen.generate_web_queries(parsed, include_documents=True)

    assert len(queries) >= 2
    assert queries[0].query_kind == "exact_web"
    assert '"0912345678"' in queries[0].query_string
    assert '"+84912345678"' in queries[0].query_string

    doc_queries = [q for q in queries if q.query_kind == "document_filetype"]
    assert len(doc_queries) == 1
    assert "filetype:pdf" in doc_queries[0].query_string


def test_generate_site_query_strips_www():
    parsed = parse_phone_number("0912345678", default_region="VN")
    gen = QueryGenerator()
    q = gen.generate_site_query(parsed, "www.topcv.vn")

    assert q.query_kind == "site_scoped"
    assert q.target_domain == "topcv.vn"
    assert q.query_string.startswith("site:topcv.vn ")
    assert '"0912.345.678"' in q.query_string
    assert '"0912 345 678"' in q.query_string


def test_generate_direct_terms():
    parsed = parse_phone_number("0912345678", default_region="VN")
    gen = QueryGenerator()
    terms = gen.generate_direct_terms(parsed, max_terms=4)
    assert "0912345678" in terms
    assert "0912.345.678" in terms
    assert "+84912345678" in terms
