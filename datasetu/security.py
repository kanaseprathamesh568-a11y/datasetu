"""Security headers, rate limits, body limits and safe fetching of public files."""

from __future__ import annotations

import time
from collections import defaultdict
from typing import Callable, Dict, List, Tuple
from urllib.parse import urljoin, urlsplit

import httpx
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Injects strict HTTP security headers and masks server signatures."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        response: Response = await call_next(request)

        # Defense-in-depth headers
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"

        # Everything the page needs is served from here. The map library starts its
        # worker from a blob. Swagger UI at /docs loads its own files from a CDN.
        docs = request.url.path == "/docs"
        cdn = " https://cdn.jsdelivr.net" if docs else ""
        inline = " 'unsafe-inline'" if docs else ""
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; script-src 'self'{inline}{cdn}; style-src 'self' 'unsafe-inline'{cdn}; "
            f"img-src 'self' data: blob:{' https://fastapi.tiangolo.com' if docs else ''}; font-src 'self'; connect-src 'self'; "
            "worker-src 'self' blob:; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
        )

        return response


class HeadRequestMiddleware(BaseHTTPMiddleware):
    """Converts incoming HEAD probes into internal GET requests, returning verified headers with zero body."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        if request.method == "HEAD":
            request.scope["method"] = "GET"
            try:
                response = await call_next(request)
            finally:
                request.scope["method"] = "HEAD"
            return Response(
                status_code=response.status_code,
                headers=dict(response.headers),
                media_type=response.media_type,
            )
        return await call_next(request)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """In-memory sliding-window rate limiter per client IP.

    Allows 300 requests per 60-second window per IP.
    """

    def __init__(self, app, max_requests: int = 300, window_seconds: int = 60):
        super().__init__(app)
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        # Map IP -> list of request timestamps
        self.request_history: Dict[str, List[float]] = defaultdict(list)
        self._last_cleanup = time.time()

    def _cleanup_old_entries(self, now: float) -> None:
        """Periodic memory garbage collection for stale IPs."""
        if now - self._last_cleanup < 30.0:
            return
        self._last_cleanup = now
        cutoff = now - self.window_seconds
        stale_ips = []
        for ip, timestamps in self.request_history.items():
            valid_ts = [t for t in timestamps if t > cutoff]
            if not valid_ts:
                stale_ips.append(ip)
            else:
                self.request_history[ip] = valid_ts
        for ip in stale_ips:
            del self.request_history[ip]

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        now = time.time()
        self._cleanup_old_entries(now)

        # Identify client (supports x-forwarded-for if behind reverse proxy)
        client_ip = request.headers.get("x-forwarded-for")
        if client_ip:
            client_ip = client_ip.split(",")[0].strip()
        else:
            client_ip = request.client.host if request.client else "127.0.0.1"

        timestamps = self.request_history[client_ip]
        cutoff = now - self.window_seconds

        # Prune timestamps older than window
        timestamps = [t for t in timestamps if t > cutoff]
        self.request_history[client_ip] = timestamps

        remaining = max(0, self.max_requests - len(timestamps))

        if len(timestamps) >= self.max_requests:
            retry_after = int(self.window_seconds - (now - timestamps[0])) if timestamps else 1
            return JSONResponse(
                status_code=429,
                content={
                    "error": "Too Many Requests",
                    "detail": "Rate limit exceeded. DataSetu Engine operates under DoS protection.",
                    "retry_after_seconds": max(1, retry_after),
                },
                headers={
                    "Retry-After": str(max(1, retry_after)),
                    "X-RateLimit-Limit": str(self.max_requests),
                    "X-RateLimit-Remaining": "0",
                },
            )

        # Record this request
        timestamps.append(now)

        response: Response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(self.max_requests)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response


class RequestSizeLimitMiddleware(BaseHTTPMiddleware):
    """Enforces maximum payload size limit (default 10MB) to mitigate memory exhaustion."""

    def __init__(self, app, max_bytes: int = 10 * 1024 * 1024):
        super().__init__(app)
        self.max_bytes = max_bytes

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                length = int(content_length)
                if length > self.max_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={
                            "error": "Payload Too Large",
                            "detail": f"Request body exceeds maximum allowed size of {self.max_bytes // (1024 * 1024)}MB.",
                        },
                    )
            except ValueError:
                pass

        return await call_next(request)


class FetchRefused(ValueError):
    """The address isn't one this service will fetch."""


ALLOWED_HOSTS = ("gov.in", "nic.in", "raw.githubusercontent.com")


def _check_address(url: str) -> None:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or parts.port not in (None, 443) or parts.username:
        raise FetchRefused("Use a plain https:// link.")
    if not any(host == h or host.endswith("." + h) for h in ALLOWED_HOSTS):
        raise FetchRefused("Links must be on a .gov.in or .nic.in site, or raw.githubusercontent.com. "
                           "For anything else, download the file and upload it.")


def fetch_public_file(url: str, max_bytes: int = 4 * 1024 * 1024) -> Tuple[bytes, str]:
    """Download a file from an allowed host. Each redirect is checked too."""
    with httpx.Client(timeout=15.0, follow_redirects=False) as client:
        for _ in range(4):
            _check_address(url)
            with client.stream("GET", url) as resp:
                if resp.is_redirect:
                    url = urljoin(url, resp.headers.get("location", ""))
                    continue
                if resp.status_code != 200:
                    raise ValueError(f"The site answered with an error ({resp.status_code}).")
                body = bytearray()
                for chunk in resp.iter_bytes():
                    body += chunk
                    if len(body) > max_bytes:
                        raise ValueError(f"The file is larger than {max_bytes // (1024 * 1024)} MB.")
                return bytes(body), resp.headers.get("content-type", "")
    raise ValueError("The link redirects too many times.")
