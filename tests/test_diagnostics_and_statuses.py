"""Deterministic Phase 6 tests covering HTTP statuses, transport/DNS/SSL/timeout errors,
CAPTCHA responses, invalid JSON/HTML, missing API keys, Retry-After backoff, and sanitized diagnostics.
"""

from __future__ import annotations

import socket
import ssl

import httpx
import pytest

from app.config import Settings
from app.core.phone_parser import parse_phone_number
from app.core.query_generator import QueryGenerator
from app.schemas.result import SourceOutcome, SourceStatus
from app.sources.base import ExecutionContext
from app.sources.registry import SourceRegistry
from app.utils.http_client import fetch_with_retry, sanitize_message
from app.utils.robots import RobotsTxtChecker
from app.utils.security import HostRateLimiter


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status_code,body,expected_outcome",
    [
        (401, '{"message":"401 Unauthorized"}', SourceOutcome.AUTH_REQUIRED),
        (403, "<html>Access Denied</html>", SourceOutcome.ACCESS_FORBIDDEN),
        (403, "<html><div class='cf-turnstile'>Verify</div></html>", SourceOutcome.CAPTCHA_REQUIRED),
        (404, "Not Found", SourceOutcome.NOT_SUPPORTED),
        (429, "Too Many Requests", SourceOutcome.RATE_LIMITED),
        (500, "Internal Server Error", SourceOutcome.TEMPORARILY_UNAVAILABLE),
        (503, "Service Unavailable", SourceOutcome.TEMPORARILY_UNAVAILABLE),
        (202, "<html><div class='anomaly-modal'>Challenge</div></html>", SourceOutcome.CAPTCHA_REQUIRED),
    ],
)
async def test_http_status_classification_matrix(status_code, body, expected_outcome):
    transport = httpx.MockTransport(
        lambda req: httpx.Response(
            status_code,
            text=body,
            headers={"Content-Type": "text/html", "Server": "cloudflare", "Retry-After": "120"},
        )
    )
    async with httpx.AsyncClient(transport=transport) as client:
        res = await fetch_with_retry(
            client,
            "GET",
            "https://example.org/test",
            source_id="test_src",
            max_retries=0,
        )

    assert res.outcome == expected_outcome
    assert res.diagnostics.http_status_code == status_code
    assert res.diagnostics.server_header == "cloudflare"
    assert res.diagnostics.response_content_type == "text/html"
    assert res.diagnostics.retry_after == "120"


@pytest.mark.asyncio
async def test_http_200_and_retry_after_backoff():
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, text="rate limit", headers={"Retry-After": "0"})
        return httpx.Response(200, json={"ads": []}, headers={"Content-Type": "application/json"})

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        res = await fetch_with_retry(
            client,
            "GET",
            "https://gateway.chotot.com/v1/public/ad-listing",
            source_id="chotot",
            max_retries=1,
        )

    assert calls["n"] == 2
    assert res.outcome is None
    assert res.response is not None and res.response.status_code == 200
    assert res.diagnostics.attempts == 2


@pytest.mark.asyncio
async def test_dns_ssl_timeout_and_network_exceptions():
    def _raise(exc):
        def handler(req):
            raise exc
        return httpx.MockTransport(handler)

    # DNS failure
    dns_err = httpx.ConnectError("DNS failed")
    dns_err.__cause__ = socket.gaierror(11001, "getaddrinfo failed")
    async with httpx.AsyncClient(transport=_raise(dns_err)) as c:
        r_dns = await fetch_with_retry(c, "GET", "https://nohost.invalid", source_id="dns_test", max_retries=0)
    assert r_dns.outcome == SourceOutcome.DNS_ERROR
    assert r_dns.diagnostics.exception_class == "ConnectError"

    # SSL failure
    ssl_err = httpx.ConnectError("TLS handshake failed")
    ssl_err.__cause__ = ssl.SSLError("CERTIFICATE_VERIFY_FAILED")
    async with httpx.AsyncClient(transport=_raise(ssl_err)) as c:
        r_ssl = await fetch_with_retry(c, "GET", "https://badssl.invalid", source_id="ssl_test", max_retries=0)
    assert r_ssl.outcome == SourceOutcome.SSL_ERROR

    # Timeout failure
    async with httpx.AsyncClient(transport=_raise(httpx.ReadTimeout("timed out"))) as c:
        r_to = await fetch_with_retry(c, "GET", "https://slow.invalid", source_id="to_test", max_retries=0)
    assert r_to.outcome == SourceOutcome.TIMEOUT

    # Generic network failure
    async with httpx.AsyncClient(transport=_raise(httpx.ConnectError("Connection refused"))) as c:
        r_net = await fetch_with_retry(c, "GET", "https://down.invalid", source_id="net_test", max_retries=0)
    assert r_net.outcome == SourceOutcome.NETWORK_ERROR


@pytest.mark.asyncio
async def test_invalid_json_invalid_html_missing_key_and_unsupported(temp_settings):
    reg = SourceRegistry(settings=temp_settings)
    phone = parse_phone_number("0912345678", "VN")

    # 1. Invalid JSON -> PARSING_ERROR
    bad_json_transport = httpx.MockTransport(lambda req: httpx.Response(200, text="{not valid json"))
    ct = reg.build_adapter(reg._definitions["chotot"])
    async with httpx.AsyncClient(transport=bad_json_transport) as c:
        ctx = ExecutionContext(
            client=c,
            settings=temp_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
        )
        res_json = await ct.search(phone, ctx)
    assert res_json.outcome == SourceOutcome.PARSING_ERROR

    # 2. Invalid HTML -> PARSING_ERROR
    bad_html_transport = httpx.MockTransport(lambda req: httpx.Response(200, text="not-html-at-all"))
    ddg = reg.build_adapter(reg._definitions["duckduckgo"])
    async with httpx.AsyncClient(transport=bad_html_transport) as c:
        ctx = ExecutionContext(
            client=c,
            settings=temp_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
        )
        res_html = await ddg.search(phone, ctx)
    assert res_html.outcome == SourceOutcome.PARSING_ERROR

    # 3. Missing API key -> CONFIGURATION_ERROR (Google) & AUTH_REQUIRED (GitHub 401)
    google = reg.build_adapter(reg._definitions["google"])
    gh_401_transport = httpx.MockTransport(lambda req: httpx.Response(401, json={"message": "401 Unauthorized"}))
    github = reg.build_adapter(reg._definitions["github"])
    async with httpx.AsyncClient(transport=gh_401_transport) as c:
        ctx = ExecutionContext(
            client=c,
            settings=temp_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
        )
        res_google = await google.search(phone, ctx)
        res_gh = await github.search(phone, ctx)
    assert res_google.outcome == SourceOutcome.CONFIGURATION_ERROR
    assert res_google.diagnostics.provider_config_status == "missing_api_key"
    assert res_gh.outcome == SourceOutcome.AUTH_REQUIRED

    # 4. Unsupported endpoint (404) -> NOT_SUPPORTED
    not_found_transport = httpx.MockTransport(lambda req: httpx.Response(404, text="Not Found"))
    ao = reg.build_adapter(reg._definitions["archive_org"])
    async with httpx.AsyncClient(transport=not_found_transport) as c:
        ctx = ExecutionContext(
            client=c,
            settings=temp_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
        )
        res_404 = await ao.search(phone, ctx)
    assert res_404.outcome == SourceOutcome.NOT_SUPPORTED


@pytest.mark.asyncio
async def test_session_provider_circuit_breaker_prevents_repeated_hammering(temp_settings):
    calls = {"ddg": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["ddg"] += 1
        return httpx.Response(202, text="<html><div class='anomaly-modal'>Bot</div></html>")

    reg = SourceRegistry(settings=temp_settings)
    ddg = reg.build_adapter(reg._definitions["duckduckgo"])
    topcv = reg.build_adapter(reg._definitions["topcv"])
    ybox = reg.build_adapter(reg._definitions["ybox"])
    phone = parse_phone_number("0912345678", "VN")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        ctx = ExecutionContext(
            client=c,
            settings=temp_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
            search_provider_pool=[ddg],
        )
        r1 = await topcv.search(phone, ctx)
        r2 = await ybox.search(phone, ctx)

    # DuckDuckGo was only hit ONCE across both domain adapters thanks to provider_health cache!
    assert calls["ddg"] == 1
    assert r1.outcome == SourceOutcome.CAPTCHA_REQUIRED
    assert r2.outcome == SourceOutcome.CAPTCHA_REQUIRED


def test_sanitize_message_redacts_secrets_and_phone():
    raw = "GET https://googleapis.com?key=AIzaSySecretKey123&q=0912345678 Authorization: Bearer secret.jwt.token"
    sanitized = sanitize_message(raw)
    assert "AIzaSySecretKey123" not in sanitized
    assert "0912345678" not in sanitized
    assert "secret.jwt.token" not in sanitized
    assert "[REDACTED]" in sanitized


@pytest.mark.asyncio
async def test_google_serper_adapter_sends_gl_vn_and_parses_organic(tmp_path):
    import json

    captured = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured["url"] = str(req.url)
        captured["api_key"] = req.headers.get("X-API-KEY")
        captured["body"] = json.loads(req.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "organic": [
                    {
                        "title": "Public Contact - 0912345678",
                        "link": "https://www.topcv.vn/viec-lam/demo-1",
                        "snippet": "Hotline 0912345678",
                    }
                ]
            },
            headers={"Content-Type": "application/json"},
        )

    serper_settings = Settings(
        database_url=f"sqlite:///{(tmp_path / 'serper.db').as_posix()}",
        default_region="VN",
        serper_api_key="test-serper-key",
        rate_limit_delay_seconds=0.0,
        respect_robots_txt=False,
    )
    reg = SourceRegistry(settings=serper_settings)
    google = reg.build_adapter(reg._definitions["google"])
    phone = parse_phone_number("0912345678", "VN")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        ctx = ExecutionContext(
            client=c,
            settings=serper_settings,
            query_generator=QueryGenerator(),
            rate_limiter=HostRateLimiter(0.0),
            robots_checker=RobotsTxtChecker("Test", enabled=False),
        )
        res = await google.search(phone, ctx)

    assert captured["url"] == "https://google.serper.dev/search"
    assert captured["api_key"] == "test-serper-key"
    assert captured["body"]["gl"] == "vn"
    assert captured["body"]["hl"] == "vi"
    assert res.outcome == SourceOutcome.AVAILABLE
    assert len(res.hits) >= 1
    assert res.hits[0].url == "https://www.topcv.vn/viec-lam/demo-1"
