"""Configuration is read from environment variables (see .env.example)."""
import os
from dataclasses import dataclass


def _bool(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class WarehouseConfig:
    node_id: str
    host: str
    port: int
    storage_backend: str
    database_url: str
    db_pool_size: int
    db_statement_timeout_ms: int
    max_concurrent: int
    fault_injection_enabled: bool
    log_level: str

    @classmethod
    def from_env(cls) -> "WarehouseConfig":
        backend = os.environ.get("STORAGE_BACKEND", "postgres").lower()
        url = os.environ.get("DATABASE_URL", "")
        if backend == "postgres" and not url:
            raise SystemExit("DATABASE_URL is required when STORAGE_BACKEND=postgres")
        if backend not in ("postgres", "memory"):
            raise SystemExit("STORAGE_BACKEND must be postgres or memory")
        return cls(
            node_id=os.environ.get("DW_NODE_ID", "dw"),
            host=os.environ.get("DW_HOST", "0.0.0.0"),
            port=int(os.environ.get("DW_PORT", "8000")),
            storage_backend=backend,
            database_url=url,
            db_pool_size=int(os.environ.get("DB_POOL_SIZE", "10")),
            db_statement_timeout_ms=int(os.environ.get("DB_STATEMENT_TIMEOUT_MS", "2000")),
            max_concurrent=int(os.environ.get("DW_MAX_CONCURRENT", "64")),
            fault_injection_enabled=_bool("FAULT_INJECTION_ENABLED"),
            log_level=os.environ.get("LOG_LEVEL", "INFO"),
        )
