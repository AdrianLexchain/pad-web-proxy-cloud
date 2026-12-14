"""Start a DW node: python -m warehouse"""
import logging
import signal
import threading

from common.jsonlog import configure_logging, log_event
from warehouse.config import WarehouseConfig
from warehouse.repository import InMemoryRepository
from warehouse.server import create_server

log = logging.getLogger("warehouse")


def main() -> None:
    config = WarehouseConfig.from_env()
    configure_logging(f"warehouse:{config.node_id}", config.log_level)
    if config.storage_backend == "postgres":
        from warehouse.pg_repository import PostgresRepository

        repo = PostgresRepository(config.database_url, config.db_pool_size, config.db_statement_timeout_ms)
        repo.open()
    else:
        repo = InMemoryRepository()

    server = create_server(config.host, config.port, repo, config.node_id, config.max_concurrent,
                           config.fault_injection_enabled)

    def stop(signum, _frame):
        log_event(log, "shutdown_requested", signal=signum)
        # shutdown() blocks until serve_forever() returns, so call it from another thread.
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log_event(log, "node_started", node=config.node_id, port=config.port, storage=config.storage_backend,
              maxConcurrent=config.max_concurrent, faultInjection=config.fault_injection_enabled)
    server.serve_forever()
    server.server_close()
    if hasattr(repo, "close"):
        repo.close()
    log_event(log, "node_stopped", node=config.node_id)


if __name__ == "__main__":
    main()
