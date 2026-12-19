"""Unit tests for SourceRegistry and real adapter HTTP handling (401/403/429/202/XML/JSON)."""

import httpx
import pytest

from app.core.phone_parser import parse_phone_number
from app.core.query_generator import QueryGenerator
from app.schemas.result import SourceCategory, SourceOutcome, SourceStatus
from app.sources.base import ExecutionContext
from app.sources.registry import SourceRegistry
from app.utils.robots import RobotsTxtChecker
from app.utils.security import HostRateLimiter


def test_registry_loads_and_toggles_sources(temp_settings, db_session):
    reg = SourceRegistry(settings=temp_settings)
    reg.sync_to_db(db_session)
    sources = reg.list_sources(db_session)
    ids = {s.id for s in sources}

    assert {"bing", "google", "duckduckgo", "topcv", "github", "archive_org", "chotot"}.issubset(ids)

    # Google should be marked configuration_error when no API key is configured
    google_src = next(s for s in sources if s.id == "google")
    assert google_src.status == SourceStatus.CONFIGURATION_ERROR

    # Toggle a source off and verify persistence
    updated = reg.set_enabled(db_session, "topcv", False)
    assert updated is not None and updated.enabled is False

    # Re-syncing must preserve user toggle
    reg.sync_to_db(db_session)
    after = {s.id: s for s in reg.list_sources(db_session)}
    assert after["topcv"].enabled is False


@pytest.mark.asyncio
async def test_bing_rss_adapter_parses_xml(temp_settings):
    rss_xml = """<?xml version="1.0" encoding="utf-8" ?>
    <rss version="2.0"><channel><title>Bing</title>
    <item>
      <title>Tuyển dụng IT - 0912345678</title>
      <link>https://topcv.vn/viec-lam/it-123</link>
      <description>Liên hệ phỏng vấn qua số 0912345678</description>
    </item>
    </channel></rss>"""

    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=rss_xml))
    reg = SourceRegistry(settings=temp_settings)
    bing_adapter = reg.build_adapter(reg._definitions["bing"])
    phone = parse_phone_number("0912345678", "VN")

    async with httpx.AsyncClient(transport=transport) as client:
        ctx = ExecutionContext(
            client=client,
            settings=temp_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
        )
        res = await bing_adapter.search(phone, ctx)

    assert res.outcome == SourceOutcome.AVAILABLE
    assert len(res.hits) >= 1
    assert res.hits[0].url == "https://topcv.vn/viec-lam/it-123"


@pytest.mark.asyncio
async def test_bing_rss_rejects_unrelated_decoy_results(temp_settings):
    decoy_xml = """<?xml version="1.0" encoding="utf-8" ?>
    <rss version="2.0"><channel><title>Bing</title>
    <item>
      <title>Top travel destinations</title>
      <link>https://example.com/travel</link>
      <description>Completely unrelated content with no phone digits</description>
    </item>
    </channel></rss>"""

    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=decoy_xml))
    reg = SourceRegistry(settings=temp_settings)
    bing_adapter = reg.build_adapter(reg._definitions["bing"])
    phone = parse_phone_number("0912345678", "VN")

    async with httpx.AsyncClient(transport=transport) as client:
        ctx = ExecutionContext(
            client=client,
            settings=temp_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
        )
        res = await bing_adapter.search(phone, ctx)

    assert res.outcome == SourceOutcome.CONFIGURATION_ERROR
    assert res.hits == []
    assert res.updated_status == SourceStatus.CONFIGURATION_ERROR


@pytest.mark.asyncio
async def test_duckduckgo_respects_202_bot_challenge(temp_settings):
    transport = httpx.MockTransport(
        lambda req: httpx.Response(202, text="<html><div class='anomaly-modal'>Challenge</div></html>")
    )
    reg = SourceRegistry(settings=temp_settings)
    ddg_adapter = reg.build_adapter(reg._definitions["duckduckgo"])
    phone = parse_phone_number("0912345678", "VN")

    async with httpx.AsyncClient(transport=transport) as client:
        ctx = ExecutionContext(
            client=client,
            settings=temp_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
        )
        res = await ddg_adapter.search(phone, ctx)

    assert res.outcome == SourceOutcome.CAPTCHA_REQUIRED
    assert res.updated_status == SourceStatus.CAPTCHA_REQUIRED


@pytest.mark.asyncio
async def test_github_and_chotot_handle_429_and_success(temp_settings):
    def handler(req: httpx.Request) -> httpx.Response:
        if "api.github.com" in str(req.url):
            return httpx.Response(429, json={"message": "rate limit exceeded"}, headers={"Retry-After": "60"})
        if "gateway.chotot.com" in str(req.url):
            return httpx.Response(
                200,
                json={
                    "ads": [
                        {
                            "list_id": 998877,
                            "subject": "Bán bàn phím cơ",
                            "body": "Liên hệ 0912.345.678",
                            "price_string": "500.000 đ",
                            "area_name": "Hà Nội",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    reg = SourceRegistry(settings=temp_settings)
    gh = reg.build_adapter(reg._definitions["github"])
    ct = reg.build_adapter(reg._definitions["chotot"])
    phone = parse_phone_number("0912345678", "VN")

    async with httpx.AsyncClient(transport=transport) as client:
        ctx = ExecutionContext(
            client=client,
            settings=temp_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
        )
        gh_res = await gh.search(phone, ctx)
        ct_res = await ct.search(phone, ctx)

    assert gh_res.outcome == SourceOutcome.RATE_LIMITED
    assert gh_res.diagnostics is not None
    assert gh_res.diagnostics.http_status_code == 429
    assert gh_res.diagnostics.retry_after == "60"
    assert ct_res.outcome == SourceOutcome.AVAILABLE
    assert ct_res.hits[0].url == "https://www.chotot.com/998877.htm"


@pytest.mark.asyncio
async def test_search_indexed_filters_out_other_domains(temp_settings):
    rss_xml = """<?xml version="1.0" encoding="utf-8" ?>
    <rss version="2.0"><channel><title>Bing</title>
    <item>
      <title>Other site</title>
      <link>https://www.vietnamworks.com/job-1</link>
      <description>0912345678</description>
    </item>
    <item>
      <title>TopCV match</title>
      <link>https://www.topcv.vn/viec-lam/abc</link>
      <description>Liên hệ 0912345678</description>
    </item>
    </channel></rss>"""

    transport = httpx.MockTransport(lambda req: httpx.Response(200, text=rss_xml))
    reg = SourceRegistry(settings=temp_settings)
    bing_provider = reg.build_adapter(reg._definitions["bing"])
    topcv_adapter = reg.build_adapter(reg._definitions["topcv"])
    phone = parse_phone_number("0912345678", "VN")

    async with httpx.AsyncClient(transport=transport) as client:
        ctx = ExecutionContext(
            client=client,
            settings=temp_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
            search_provider_pool=[bing_provider],
        )
        res = await topcv_adapter.search(phone, ctx)

    assert res.outcome == SourceOutcome.AVAILABLE
    assert len(res.hits) == 1
    assert "topcv.vn" in res.hits[0].url
    assert res.hits[0].category == SourceCategory.RECRUITMENT
