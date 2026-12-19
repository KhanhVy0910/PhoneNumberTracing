"""Security utilities: SSRF validation, URL safety checks, and async rate limiting."""

from __future__ import annotations

import asyncio
import ipaddress
import random
import socket
import time
from typing import Optional
from urllib.parse import urlparse

_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "169.254.169.254",
}


def is_safe_ip(ip_str: str) -> bool:
    """Return True only if the IP address is globally routable (not private/loopback/etc.)."""
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return False
    return ip_obj.is_global


def is_safe_public_url(url: str, resolve_dns: bool = False) -> tuple[bool, str]:
    """Validate an external URL against SSRF risks.

    Returns (is_safe, reason).
    """
    raw = (url or "").strip()
    if not raw:
        return False, "Empty URL"

    try:
        parsed = urlparse(raw)
    except ValueError:
        return False, "Malformed URL"

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        return False, f"Unsupported scheme: {scheme or 'none'}"

    if parsed.username or parsed.password:
        return False, "Embedded credentials are not allowed"

    host = (parsed.hostname or "").lower().strip(".")
    if not host:
        return False, "Missing hostname"

    if host in _BLOCKED_HOSTNAMES or host.endswith((".local", ".internal", ".localhost")):
        return False, f"Blocked local/internal host: {host}"

    # Check if host is a literal IP address
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not is_safe_ip(host):
            return False, f"Non-public IP address blocked: {host}"
        return True, "ok"

    if "." not in host:
        return False, f"Single-label hostname blocked: {host}"

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == "https" else 80))
            for info in infos:
                addr = info[4][0]
                if not is_safe_ip(addr):
                    return False, f"Hostname resolves to non-public IP: {addr}"
        except socket.gaierror:
            return False, f"DNS resolution failed for host: {host}"

    return True, "ok"


class HostRateLimiter:
    """Per-host async rate limiter with optional per-domain overrides and human-paced jitter."""

    def __init__(
        self,
        min_interval_seconds: float = 0.35,
        per_host_intervals: Optional[dict[str, float]] = None,
        jitter_seconds: float = 0.0,
    ) -> None:
        self._min_interval = max(0.0, min_interval_seconds)
        self._per_host = {
            k.lower().strip().lstrip("www."): max(0.0, v)
            for k, v in (per_host_intervals or {}).items()
        }
        self._jitter = max(0.0, jitter_seconds)
        self._last_request: dict[str, float] = {}
        self._lock = asyncio.Lock()

    def get_interval(self, host: str) -> float:
        normalized = host.lower().strip().lstrip("www.")
        if normalized in self._per_host:
            return self._per_host[normalized]
        return self._min_interval

    def has_override(self, host: str) -> bool:
        normalized = host.lower().strip().lstrip("www.")
        return normalized in self._per_host

    async def acquire(self, host: str) -> None:
        """Wait if needed so requests to the same host are spaced out."""
        normalized = host.lower().strip().lstrip("www.")
        base_interval = self.get_interval(normalized)
        if base_interval <= 0:
            return

        extra = random.uniform(0.0, self._jitter) if (self._jitter > 0 and normalized in self._per_host) else 0.0
        target_interval = base_interval + extra

        async with self._lock:
            now = time.monotonic()
            prev = self._last_request.get(normalized, 0.0)
            wait_for = target_interval - (now - prev)
            if wait_for > 0:
                await asyncio.sleep(wait_for)
            self._last_request[normalized] = time.monotonic()
