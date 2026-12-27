"""In-process sliding-window rate limiting for the public auth endpoints.

State lives in this process: the API runs as a single Uvicorn worker, so no shared
store is needed. If it is ever scaled to several workers, move the counters to Redis.
"""
import ipaddress
import time
from collections import deque

from fastapi import HTTPException, Request, status


class SlidingWindowLimiter:
    def __init__(self, clock=time.monotonic, max_keys: int = 50_000):
        self._clock = clock
        self._max_keys = max_keys
        self._hits: dict[str, tuple[int, deque]] = {}

    def _prune(self, now: float) -> None:
        stale = [k for k, (window, hits) in self._hits.items() if not hits or hits[-1] <= now - window]
        for key in stale:
            del self._hits[key]
        # Still full of live keys: drop the oldest so memory stays bounded.
        while len(self._hits) >= self._max_keys:
            del self._hits[next(iter(self._hits))]

    def hit(self, key: str, limit: int, window_seconds: int) -> None:
        """Record one attempt; raise 429 when the key used up its window."""
        now = self._clock()
        if key not in self._hits and len(self._hits) >= self._max_keys:
            self._prune(now)
        _, hits = self._hits.setdefault(key, (window_seconds, deque()))
        while hits and hits[0] <= now - window_seconds:
            hits.popleft()
        if len(hits) >= limit:
            retry_after = max(1, int(hits[0] + window_seconds - now) + 1)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many attempts. Please try again later.",
                headers={"Retry-After": str(retry_after)},
            )
        hits.append(now)

    def reset(self, key: str) -> None:
        self._hits.pop(key, None)

    def clear(self) -> None:
        self._hits.clear()


auth_limiter = SlidingWindowLimiter()


def client_ip(request: Request) -> str:
    """Address of the caller, for rate limiting.

    Nginx overwrites X-Real-IP with the real peer address. The header is believed only
    when the direct peer is on a private network (i.e. it is the reverse proxy), so a
    client connecting straight from the internet cannot pick its own address.
    """
    peer = request.client.host if request.client else "unknown"
    try:
        trusted_peer = ipaddress.ip_address(peer).is_private
    except ValueError:
        trusted_peer = False
    if trusted_peer:
        forwarded = request.headers.get("x-real-ip", "").strip()
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            pass
    return peer
