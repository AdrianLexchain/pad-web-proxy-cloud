"""aiohttp application of the reverse proxy.

Request path:  client -> [correlation ID] -> [cache lookup (GET)] -> [load
shedding] -> [round-robin pick + circuit breaker] -> DW node (pooled
keep-alive connection, per-attempt timeout) -> [retry for GET] ->
[cache store / invalidation] -> client.
"""
import asyncio
import json
import logging
import time
from dataclasses import dataclass

import aiohttp
from aiohttp import web

from common.correlation import HEADER as CORRELATION_HEADER
from common.correlation import ensure_correlation_id
from common.errors import error_body
from common.jsonlog import log_event
from common.serialization import JSON, NotAcceptable, content_type, dumps, negotiate_format
from proxy.balancer import RoundRobinBalancer, Upstream
from proxy.cache import MemoryBackend, NullCache, RedisBackend, ResponseCache
from proxy.circuit_breaker import CircuitBreaker
from proxy.config import ProxyConfig
from proxy.retry import IDEMPOTENT_METHODS, RETRYABLE_STATUS, backoff_delay

log = logging.getLogger("proxy")

HOP_BY_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer",
    "trailers", "transfer-encoding", "upgrade",
})
DROP_REQUEST = HOP_BY_HOP | {"host", "content-length"}
DROP_RESPONSE = HOP_BY_HOP | {"content-length", "date", "server"}
MAX_BODY_BYTES = 1_000_000

CONFIG = web.AppKey("config", ProxyConfig)
STATE = web.AppKey("state", object)


@dataclass
class UpstreamResult:
    status: int
    headers: dict
    body: bytes
    node: str | None
    attempts: int


class ProxyState:
    def __init__(self, config: ProxyConfig, cache: ResponseCache):
        self.config = config
        self.cache = cache
        self.balancer = RoundRobinBalancer([
            Upstream(name=f"dw{i + 1}", url=url,
                     breaker=CircuitBreaker(config.cb_failure_threshold, config.cb_reset_timeout_ms / 1000))
            for i, url in enumerate(config.upstreams)
        ])
        self.session: aiohttp.ClientSession | None = None
        self.inflight = 0
        self.shed = 0
        self.health_task: asyncio.Task | None = None


def _error(status: int, code: str, message: str, cid: str, fmt: str, retryable: bool = False,
           headers: dict | None = None) -> web.Response:
    body = dumps(error_body(code, message, cid, retryable), fmt, root="error")
    all_headers = {"Content-Type": content_type(fmt), CORRELATION_HEADER: cid, **(headers or {})}
    return web.Response(status=status, body=body, headers=all_headers)


def _json(data: dict, status: int = 200) -> web.Response:
    return web.Response(status=status, body=json.dumps(data).encode(), content_type="application/json")


async def forward(state: ProxyState, method: str, path_qs: str, headers: dict, body: bytes,
                  cid: str) -> UpstreamResult:
    """Send the request to a DW node; retry only idempotent methods, each time on another node."""
    config = state.config
    loop = asyncio.get_running_loop()
    deadline = loop.time() + config.request_deadline_ms / 1000
    max_attempts = config.retry_max_attempts if method in IDEMPOTENT_METHODS else 1
    tried: set[str] = set()
    last: UpstreamResult | None = None
    timed_out = False
    attempt = 0

    while attempt < max_attempts:
        remaining = deadline - loop.time()
        if remaining <= 0:
            timed_out = True
            break
        node = state.balancer.pick(frozenset(tried)) or state.balancer.pick()
        if node is None:
            break
        attempt += 1
        tried.add(node.name)
        node.requests += 1
        verdict = None
        try:
            timeout = aiohttp.ClientTimeout(total=min(config.upstream_timeout_ms / 1000, remaining))
            async with state.session.request(method, node.url + path_qs, headers=headers, data=body or None,
                                             timeout=timeout, allow_redirects=False) as response:
                payload = await response.read()
                result = UpstreamResult(response.status, dict(response.headers), payload, node.name, attempt)
            if response.status in RETRYABLE_STATUS:
                verdict = "failure"
                node.last_error = f"HTTP {response.status}"
                last = result
            else:
                verdict = "success"
                return result
        except TimeoutError:
            verdict = "failure"
            timed_out = True
            node.last_error = "timeout"
        except aiohttp.ClientError as exc:
            verdict = "failure"
            node.last_error = type(exc).__name__
        finally:
            if verdict == "success":
                node.breaker.record_success()
            elif verdict == "failure":
                node.failures += 1
                node.breaker.record_failure()
            else:  # cancelled before a verdict: free the half-open probe slot
                node.breaker.release()

        log_event(log, "upstream_attempt_failed", logging.WARNING, correlationId=cid, node=node.name,
                  attempt=attempt, maxAttempts=max_attempts, error=node.last_error, circuit=node.breaker.state)
        if attempt < max_attempts:
            delay = backoff_delay(attempt, config.retry_base_delay_ms / 1000, config.retry_max_delay_ms / 1000)
            if loop.time() + delay >= deadline:
                timed_out = True
                break
            await asyncio.sleep(delay)

    if last is not None:
        return last  # the last 5xx from a node, passed through unchanged
    if attempt == 0:
        status, code, msg = 503, "NO_HEALTHY_UPSTREAM", "no DW node is available"
    elif timed_out:
        status, code, msg = 504, "UPSTREAM_TIMEOUT", "the DW node did not answer before the deadline"
    else:
        status, code, msg = 502, "BAD_GATEWAY", "the DW node connection failed"
    if method not in IDEMPOTENT_METHODS and attempt > 0:
        msg += "; the outcome is unknown, repeat the request with the same Idempotency-Key"
    body = json.dumps(error_body(code, msg, cid, retryable=True)).encode()
    return UpstreamResult(status, {"Content-Type": content_type(JSON), "Retry-After": "1"}, body, None, attempt)


async def handle_proxy(request: web.Request) -> web.Response:
    state: ProxyState = request.app[STATE]
    started = time.perf_counter()
    cid = ensure_correlation_id(request.headers.get(CORRELATION_HEADER))
    method = request.method
    path = request.path.rstrip("/") or "/"
    try:
        fmt = negotiate_format(request.query.get("format"), request.headers.get("Accept"))
    except NotAcceptable:
        fmt = None  # forwarded as is: the DW node answers 406 with the error contract

    if request.content_length and request.content_length > MAX_BODY_BYTES:
        return _error(413, "PAYLOAD_TOO_LARGE", "body too large", cid, fmt or JSON)
    body = await request.read()

    cache_state = "-"
    cache_key = None
    cacheable = fmt is not None and state.cache.is_cacheable(method, path)
    if cacheable:
        bypass = "no-cache" in request.headers.get("Cache-Control", "").lower()
        cache_key, entry = await state.cache.lookup(path, list(request.query.items()), fmt, read=not bypass)
        cache_state = "BYPASS" if bypass else ("ERROR" if cache_key is None else "MISS")
        if entry is not None:
            status, ctype, payload = entry
            _log_request(cid, method, path, status, started, cache="HIT")
            return web.Response(status=status, body=payload, headers={
                "Content-Type": ctype, CORRELATION_HEADER: cid, "X-Cache": "HIT", "Vary": "Accept"})

    if state.inflight >= state.config.max_inflight:
        state.shed += 1
        _log_request(cid, method, path, 503, started, cache=cache_state, result="shed")
        return _error(503, "OVERLOADED", "the proxy is at its concurrency limit", cid, fmt or JSON,
                      retryable=True, headers={"Retry-After": "1"})

    headers = {k: v for k, v in request.headers.items() if k.lower() not in DROP_REQUEST}
    headers[CORRELATION_HEADER] = cid
    headers["X-Forwarded-For"] = request.remote or ""
    headers["X-Forwarded-Proto"] = request.scheme
    headers["X-Forwarded-Host"] = request.host
    headers["Via"] = "1.1 pad-proxy"

    state.inflight += 1
    try:
        result = await forward(state, method, request.path_qs, headers, body, cid)
    finally:
        state.inflight -= 1

    if cacheable and cache_key and result.status == 200:
        await state.cache.store(cache_key, result.status, result.headers.get("Content-Type", ""), result.body)
    if method in ("PUT", "POST") and 200 <= result.status < 300:
        await state.cache.invalidate(cid)
    if method in ("PUT", "POST"):
        await _journal(state, cid, method, path, result, request.headers.get("Idempotency-Key"))

    out_headers = {k: v for k, v in result.headers.items() if k.lower() not in DROP_RESPONSE}
    out_headers[CORRELATION_HEADER] = cid
    out_headers["X-Upstream-Node"] = result.node or "-"
    out_headers["X-Upstream-Attempts"] = str(result.attempts)
    if cacheable:
        out_headers["X-Cache"] = cache_state
    _log_request(cid, method, path, result.status, started, cache=cache_state, upstream=result.node,
                 attempts=result.attempts)
    return web.Response(status=result.status, body=result.body, headers=out_headers)


async def _journal(state: ProxyState, cid: str, method: str, path: str, result: UpstreamResult, key: str | None):
    """Smart-proxy journal: remember where each write went and how it ended (Redis, with TTL)."""
    record = {"method": method, "path": path, "status": result.status, "node": result.node,
              "attempts": result.attempts, "idempotencyKey": key, "at": time.time()}
    try:
        await state.cache.backend.set(f"pad:journal:{cid}", json.dumps(record).encode(), state.config.journal_ttl_s)
    except Exception as exc:
        log_event(log, "journal_write_failed", logging.WARNING, correlationId=cid, error=type(exc).__name__)


def _log_request(cid, method, path, status, started, **fields):
    log_event(log, "proxy_request", logging.WARNING if status >= 500 else logging.INFO, correlationId=cid,
              method=method, path=path, status=status, result=fields.pop("result", "ok" if status < 400 else "error"),
              durationMs=round((time.perf_counter() - started) * 1000, 2), **fields)


async def handle_live(request: web.Request) -> web.Response:
    return _json({"status": "live"})


async def handle_ready(request: web.Request) -> web.Response:
    state: ProxyState = request.app[STATE]
    healthy = [u.name for u in state.balancer.upstreams if u.healthy]
    cache_ok = await state.cache.backend.ping()
    body = {"status": "ready" if healthy else "no_healthy_upstream", "healthyUpstreams": healthy,
            "cache": "ok" if cache_ok else "degraded"}
    return _json(body, 200 if healthy else 503)


async def handle_status(request: web.Request) -> web.Response:
    state: ProxyState = request.app[STATE]
    return _json({
        "upstreams": [u.describe() for u in state.balancer.upstreams],
        "cache": state.cache.stats(),
        "inflight": state.inflight,
        "shedRequests": state.shed,
    })


async def handle_journal(request: web.Request) -> web.Response:
    state: ProxyState = request.app[STATE]
    try:
        raw = await state.cache.backend.get(f"pad:journal:{request.match_info['cid']}")
    except Exception:
        raw = None
    if raw is None:
        return _json({"error": {"code": "NOT_FOUND", "message": "no journal entry"}}, 404)
    return _json(json.loads(raw))


async def health_loop(state: ProxyState) -> None:
    """Active health checks: GET /health/ready on every node at a fixed interval."""
    interval = state.config.health_interval_ms / 1000
    timeout = aiohttp.ClientTimeout(total=state.config.health_timeout_ms / 1000)
    while True:
        for node in state.balancer.upstreams:
            try:
                async with state.session.get(node.url + "/health/ready", timeout=timeout) as response:
                    ok = response.status == 200
            except (TimeoutError, aiohttp.ClientError):
                ok = False
            if ok != node.healthy:
                log_event(log, "upstream_health_changed", logging.WARNING, node=node.name,
                          healthy=ok, circuit=node.breaker.state)
            node.healthy = ok
        await asyncio.sleep(interval)


def build_cache(config: ProxyConfig) -> ResponseCache:
    if config.cache_backend == "redis":
        return ResponseCache(RedisBackend(config.redis_url), config.cache_ttl_s)
    if config.cache_backend == "memory":
        return ResponseCache(MemoryBackend(), config.cache_ttl_s)
    return NullCache()


def create_app(config: ProxyConfig, cache: ResponseCache | None = None) -> web.Application:
    app = web.Application(client_max_size=MAX_BODY_BYTES)
    app[CONFIG] = config
    state = ProxyState(config, cache or build_cache(config))
    app[STATE] = state

    async def on_startup(_app):
        # Smart proxy: one pool of persistent (keep-alive) connections to the DW nodes.
        connector = aiohttp.TCPConnector(limit=config.pool_size, keepalive_timeout=config.upstream_keepalive_s)
        state.session = aiohttp.ClientSession(connector=connector, auto_decompress=False)
        if config.health_interval_ms > 0:
            state.health_task = asyncio.create_task(health_loop(state))
        log_event(log, "proxy_started", upstreams=list(config.upstreams), cache=state.cache.backend.name,
                  port=config.port)

    async def on_cleanup(_app):
        if state.health_task:
            state.health_task.cancel()
            try:
                await state.health_task
            except asyncio.CancelledError:
                pass
        await state.session.close()
        await state.cache.backend.close()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/health/live", handle_live)
    app.router.add_get("/health/ready", handle_ready)
    app.router.add_get("/_proxy/status", handle_status)
    app.router.add_get("/_proxy/journal/{cid}", handle_journal)
    app.router.add_route("*", "/v1/{tail:.*}", handle_proxy)
    return app
