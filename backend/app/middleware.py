"""Edge protection: per-IP rate limiting and baseline security headers (PRD NFR-005/007).

The in-process limiter protects a single instance. Behind several replicas or a CDN, enforce the
same limits at the reverse proxy (see deploy/nginx.conf) because counters are not shared.
"""
from __future__ import annotations

import logging
import time
from collections import defaultdict, deque

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from app.config import get_settings


log = logging.getLogger(__name__)
_warned_proxy = False


def client_ip(request: Request) -> str:
    global _warned_proxy
    fwd = request.headers.get("x-forwarded-for")
    if get_settings().trust_proxy_headers:
        if fwd:
            return fwd.split(",")[-1].strip()  # the entry our proxy added; earlier ones come from the visitor
    elif fwd and not _warned_proxy:
        _warned_proxy = True
        log.warning("X-Forwarded-For seen but TRUST_PROXY_HEADERS is off: all visitors share the proxy's rate limit")
    return request.client.host if request.client else "unknown"


class RateLimitMiddleware(BaseHTTPMiddleware):
    WINDOW_S = 60.0

    def __init__(self, app) -> None:
        super().__init__(app)
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._last_gc = time.monotonic()

    def _allow(self, key: tuple[str, str], limit: int, now: float) -> tuple[bool, int]:
        q = self._hits[key]
        while q and now - q[0] > self.WINDOW_S:
            q.popleft()
        if len(q) >= limit:
            return False, max(1, int(self.WINDOW_S - (now - q[0])) + 1)
        q.append(now)
        return True, 0

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if request.method == "OPTIONS" or path in ("/health", "/ready") or not path.startswith("/api/"):
            return await call_next(request)
        s = get_settings()
        now = time.monotonic()
        if now - self._last_gc > 300:  # drop idle clients so memory stays bounded
            self._hits = defaultdict(deque, {k: v for k, v in self._hits.items() if v and now - v[-1] < self.WINDOW_S})
            self._last_gc = now
        ip = client_ip(request)
        buckets = [("all", s.rate_limit_per_minute)]
        if path.startswith("/api/v1/search"):
            buckets.append(("search", s.search_rate_limit_per_minute))
        for name, limit in buckets:
            ok, retry = self._allow((ip, name), limit, now)
            if not ok:
                return JSONResponse({"detail": "Too many requests. Please slow down."}, status_code=429,
                                    headers={"Retry-After": str(retry)})
        return await call_next(request)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("X-Frame-Options", "DENY")
        if request.url.path.startswith("/api/") and request.method == "GET":
            # Positions refresh at most every few seconds; a short shared cache absorbs traffic spikes.
            response.headers.setdefault("Cache-Control", "public, max-age=5")
        return response
