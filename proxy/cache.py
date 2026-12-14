"""Response cache for GET requests (cache-aside) with TTL and invalidation.

Invalidation uses a generation counter: every cache key contains the current
generation; a successful PUT/POST increments it, so all older entries become
unreachable at once and expire through their TTL. This also closes the race
"a read stores an old response after a concurrent write": that response is
stored under the old generation and is never read again.
"""
import logging
import time

from common.jsonlog import log_event

log = logging.getLogger("proxy.cache")

NAMESPACE = "pad:cache:v1"
GENERATION_KEY = "pad:cache:v1:generation"
CACHEABLE_PATHS = frozenset({"/v1/employees", "/v1/employee"})


def encode_entry(status: int, content_type: str, body: bytes) -> bytes:
    return f"{status}\n{content_type}\n".encode() + body


def decode_entry(raw: bytes) -> tuple[int, str, bytes]:
    status, ctype, body = raw.split(b"\n", 2)
    return int(status), ctype.decode(), body


class MemoryBackend:
    """Process-local backend (tests and runs without Redis). Not shared between proxies."""

    name = "memory"

    def __init__(self, clock=time.monotonic):
        self._data: dict[str, tuple[float, bytes]] = {}
        self._clock = clock

    async def get(self, key: str) -> bytes | None:
        item = self._data.get(key)
        if item is None:
            return None
        expires, value = item
        if expires and self._clock() >= expires:
            del self._data[key]
            return None
        return value

    async def set(self, key: str, value: bytes, ttl_s: int | None = None) -> None:
        if len(self._data) > 10_000:  # crude bound for the demo backend
            self._data.clear()
        self._data[key] = (self._clock() + ttl_s if ttl_s else 0.0, value)

    async def incr(self, key: str) -> int:
        current = int((await self.get(key)) or 0) + 1
        await self.set(key, str(current).encode())
        return current

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        pass


class RedisBackend:
    name = "redis"

    def __init__(self, url: str, timeout_s: float = 0.2):
        import redis.asyncio as redis

        self._client = redis.from_url(url, socket_timeout=timeout_s, socket_connect_timeout=timeout_s)

    async def get(self, key):
        return await self._client.get(key)

    async def set(self, key, value, ttl_s=None):
        await self._client.set(key, value, ex=ttl_s)

    async def incr(self, key):
        return int(await self._client.incr(key))

    async def ping(self):
        try:
            return bool(await self._client.ping())
        except Exception:
            return False

    async def close(self):
        await self._client.aclose()


class ResponseCache:
    """Fail-open wrapper: if the backend fails, requests go to the DW nodes."""

    def __init__(self, backend, ttl_s: int):
        self.backend = backend
        self.ttl_s = ttl_s
        self.hits = 0
        self.misses = 0
        self.errors = 0

    @staticmethod
    def is_cacheable(method: str, path: str) -> bool:
        return method == "GET" and path in CACHEABLE_PATHS

    async def lookup(self, path: str, query: list[tuple[str, str]], fmt: str, read: bool = True):
        """Return (key, entry). key is None when the cache is unusable right now."""
        try:
            generation = int((await self.backend.get(GENERATION_KEY)) or 0)
            canonical = "&".join(f"{k}={v}" for k, v in sorted(query) if k != "format")
            key = f"{NAMESPACE}:g{generation}:{fmt}:{path}?{canonical}"
            raw = await self.backend.get(key) if read else None
        except Exception as exc:
            self.errors += 1
            log_event(log, "cache_lookup_failed", logging.WARNING, error=type(exc).__name__)
            return None, None
        if raw is None:
            self.misses += 1
            return key, None
        self.hits += 1
        return key, decode_entry(raw)

    async def store(self, key: str, status: int, content_type: str, body: bytes) -> None:
        try:
            await self.backend.set(key, encode_entry(status, content_type, body), self.ttl_s)
        except Exception as exc:
            self.errors += 1
            log_event(log, "cache_store_failed", logging.WARNING, error=type(exc).__name__)

    async def invalidate(self, correlation_id: str) -> None:
        try:
            generation = await self.backend.incr(GENERATION_KEY)
            log_event(log, "cache_invalidated", correlationId=correlation_id, generation=generation)
        except Exception as exc:
            # Known limit: until the TTL expires, readers may see the old data.
            self.errors += 1
            log_event(log, "cache_invalidation_failed", logging.ERROR, correlationId=correlation_id,
                      error=type(exc).__name__, staleForAtMostS=self.ttl_s)

    def stats(self) -> dict:
        return {"backend": self.backend.name, "ttlSeconds": self.ttl_s, "hits": self.hits,
                "misses": self.misses, "errors": self.errors}


class NullCache(ResponseCache):
    """CACHE_BACKEND=none: every request goes to a DW node."""

    def __init__(self):
        super().__init__(MemoryBackend(), 0)
        self.backend.name = "none"

    @staticmethod
    def is_cacheable(method, path):
        return False

    async def invalidate(self, correlation_id):
        pass
