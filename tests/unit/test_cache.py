from proxy.cache import GENERATION_KEY, MemoryBackend, ResponseCache, decode_entry, encode_entry
from tests.helpers import run


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class BrokenBackend(MemoryBackend):
    name = "broken"

    async def get(self, key):
        raise ConnectionError("redis down")

    async def set(self, key, value, ttl_s=None):
        raise ConnectionError("redis down")

    async def incr(self, key):
        raise ConnectionError("redis down")


def test_entry_round_trip():
    raw = encode_entry(200, "application/json; charset=utf-8", b'{"a":\n1}')
    assert decode_entry(raw) == (200, "application/json; charset=utf-8", b'{"a":\n1}')


def test_hit_after_store_and_key_ignores_query_order():
    async def scenario():
        cache = ResponseCache(MemoryBackend(), ttl_s=30)
        key, entry = await cache.lookup("/v1/employees", [("offset", "0"), ("limit", "5")], "json")
        assert entry is None
        await cache.store(key, 200, "application/json", b"[]")
        key2, entry = await cache.lookup("/v1/employees", [("limit", "5"), ("offset", "0")], "json")
        assert key2 == key and entry == (200, "application/json", b"[]")
        _, other = await cache.lookup("/v1/employees", [("limit", "5"), ("offset", "0")], "xml")
        assert other is None  # JSON and XML are cached separately
        assert (cache.hits, cache.misses) == (1, 2)

    run(scenario())


def test_ttl_expiry():
    async def scenario():
        clock = Clock()
        cache = ResponseCache(MemoryBackend(clock=clock), ttl_s=10)
        key, _ = await cache.lookup("/v1/employee", [("id", "1")], "json")
        await cache.store(key, 200, "application/json", b"{}")
        clock.now = 9.9
        assert (await cache.lookup("/v1/employee", [("id", "1")], "json"))[1] is not None
        clock.now = 10.0
        assert (await cache.lookup("/v1/employee", [("id", "1")], "json"))[1] is None

    run(scenario())


def test_invalidation_bumps_generation():
    async def scenario():
        backend = MemoryBackend()
        cache = ResponseCache(backend, ttl_s=30)
        key, _ = await cache.lookup("/v1/employee", [("id", "1")], "json")
        await cache.store(key, 200, "application/json", b"old")
        await cache.invalidate("cid")
        assert await backend.get(GENERATION_KEY) == b"1"
        new_key, entry = await cache.lookup("/v1/employee", [("id", "1")], "json")
        assert entry is None and new_key != key

    run(scenario())


def test_cache_fails_open():
    async def scenario():
        cache = ResponseCache(BrokenBackend(), ttl_s=30)
        assert await cache.lookup("/v1/employees", [], "json") == (None, None)
        await cache.store("k", 200, "application/json", b"{}")  # no exception
        await cache.invalidate("cid")  # no exception
        assert cache.errors == 3

    run(scenario())


def test_only_employee_reads_are_cacheable():
    assert ResponseCache.is_cacheable("GET", "/v1/employees")
    assert ResponseCache.is_cacheable("GET", "/v1/employee")
    assert not ResponseCache.is_cacheable("GET", "/v1/updates/employees")
    assert not ResponseCache.is_cacheable("PUT", "/v1/employee")
