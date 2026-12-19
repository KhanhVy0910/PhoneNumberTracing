"""Centralized HTTP client, exception/status classification, Retry-After backoff, and sanitized diagnostics."""

from __future__ import annotations

import asyncio
import email.utils
import json
import random
import re
import socket
import ssl
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from app.config import Settings
from app.schemas.result import SourceDiagnosticsSchema, SourceOutcome, SourceStatus
from app.utils.logging import mask_phone_in_text

_KEY_VALUE_SECRET_PATTERNS = (
    re.compile(r"(?i)(api[_-]?key|token|secret|key|cx|private-token)=([^&\s]+)"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]+"),
)
_STANDALONE_SECRET_PATTERNS = (
    re.compile(r"\bAQ\.[A-Za-z0-9._\-]{12,}"),
    re.compile(r"\bAIza[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\b(?:github_pat|ghp|glpat)_[A-Za-z0-9_]{12,}"),
)

_CAPTCHA_MARKERS = (
    "anomaly-modal",
    "g-recaptcha",
    "hcaptcha",
    "cf-turnstile",
    "challenge-platform",
    "verify you are human",
    "just a moment...",
    "checking your browser",
)

_DNS_ERROR_MARKERS = (
    "name or service not known",
    "nodename nor servname",
    "getaddrinfo failed",
    "temporary failure in name resolution",
    "no such host is known",
)


def sanitize_message(text: Optional[str]) -> Optional[str]:
    """Remove phone numbers, API keys, and auth tokens from diagnostic messages."""
    if not text:
        return text
    cleaned = mask_phone_in_text(str(text))
    for pattern in _KEY_VALUE_SECRET_PATTERNS:
        cleaned = pattern.sub(r"\1=[REDACTED]", cleaned)
    for pattern in _STANDALONE_SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned[:400]


def has_captcha_challenge(body_text: str) -> bool:
    """Detect common anti-bot / CAPTCHA challenge pages without attempting bypass."""
    sample = (body_text or "")[:8000].lower()
    return any(marker in sample for marker in _CAPTCHA_MARKERS)


def outcome_to_source_status(outcome: SourceOutcome) -> SourceStatus:
    """Map an execution outcome directly to the matching granular SourceStatus."""
    if outcome == SourceOutcome.CANCELLED:
        return SourceStatus.AVAILABLE
    return SourceStatus(outcome.value)


def classify_http_status(status_code: int, body_text: str = "") -> SourceOutcome:
    """Classify non-2xx HTTP status codes accurately."""
    if status_code == 202 and has_captcha_challenge(body_text):
        return SourceOutcome.CAPTCHA_REQUIRED
    if status_code == 401:
        return SourceOutcome.AUTH_REQUIRED
    if status_code == 403:
        if has_captcha_challenge(body_text):
            return SourceOutcome.CAPTCHA_REQUIRED
        return SourceOutcome.ACCESS_FORBIDDEN
    if status_code in (404, 405, 410):
        return SourceOutcome.NOT_SUPPORTED
    if status_code == 429:
        return SourceOutcome.RATE_LIMITED
    if status_code in (500, 502, 503, 504):
        return SourceOutcome.TEMPORARILY_UNAVAILABLE
    if 400 <= status_code < 500:
        return SourceOutcome.ACCESS_FORBIDDEN
    if status_code >= 500:
        return SourceOutcome.TEMPORARILY_UNAVAILABLE
    return SourceOutcome.UNKNOWN_ERROR


def classify_exception(exc: Exception) -> SourceOutcome:
    """Map Python / HTTPX / SSL / DNS / parsing exceptions to granular outcomes."""
    if isinstance(exc, (httpx.TimeoutException, asyncio.TimeoutError, TimeoutError)):
        return SourceOutcome.TIMEOUT

    if isinstance(exc, (json.JSONDecodeError, ET.ParseError)):
        return SourceOutcome.PARSING_ERROR

    # Inspect exception chain for SSL or DNS root causes
    chain: list[BaseException] = []
    cur: Optional[BaseException] = exc
    while cur is not None and len(chain) < 6:
        chain.append(cur)
        cur = cur.__cause__ or cur.__context__

    for item in chain:
        if isinstance(item, ssl.SSLError) or "ssl" in type(item).__name__.lower():
            return SourceOutcome.SSL_ERROR
        if isinstance(item, socket.gaierror):
            return SourceOutcome.DNS_ERROR
        msg = str(item).lower()
        if "certificate" in msg or "tls" in msg or "ssl" in msg:
            return SourceOutcome.SSL_ERROR
        if any(m in msg for m in _DNS_ERROR_MARKERS):
            return SourceOutcome.DNS_ERROR

    if isinstance(exc, httpx.RequestError):
        return SourceOutcome.NETWORK_ERROR

    return SourceOutcome.UNKNOWN_ERROR


def parse_retry_after(header_value: Optional[str], max_wait_seconds: float = 4.0) -> Optional[float]:
    """Parse Retry-After header (seconds or HTTP-date), capped safely for interactive scans."""
    if not header_value:
        return None
    raw = header_value.strip()
    if raw.isdigit():
        seconds = float(raw)
        return min(seconds, max_wait_seconds) if seconds <= max_wait_seconds else None
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        delta = (dt - datetime.now(timezone.utc)).total_seconds()
        if delta <= 0:
            return 0.5
        return delta if delta <= max_wait_seconds else None
    except Exception:
        return None


def build_async_http_client(settings: Settings) -> httpx.AsyncClient:
    """Create shared HTTPX AsyncClient with tuned timeouts and connection pooling."""
    timeout = httpx.Timeout(
        connect=min(6.0, settings.request_timeout_seconds),
        read=settings.request_timeout_seconds,
        write=8.0,
        pool=5.0,
    )
    limits = httpx.Limits(
        max_connections=30,
        max_keepalive_connections=15,
        keepalive_expiry=30.0,
    )
    return httpx.AsyncClient(
        follow_redirects=True,
        timeout=timeout,
        limits=limits,
        verify=True,
    )


@dataclass
class HttpFetchResult:
    """Structured result of an HTTP call with Retry-After handling and sanitized diagnostics."""

    response: Optional[httpx.Response]
    outcome: Optional[SourceOutcome]  # None when 2xx OK (unless 202 captcha)
    diagnostics: SourceDiagnosticsSchema
    error_message: Optional[str] = None


async def fetch_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    source_id: str,
    provider_config_status: str = "public_endpoint",
    params: Optional[dict[str, Any]] = None,
    data: Optional[dict[str, Any]] = None,
    json_body: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    timeout: Optional[float] = None,
    max_retries: int = 1,
    rate_limiter: Any = None,
    rate_limit_host: Optional[str] = None,
) -> HttpFetchResult:
    """Perform an HTTP request with Retry-After / exponential backoff and sanitized diagnostics."""
    started = time.perf_counter()
    attempts = 0
    last_exc: Optional[Exception] = None
    last_resp: Optional[httpx.Response] = None

    while attempts <= max_retries:
        attempts += 1
        if rate_limiter is not None and rate_limit_host:
            await rate_limiter.acquire(rate_limit_host)

        try:
            resp = await client.request(
                method=method,
                url=url,
                params=params,
                data=data,
                json=json_body,
                headers=headers,
                timeout=timeout,
            )
            last_resp = resp

            # Handle 429 / 503 Retry-After with bounded backoff if retries remain
            if resp.status_code in (429, 503) and attempts <= max_retries:
                retry_header = resp.headers.get("Retry-After")
                wait_for = parse_retry_after(retry_header, max_wait_seconds=3.0)
                if wait_for is not None:
                    await asyncio.sleep(wait_for)
                    continue
                if retry_header is None:
                    backoff = (0.5 * (2 ** (attempts - 1))) + random.uniform(0.05, 0.25)
                    await asyncio.sleep(backoff)
                    continue

            duration_ms = int((time.perf_counter() - started) * 1000)
            ct = resp.headers.get("content-type")
            srv = resp.headers.get("server")
            ra = resp.headers.get("retry-after")

            if 200 <= resp.status_code < 300:
                if resp.status_code == 202 and has_captcha_challenge(resp.text):
                    msg = sanitize_message(f"HTTP 202 bot/CAPTCHA challenge returned by {source_id}")
                    return HttpFetchResult(
                        response=resp,
                        outcome=SourceOutcome.CAPTCHA_REQUIRED,
                        error_message=msg,
                        diagnostics=SourceDiagnosticsSchema(
                            source_id=source_id,
                            timestamp=datetime.now(timezone.utc).isoformat(),
                            duration_ms=duration_ms,
                            http_status_code=resp.status_code,
                            sanitized_error_message=msg,
                            response_content_type=ct,
                            server_header=srv,
                            retry_after=ra,
                            provider_config_status=provider_config_status,
                            attempts=attempts,
                        ),
                    )
                return HttpFetchResult(
                    response=resp,
                    outcome=None,
                    diagnostics=SourceDiagnosticsSchema(
                        source_id=source_id,
                        timestamp=datetime.now(timezone.utc).isoformat(),
                        duration_ms=duration_ms,
                        http_status_code=resp.status_code,
                        response_content_type=ct,
                        server_header=srv,
                        retry_after=ra,
                        provider_config_status=provider_config_status,
                        attempts=attempts,
                    ),
                )

            outcome = classify_http_status(resp.status_code, resp.text)
            msg = sanitize_message(f"HTTP {resp.status_code} ({outcome.value})")
            return HttpFetchResult(
                response=resp,
                outcome=outcome,
                error_message=msg,
                diagnostics=SourceDiagnosticsSchema(
                    source_id=source_id,
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    duration_ms=duration_ms,
                    http_status_code=resp.status_code,
                    sanitized_error_message=msg,
                    response_content_type=ct,
                    server_header=srv,
                    retry_after=ra,
                    provider_config_status=provider_config_status,
                    attempts=attempts,
                ),
            )
        except Exception as exc:
            last_exc = exc
            exc_outcome = classify_exception(exc)
            # Retry transient network/timeout errors once if retry budget remains
            if exc_outcome in (SourceOutcome.NETWORK_ERROR, SourceOutcome.TIMEOUT) and attempts <= max_retries:
                backoff = (0.4 * (2 ** (attempts - 1))) + random.uniform(0.05, 0.2)
                await asyncio.sleep(backoff)
                continue
            break

    duration_ms = int((time.perf_counter() - started) * 1000)
    outcome = classify_exception(last_exc) if last_exc else SourceOutcome.UNKNOWN_ERROR
    err_msg = sanitize_message(
        f"{type(last_exc).__name__}: {last_exc}" if last_exc else "Unknown HTTP error"
    )
    return HttpFetchResult(
        response=last_resp,
        outcome=outcome,
        error_message=err_msg,
        diagnostics=SourceDiagnosticsSchema(
            source_id=source_id,
            timestamp=datetime.now(timezone.utc).isoformat(),
            duration_ms=duration_ms,
            http_status_code=last_resp.status_code if last_resp is not None else None,
            exception_class=type(last_exc).__name__ if last_exc else None,
            sanitized_error_message=err_msg,
            response_content_type=last_resp.headers.get("content-type") if last_resp else None,
            server_header=last_resp.headers.get("server") if last_resp else None,
            retry_after=last_resp.headers.get("retry-after") if last_resp else None,
            provider_config_status=provider_config_status,
            attempts=attempts,
        ),
    )
