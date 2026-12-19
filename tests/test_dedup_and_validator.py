"""Unit tests for ResultValidator, Deduplicator, and ResultAggregator."""

from app.core.deduplicator import Deduplicator
from app.core.phone_parser import parse_phone_number
from app.core.result_aggregator import ResultAggregator
from app.core.result_validator import ResultValidator
from app.schemas.result import MatchType, SourceCategory, VerificationStatus
from app.sources.base import RawSourceHit, SourceDefinition
from app.schemas.result import SourceStatus


def test_validator_match_types_and_ssrf_rejection():
    phone = parse_phone_number("0912345678", "VN")
    validator = ResultValidator()

    # Exact match
    exact_hit = RawSourceHit(
        source_id="bing",
        source_name="Bing Search",
        url="https://topcv.vn/job/1",
        title="Job Posting",
        snippet="Contact HR at 0912345678",
        category=SourceCategory.RECRUITMENT,
        query_used='"0912345678"',
    )
    res_exact = validator.validate(exact_hit, phone)
    assert res_exact is not None
    assert res_exact.result.match_type == MatchType.EXACT
    assert res_exact.result.verification_status == VerificationStatus.VERIFIED

    # Format match (dotted)
    fmt_hit = RawSourceHit(
        source_id="bing",
        source_name="Bing Search",
        url="https://chotot.com/123.htm",
        title="Listing",
        snippet="Call 0912.345.678",
        category=SourceCategory.CLASSIFIEDS,
        query_used='"0912.345.678"',
    )
    res_fmt = validator.validate(fmt_hit, phone)
    assert res_fmt is not None
    assert res_fmt.result.match_type == MatchType.FORMAT
    assert res_fmt.result.verification_status == VerificationStatus.VERIFIED

    # Indirect match
    ind_hit = RawSourceHit(
        source_id="bing",
        source_name="Bing Search",
        url="https://example.com/page",
        title="Company Page",
        snippet="Public directory listing",
        category=SourceCategory.OTHER,
        query_used='"0912345678"',
    )
    res_ind = validator.validate(ind_hit, phone)
    assert res_ind is not None
    assert res_ind.result.match_type == MatchType.INDIRECT
    assert res_ind.result.verification_status == VerificationStatus.UNVERIFIED

    # SSRF unsafe URL rejected
    ssrf_hit = RawSourceHit(
        source_id="bing",
        source_name="Bing Search",
        url="http://127.0.0.1:8000/secret",
        title="Internal",
        snippet="0912345678",
        category=SourceCategory.OTHER,
        query_used='"0912345678"',
    )
    assert validator.validate(ssrf_hit, phone) is None


def test_trace_type_classification_for_posts_accounts_and_comments():
    from app.core.result_validator import classify_trace_type

    assert (
        classify_trace_type(
            "https://www.facebook.com/page123/posts/999",
            "Bài đăng tuyển dụng",
            "Liên hệ 0912.345.678",
            SourceCategory.SOCIAL_MEDIA,
        )
        == "post"
    )
    assert (
        classify_trace_type(
            "https://www.tiktok.com/@shop_abc",
            "Shop ABC",
            "SĐT 0912345678",
            SourceCategory.SOCIAL_MEDIA,
        )
        == "account"
    )
    assert (
        classify_trace_type(
            "https://www.facebook.com/groups/123/permalink/456/?comment_id=789",
            "Bình luận trong nhóm",
            "Inbox 0912 345 678",
            SourceCategory.SOCIAL_MEDIA,
        )
        == "comment"
    )
    assert (
        classify_trace_type(
            "https://www.scribd.com/document/123/bao-cao",
            "Báo cáo PDF",
            "0912345678",
            SourceCategory.DOCUMENTS,
        )
        == "document"
    )


def test_deduplicator_and_aggregator_category_inference():
    phone = parse_phone_number("0912345678", "VN")
    defs = [
        SourceDefinition(
            id="topcv",
            name="TopCV",
            domain="topcv.vn",
            category=SourceCategory.RECRUITMENT,
            source_type="recruitment",
            integration_method="search_indexed",
            enabled=True,
            availability="available",
            status=SourceStatus.INTEGRATED,
            priority="P1",
            description="",
            adapter_type="search_indexed",
        )
    ]
    agg = ResultAggregator(source_definitions=defs)

    hits = [
        RawSourceHit(
            source_id="bing",
            source_name="Bing Search",
            url="https://www.topcv.vn/viec-lam/123?utm_source=bing",
            title="TopCV Job",
            snippet="Contact 0912345678",
            category=SourceCategory.SEARCH_ENGINES,
            query_used='"0912345678"',
        ),
        RawSourceHit(
            source_id="topcv",
            source_name="TopCV",
            url="https://www.topcv.vn/viec-lam/123/",
            title="TopCV Job",
            snippet="Directory snippet",
            category=SourceCategory.RECRUITMENT,
            query_used="site:topcv.vn",
        ),
        RawSourceHit(
            source_id="bing",
            source_name="Bing Search",
            url="https://example.org/brochure.pdf",
            title="Brochure PDF",
            snippet="Hotline 0912 345 678",
            category=SourceCategory.SEARCH_ENGINES,
            query_used='"0912345678" filetype:pdf',
        ),
    ]

    results, dup_count, cat_counts = agg.aggregate(hits, phone)
    assert len(results) == 2
    assert dup_count == 1
    # TopCV URL from Bing inferred as RECRUITMENT and merged with TopCV
    topcv_res = next(r for r in results if "topcv.vn" in r.url)
    assert topcv_res.category == SourceCategory.RECRUITMENT
    assert "TopCV" in topcv_res.also_found_in or topcv_res.source_name == "TopCV"
    assert cat_counts.get("documents") == 1
