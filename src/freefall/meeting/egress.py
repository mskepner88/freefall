"""Strict origin egress guard for meeting mode HTTP clients.

Every request made through `guarded_client` or `async_guarded_client` is checked
before any socket opens: only explicitly allowed `(scheme, host, port)` origins
and literal loopback addresses (`127.0.0.0/8`, `::1`) are permitted.
Redirects and system proxies are disabled so traffic cannot be bounced elsewhere.
"""

from __future__ import annotations

import ipaddress
from typing import Iterable

import httpx


class EgressRefused(RuntimeError):
    """Raised before opening a socket when a request targets a disallowed origin."""


def is_literal_loopback(host: str | None) -> bool:
    """True only for literal loopback IPs (127.0.0.0/8, ::1, ::ffff:127.x.x.x).

    Hostnames such as `localhost` return False so /etc/hosts cannot redirect traffic.
    """
    if not host:
        return False
    raw = host.strip("[]")
    try:
        ip = ipaddress.ip_address(raw)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def normalize_origin(url: str) -> tuple[str, str, int]:
    """Parse an http(s) URL into `(scheme, host, port)` without credentials."""
    try:
        parsed = httpx.URL(url)
    except Exception as exc:
        raise ValueError(f"invalid origin URL {url!r}") from exc
    scheme = (parsed.scheme or "").lower()
    host = (parsed.host or "").strip("[]").lower()
    if scheme not in ("http", "https") or not host:
        raise ValueError(f"origin URL must be http:// or https:// with a host, got {url!r}")
    if parsed.userinfo:
        raise ValueError("origin URL must not contain credentials")
    port = parsed.port
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)


def _check_request(request: httpx.Request, allowed: frozenset[tuple[str, str, int]]) -> None:
    url = request.url
    scheme = (url.scheme or "").lower()
    host = (url.host or "").strip("[]").lower()
    if scheme not in ("http", "https") or not host:
        raise EgressRefused(f"egress refused: unsupported URL {url!r}")
    if url.userinfo:
        raise EgressRefused("egress refused: URL must not contain credentials")
    port = url.port if url.port is not None else (443 if scheme == "https" else 80)
    origin = (scheme, host, port)
    if origin in allowed or is_literal_loopback(host):
        return
    raise EgressRefused(f"egress refused to {scheme}://{host}:{port} (not in allowed origins)")


def _build_allowed(allowed_origins: Iterable[str]) -> frozenset[tuple[str, str, int]]:
    return frozenset(normalize_origin(u) for u in allowed_origins if u and u.strip())


class GuardedTransport(httpx.BaseTransport):
    """Sync httpx transport that enforces an exact origin allowlist before dialing."""

    def __init__(self, allowed_origins: Iterable[str], inner: httpx.BaseTransport | None = None):
        self.allowed = _build_allowed(allowed_origins)
        self._inner = inner or httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        _check_request(request, self.allowed)
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


class AsyncGuardedTransport(httpx.AsyncBaseTransport):
    """Async httpx transport that enforces an exact origin allowlist before dialing."""

    def __init__(self, allowed_origins: Iterable[str], inner: httpx.AsyncBaseTransport | None = None):
        self.allowed = _build_allowed(allowed_origins)
        self._inner = inner or httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        _check_request(request, self.allowed)
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        await self._inner.aclose()


def guarded_client(
    allowed_origins: Iterable[str] = (),
    *,
    timeout: float | httpx.Timeout = 60.0,
) -> httpx.Client:
    """Return a sync httpx.Client restricted to `allowed_origins` plus literal loopback."""
    return httpx.Client(
        transport=GuardedTransport(allowed_origins),
        trust_env=False,
        follow_redirects=False,
        timeout=timeout,
    )


def async_guarded_client(
    allowed_origins: Iterable[str] = (),
    *,
    timeout: float | httpx.Timeout = 60.0,
) -> httpx.AsyncClient:
    """Return an async httpx.AsyncClient restricted to `allowed_origins` plus literal loopback."""
    return httpx.AsyncClient(
        transport=AsyncGuardedTransport(allowed_origins),
        trust_env=False,
        follow_redirects=False,
        timeout=timeout,
    )
