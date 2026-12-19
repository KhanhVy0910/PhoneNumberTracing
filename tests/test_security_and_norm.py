"""Unit tests for SSRF protection, URL canonicalization, and phone masking in logs."""

import logging

import pytest

from app.utils.logging import PhoneMaskingFilter, mask_phone_in_text
from app.utils.normalization import canonicalize_url, clean_snippet, extract_domain
from app.utils.security import is_safe_public_url


def test_ssrf_blocks_private_and_local_urls():
    blocked = [
        "http://127.0.0.1:8000/admin",
        "http://localhost/secret",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.1/internal",
        "http://192.168.1.10/router",
        "http://172.16.0.5/api",
        "file:///C:/Windows/win.ini",
        "javascript:alert(1)",
        "https://user:pass@example.com/page",
        "http://intranet.local/data",
    ]
    for url in blocked:
        safe, _ = is_safe_public_url(url)
        assert safe is False, f"Expected SSRF block for {url}"


def test_ssrf_allows_valid_public_urls():
    safe, _ = is_safe_public_url("https://www.topcv.vn/viec-lam/123")
    assert safe is True


def test_canonicalize_url_strips_tracking_and_trailing_slash():
    u1 = canonicalize_url("HTTPS://Example.COM/jobs/123/?utm_source=fb&fbclid=xyz&page=2#top")
    u2 = canonicalize_url("https://example.com/jobs/123?page=2")
    assert u1 == u2 == "https://example.com/jobs/123?page=2"
    assert extract_domain(u1) == "example.com"


def test_clean_snippet_strips_html():
    assert clean_snippet("<b>Contact:</b> 0912&nbsp;345&nbsp;678") == "Contact: 0912 345 678"


def test_log_filter_masks_phone_numbers():
    masked = mask_phone_in_text("Searching for 0912345678 and +84987654321")
    assert "0912345678" not in masked
    assert "84987654321" not in masked

    flt = PhoneMaskingFilter()
    rec = logging.LogRecord("test", logging.INFO, "", 0, "Target %s", ("0912345678",), None)
    flt.filter(rec)
    assert "0912345678" not in rec.args[0]


@pytest.mark.asyncio
async def test_host_rate_limiter_respects_researchgate_override():
    import time

    from app.utils.security import HostRateLimiter

    limiter = HostRateLimiter(0.01, per_host_intervals={"researchgate.net": 0.12}, jitter_seconds=0.0)
    assert limiter.has_override("www.researchgate.net") is True
    assert limiter.get_interval("example.com") == 0.01

    t0 = time.perf_counter()
    await limiter.acquire("www.researchgate.net")
    await limiter.acquire("researchgate.net")
    elapsed = time.perf_counter() - t0
    assert elapsed >= 0.10
