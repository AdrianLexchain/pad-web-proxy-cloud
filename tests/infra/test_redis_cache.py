"""RedisBackend against a real Redis. Runs when PAD_TEST_REDIS_URL is set."""
import os
import uuid

import pytest

from proxy.cache import RedisBackend, ResponseCache
from tests.helpers import run

URL = os.environ.get("PAD_TEST_REDIS_URL")
pytestmark = pytest.mark.skipif(not URL, reason="PAD_TEST_REDIS_URL is not set")


def test_store_hit_invalidate_and_ttl():
    async def scenario():
        backend = RedisBackend(URL)
        try:
            cache = ResponseCache(backend, ttl_s=5)
            path = f"/v1/employee-{uuid.uuid4()}"
            key, entry = await cache.lookup(path, [("id", "1")], "json")
            assert entry is None
            await cache.store(key, 200, "application/json", b'{"id":1}')
            assert (await cache.lookup(path, [("id", "1")], "json"))[1] == (200, "application/json", b'{"id":1}')
            assert 0 < await backend._client.ttl(key) <= 5
            await cache.invalidate("cid")
            assert (await cache.lookup(path, [("id", "1")], "json"))[1] is None
            assert await backend.ping()
        finally:
            await backend.close()

    run(scenario())
