"""The proxy against fake DW nodes (aiohttp apps) - no Docker needed."""
import asyncio
import json
import time
from contextlib import asynccontextmanager

import aiohttp
from aiohttp import web

from proxy.app import create_app
from proxy.cache import MemoryBackend, ResponseCache
from proxy.config import ProxyConfig
from tests.helpers import run


class FakeNode:
    """A fake DW node. mode: ok | error (503) | slow (sleeps)."""

    def __init__(self, name: str, mode: str = "ok", delay_s: float = 2.0):
        self.name = name
        self.mode = mode
        self.delay_s = delay_s
        self.calls: list[tuple[str, str]] = []
        self.correlation_ids: list[str] = []
        self.forwarded_headers: list[dict] = []

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/health/ready", self.health)
        app.router.add_route("*", "/v1/{tail:.*}", self.handle)
        return app

    async def health(self, request):
        return web.json_response({"status": "ready"})

    async def handle(self, request):
        self.calls.append((request.method, request.path))
        self.correlation_ids.append(request.headers.get("X-Correlation-ID"))
        self.forwarded_headers.append(dict(request.headers))
        if self.mode == "slow":
            await asyncio.sleep(self.delay_s)
        if self.mode == "error":
            return web.json_response({"error": {"code": "FAULT_INJECTED", "message": "x", "correlationId": "c",
                                                "retryable": True}}, status=503)
        status = 201 if request.method == "POST" else 200
        return web.json_response({"node": self.name, "path": request.path}, status=status,
                                 headers={"X-DW-Node": self.name, "Connection": "keep-alive"})


async def _start(app: web.Application):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    host, port = runner.addresses[0][:2]
    return runner, f"http://{host}:{port}"


@asynccontextmanager
async def stack(nodes: list[FakeNode], **config_overrides):
    runners = []
    urls = []
    for node in nodes:
        runner, url = await _start(node.app())
        runners.append(runner)
        urls.append(url)
    settings = dict(upstreams=tuple(urls), cache_backend="memory", upstream_timeout_ms=300,
                    request_deadline_ms=2000, retry_base_delay_ms=1, retry_max_delay_ms=5,
                    health_interval_ms=0, cb_failure_threshold=3, cb_reset_timeout_ms=60_000)
    settings.update(config_overrides)
    config = ProxyConfig(**settings)
    proxy_runner, proxy_url = await _start(create_app(config, ResponseCache(MemoryBackend(), 30)))
    session = aiohttp.ClientSession()
    try:
        yield session, proxy_url
    finally:
        await session.close()
        await proxy_runner.cleanup()
        for runner in runners:
            await runner.cleanup()


async def get(session, url, **headers):
    async with session.get(url, headers=headers) as response:
        return response.status, dict(response.headers), await response.read()


NO_CACHE = {"Cache-Control": "no-cache"}


def test_round_robin_over_three_nodes():
    nodes = [FakeNode("a"), FakeNode("b"), FakeNode("c")]

    async def scenario():
        async with stack(nodes) as (session, proxy):
            seen = [(await get(session, f"{proxy}/v1/employees", **NO_CACHE))[1]["X-Upstream-Node"]
                    for _ in range(6)]
            assert seen == ["dw1", "dw2", "dw3", "dw1", "dw2", "dw3"]

    run(scenario())
    assert [len(n.calls) for n in nodes] == [2, 2, 2]


def test_cache_hit_and_invalidation_on_put():
    node = FakeNode("a")

    async def scenario():
        async with stack([node]) as (session, proxy):
            s1, h1, _ = await get(session, f"{proxy}/v1/employee?id=1")
            s2, h2, b2 = await get(session, f"{proxy}/v1/employee?id=1")
            assert (s1, h1["X-Cache"]) == (200, "MISS")
            assert (s2, h2["X-Cache"]) == (200, "HIT") and json.loads(b2)["node"] == "a"
            _, h3, _ = await get(session, f"{proxy}/v1/employee?id=1&format=xml")
            assert h3["X-Cache"] == "MISS"
            async with session.put(f"{proxy}/v1/employee", json={"id": 1}) as response:
                assert response.status == 200
            _, h4, _ = await get(session, f"{proxy}/v1/employee?id=1")
            assert h4["X-Cache"] == "MISS"
            _, h5, _ = await get(session, f"{proxy}/v1/employee?id=1", **NO_CACHE)
            assert h5["X-Cache"] == "BYPASS"

    run(scenario())
    assert node.calls.count(("GET", "/v1/employee")) == 4


def test_get_is_retried_on_another_node_and_breaker_opens():
    nodes = [FakeNode("a"), FakeNode("b", mode="error"), FakeNode("c")]

    async def scenario():
        async with stack(nodes) as (session, proxy):
            results = [await get(session, f"{proxy}/v1/employees", **NO_CACHE) for _ in range(9)]
            assert all(status == 200 for status, _, _ in results)
            async with session.get(f"{proxy}/_proxy/status") as response:
                status = await response.json()
            dw2 = next(u for u in status["upstreams"] if u["name"] == "dw2")
            assert dw2["circuit"] == "open" and dw2["failures"] == 3

    run(scenario())
    assert len(nodes[1].calls) == 3  # after 3 failures the breaker stops traffic to b


def test_post_is_not_retried():
    nodes = [FakeNode("a", mode="error"), FakeNode("b", mode="error")]

    async def scenario():
        async with stack(nodes) as (session, proxy):
            async with session.post(f"{proxy}/v1/updates/employees", json={"id": 1, "changes": {"salary": 1}},
                                    headers={"Idempotency-Key": "k"}) as response:
                assert response.status == 503
                assert response.headers["X-Upstream-Attempts"] == "1"

    run(scenario())
    assert len(nodes[0].calls) + len(nodes[1].calls) == 1


def test_slow_node_is_cut_by_timeout_and_request_succeeds_elsewhere():
    nodes = [FakeNode("slow", mode="slow", delay_s=2.0), FakeNode("fast")]

    async def scenario():
        async with stack(nodes) as (session, proxy):
            started = time.perf_counter()
            status, headers, _ = await get(session, f"{proxy}/v1/employees", **NO_CACHE)
            elapsed = time.perf_counter() - started
            assert status == 200 and headers["X-Upstream-Node"] == "dw2"
            assert headers["X-Upstream-Attempts"] == "2"
            assert elapsed < 1.0  # 300 ms timeout + retry, not 2 s

    run(scenario())


def test_slow_post_returns_504_with_unknown_outcome():
    nodes = [FakeNode("slow", mode="slow", delay_s=1.0)]

    async def scenario():
        async with stack(nodes) as (session, proxy):
            async with session.post(f"{proxy}/v1/updates/employees", json={}, headers={"Idempotency-Key": "k"}) as r:
                body = await r.json()
                assert r.status == 504
                assert body["error"]["code"] == "UPSTREAM_TIMEOUT" and body["error"]["retryable"] is True
                assert "Idempotency-Key" in body["error"]["message"]

    run(scenario())


def test_correlation_id_is_propagated_and_generated():
    node = FakeNode("a")

    async def scenario():
        async with stack([node]) as (session, proxy):
            _, headers, _ = await get(session, f"{proxy}/v1/employees", **{"X-Correlation-ID": "abc-123"})
            assert headers["X-Correlation-ID"] == "abc-123"
            _, headers, _ = await get(session, f"{proxy}/v1/employees", **NO_CACHE)
            assert len(headers["X-Correlation-ID"]) == 36

    run(scenario())
    assert node.correlation_ids[0] == "abc-123"
    forwarded = node.forwarded_headers[0]
    assert forwarded["Via"] == "1.1 pad-proxy" and "X-Forwarded-For" in forwarded


def test_no_healthy_upstream_gives_503_error_contract():
    nodes = [FakeNode("a", mode="error")]

    async def scenario():
        async with stack(nodes, cb_failure_threshold=1) as (session, proxy):
            await get(session, f"{proxy}/v1/employees", **NO_CACHE)  # opens the only breaker
            status, headers, body = await get(session, f"{proxy}/v1/employees", **NO_CACHE)
            error = json.loads(body)["error"]
            assert status == 503 and error["code"] == "NO_HEALTHY_UPSTREAM"
            assert error["correlationId"] == headers["X-Correlation-ID"]
            async with session.get(f"{proxy}/health/ready") as response:
                assert response.status == 200  # health checks are off in this test; node still marked healthy

    run(scenario())


def test_breaker_closes_after_node_recovers():
    node = FakeNode("a", mode="error")

    async def scenario():
        async with stack([node], cb_failure_threshold=1, cb_reset_timeout_ms=200) as (session, proxy):
            assert (await get(session, f"{proxy}/v1/employees", **NO_CACHE))[0] == 503
            assert (await get(session, f"{proxy}/v1/employees", **NO_CACHE))[0] == 503  # open: not sent
            node.mode = "ok"
            await asyncio.sleep(0.25)
            assert (await get(session, f"{proxy}/v1/employees", **NO_CACHE))[0] == 200  # half-open probe
            async with session.get(f"{proxy}/_proxy/status") as response:
                assert (await response.json())["upstreams"][0]["circuit"] == "closed"

    run(scenario())


def test_load_shedding_when_inflight_limit_reached():
    nodes = [FakeNode("slow", mode="slow", delay_s=0.2)]

    async def scenario():
        async with stack(nodes, max_inflight=2) as (session, proxy):
            results = await asyncio.gather(*[get(session, f"{proxy}/v1/employees", **NO_CACHE) for _ in range(6)])
            statuses = [status for status, _, _ in results]
            assert statuses.count(200) == 2 and statuses.count(503) == 4
            shed = [json.loads(body)["error"]["code"] for status, _, body in results if status == 503]
            assert set(shed) == {"OVERLOADED"}

    run(scenario())


def test_write_journal_records_where_the_write_went():
    node = FakeNode("a")

    async def scenario():
        async with stack([node]) as (session, proxy):
            async with session.put(f"{proxy}/v1/employee", json={"id": 1},
                                   headers={"X-Correlation-ID": "write-1"}) as response:
                assert response.status == 200
            async with session.get(f"{proxy}/_proxy/journal/write-1") as response:
                record = await response.json()
            assert record["node"] == "dw1" and record["status"] == 200 and record["method"] == "PUT"

    run(scenario())


def test_unknown_paths_are_not_forwarded():
    node = FakeNode("a")

    async def scenario():
        async with stack([node]) as (session, proxy):
            async with session.post(f"{proxy}/admin/fault", json={"delayMs": 5000}) as response:
                assert response.status == 404

    run(scenario())
    assert node.calls == []
