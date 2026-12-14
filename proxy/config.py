"""Proxy configuration from environment variables (see .env.example)."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ProxyConfig:
    upstreams: tuple[str, ...]
    host: str = "0.0.0.0"
    port: int = 8080
    cache_backend: str = "redis"  # redis | memory | none
    redis_url: str = "redis://localhost:6379/0"
    cache_ttl_s: int = 30
    upstream_timeout_ms: int = 1000  # deadline of one attempt
    request_deadline_ms: int = 3000  # deadline of the whole request, retries included
    retry_max_attempts: int = 3  # GET only
    retry_base_delay_ms: int = 50
    retry_max_delay_ms: int = 400
    cb_failure_threshold: int = 3
    cb_reset_timeout_ms: int = 5000
    health_interval_ms: int = 2000  # 0 disables active health checks
    health_timeout_ms: int = 500
    max_inflight: int = 200  # concurrent requests sent to DW nodes; more -> 503
    pool_size: int = 100  # keep-alive connections to the DW nodes
    upstream_keepalive_s: float = 10.0  # must stay below the DW idle timeout (30 s)
    client_keepalive_s: float = 75.0  # keep-alive towards clients
    journal_ttl_s: int = 900
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> "ProxyConfig":
        upstreams = tuple(u.strip().rstrip("/") for u in os.environ.get("UPSTREAMS", "").split(",") if u.strip())
        if not upstreams:
            raise SystemExit("UPSTREAMS is required, e.g. http://dw1:8000,http://dw2:8000")
        env = os.environ.get
        return cls(
            upstreams=upstreams,
            host=env("PROXY_HOST", "0.0.0.0"),
            port=int(env("PROXY_PORT", "8080")),
            cache_backend=env("CACHE_BACKEND", "redis").lower(),
            redis_url=env("REDIS_URL", "redis://localhost:6379/0"),
            cache_ttl_s=int(env("CACHE_TTL_SECONDS", "30")),
            upstream_timeout_ms=int(env("UPSTREAM_TIMEOUT_MS", "1000")),
            request_deadline_ms=int(env("REQUEST_DEADLINE_MS", "3000")),
            retry_max_attempts=int(env("RETRY_MAX_ATTEMPTS", "3")),
            retry_base_delay_ms=int(env("RETRY_BASE_DELAY_MS", "50")),
            retry_max_delay_ms=int(env("RETRY_MAX_DELAY_MS", "400")),
            cb_failure_threshold=int(env("CB_FAILURE_THRESHOLD", "3")),
            cb_reset_timeout_ms=int(env("CB_RESET_TIMEOUT_MS", "5000")),
            health_interval_ms=int(env("HEALTH_INTERVAL_MS", "2000")),
            health_timeout_ms=int(env("HEALTH_TIMEOUT_MS", "500")),
            max_inflight=int(env("MAX_INFLIGHT", "200")),
            pool_size=int(env("UPSTREAM_POOL_SIZE", "100")),
            upstream_keepalive_s=float(env("UPSTREAM_KEEPALIVE_S", "10")),
            client_keepalive_s=float(env("CLIENT_KEEPALIVE_S", "75")),
            journal_ttl_s=int(env("JOURNAL_TTL_SECONDS", "900")),
            log_level=env("LOG_LEVEL", "INFO"),
        )
