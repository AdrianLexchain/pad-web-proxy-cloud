"""HTTP server of the DW node.

Concurrency model: ThreadingHTTPServer starts one thread per accepted
connection. With HTTP/1.1 keep-alive one connection carries many requests
one after another, so a request is always processed by its own connection
thread (thread-per-request for HTTP/1.0 clients, thread-per-connection for
keep-alive clients such as the proxy). See docs/adr/ADR-001.
"""
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

from common.correlation import HEADER as CORRELATION_HEADER
from common.correlation import ensure_correlation_id
from common.jsonlog import log_event
from common.serialization import NotAcceptable, content_type, dumps, negotiate_format
from warehouse.controller import EmployeeController, Request, Response, error
from warehouse.faults import FaultState, InjectedFault

log = logging.getLogger("warehouse.http")
MAX_BODY_BYTES = 1_000_000


class WarehouseServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128

    def __init__(self, address, controller: EmployeeController, node_id: str, max_concurrent: int,
                 fault_admin_enabled: bool = False):
        super().__init__(address, WarehouseHandler)
        self.controller = controller
        self.node_id = node_id
        # Bounds the number of requests processed at the same time; extra
        # requests get 503 instead of piling up threads (load shedding).
        self.limiter = threading.BoundedSemaphore(max_concurrent)
        self.faults = FaultState()
        self.fault_admin_enabled = fault_admin_enabled


class WarehouseHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive, so the proxy can reuse connections
    server_version = "PAD-Warehouse/1.0"
    timeout = 30  # idle keep-alive connections are closed after 30 s
    # Headers and body are two writes; with Nagle's algorithm and delayed ACKs
    # the body would wait ~40 ms on Linux. TCP_NODELAY sends it at once.
    disable_nagle_algorithm = True
    server: WarehouseServer

    def do_GET(self):
        self._handle()

    do_PUT = do_POST = do_DELETE = do_PATCH = do_GET

    def log_message(self, format, *args):  # replaced by structured logs
        pass

    def _handle(self) -> None:
        started = time.perf_counter()
        cid = ensure_correlation_id(self.headers.get(CORRELATION_HEADER))
        url = urlsplit(self.path)
        query = dict(parse_qsl(url.query, keep_blank_values=True))
        try:
            fmt = negotiate_format(query.get("format"), self.headers.get("Accept"))
            accept_error = None
        except NotAcceptable as exc:
            fmt, accept_error = "json", str(exc)

        response = self._read_and_route(url.path, query, cid, accept_error)
        self._send(response, fmt, cid)
        if response.status >= 500:
            level = logging.WARNING
        elif url.path.startswith("/health/"):
            level = logging.DEBUG  # health probes every 2 s would drown the useful events
        else:
            level = logging.INFO
        log_event(
            log, "http_request", level,
            node=self.server.node_id, correlationId=cid,
            requestId=self.headers.get("Idempotency-Key"),
            method=self.command, path=url.path, status=response.status,
            result="ok" if response.status < 400 else "error",
            durationMs=round((time.perf_counter() - started) * 1000, 2),
        )

    def _read_and_route(self, path: str, query: dict, cid: str, accept_error: str | None) -> Response:
        raw_length = self.headers.get("Content-Length") or "0"
        try:
            length = int(raw_length)
        except ValueError:
            length = -1
        if length < 0:
            self.close_connection = True
            return error(400, "INVALID_REQUEST", "invalid Content-Length", cid)
        if length > MAX_BODY_BYTES:
            self.close_connection = True  # the unread body makes the connection unusable
            return error(413, "PAYLOAD_TOO_LARGE", f"body larger than {MAX_BODY_BYTES} bytes", cid)
        body = self.rfile.read(length) if length else b""
        if self.headers.get("Transfer-Encoding"):
            self.close_connection = True
            return error(411, "LENGTH_REQUIRED", "chunked bodies are not supported; send Content-Length", cid)

        if accept_error:
            return error(406, "NOT_ACCEPTABLE", accept_error + "; use application/json or application/xml", cid)
        if path in ("/health/live", "/health/ready"):
            return self._health(path, cid)
        if path == "/admin/fault" and self.server.fault_admin_enabled:
            return self._fault_admin(body, cid)

        if not self.server.limiter.acquire(blocking=False):
            return error(503, "OVERLOADED", "too many concurrent requests", cid, retryable=True,
                         headers={"Retry-After": "1"})
        try:
            self.server.faults.apply()
            request = Request(self.command, path, query, {k.lower(): v for k, v in self.headers.items()},
                              body, cid)
            return self.server.controller.dispatch(request)
        except InjectedFault:
            return error(503, "FAULT_INJECTED", "fault injected for the failure scenario", cid, retryable=True)
        except Exception:
            log.exception("unhandled_error", extra={"fields": {"correlationId": cid, "path": path}})
            return error(500, "INTERNAL_ERROR", "unexpected error", cid)
        finally:
            self.server.limiter.release()

    def _health(self, path: str, cid: str) -> Response:
        # Cheap checks only, no state change: liveness = process answers,
        # readiness = storage reachable (SELECT 1 with a 1 s budget).
        if path == "/health/live":
            return Response(200, {"status": "live", "node": self.server.node_id}, root="health")
        if self.server.controller.repo.ping():
            return Response(200, {"status": "ready", "node": self.server.node_id}, root="health")
        return Response(503, {"status": "dependency_unavailable", "node": self.server.node_id},
                        {"Retry-After": "1"}, root="health")

    def _fault_admin(self, body: bytes, cid: str) -> Response:
        if self.command == "POST":
            try:
                data = json.loads(body or b"{}")
                self.server.faults.set(int(data.get("delayMs", 0)), float(data.get("errorRate", 0.0)))
            except (ValueError, TypeError, AttributeError) as exc:
                return error(400, "INVALID_REQUEST", str(exc), cid)
            log_event(log, "fault_configured", logging.WARNING, node=self.server.node_id,
                      correlationId=cid, **self.server.faults.snapshot())
        return Response(200, self.server.faults.snapshot(), root="fault")

    def _send(self, response: Response, fmt: str, cid: str) -> None:
        payload = b"" if response.body is None else dumps(response.body, fmt, response.root, response.item_tag)
        try:
            self.send_response(response.status)
            self.send_header("Content-Type", content_type(fmt))
            self.send_header("Content-Length", str(len(payload)))
            self.send_header(CORRELATION_HEADER, cid)
            self.send_header("X-DW-Node", self.server.node_id)
            self.send_header("Vary", "Accept")
            for name, value in response.headers.items():
                self.send_header(name, value)
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            # The client (e.g. the proxy after its timeout) already went away.
            self.close_connection = True
            log_event(log, "client_disconnected", logging.WARNING, node=self.server.node_id, correlationId=cid)


def create_server(host: str, port: int, repo, node_id: str, max_concurrent: int = 64,
                  fault_admin_enabled: bool = False) -> WarehouseServer:
    return WarehouseServer((host, port), EmployeeController(repo), node_id, max_concurrent, fault_admin_enabled)
