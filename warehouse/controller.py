"""Controller: maps HTTP requests to operations of the employees service.

The controller knows nothing about sockets or threads. It receives a parsed
Request and returns a Response with a plain dict body; the server turns the
body into JSON or XML.
"""
import logging
from dataclasses import dataclass, field

from common.errors import error_body
from common.serialization import BadBody, UnsupportedMediaType, parse_body
from warehouse.models import (
    DependencyUnavailable,
    IdempotencyConflict,
    NotFound,
    ValidationError,
    parse_id,
    request_hash,
    validate_employee,
    validate_update,
)
from warehouse.repository import EmployeeRepository

log = logging.getLogger("warehouse.controller")

DEFAULT_LIMIT = 20
MAX_LIMIT = 100
MAX_UPDATES_LIMIT = 500
IDEMPOTENCY_HEADER = "Idempotency-Key"


@dataclass
class Request:
    method: str
    path: str
    query: dict
    headers: dict  # lower-case header name -> value
    body: bytes
    correlation_id: str


@dataclass
class Response:
    status: int
    body: dict | None
    headers: dict = field(default_factory=dict)
    root: str = "response"  # XML root element
    item_tag: str = "item"  # XML element for list items


class BadRequest(Exception):
    pass


def _int_param(query: dict, name: str, default: int, minimum: int, maximum: int) -> int:
    raw = query.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise BadRequest(f"{name} must be an integer") from None
    if value < minimum or value > maximum:
        raise BadRequest(f"{name} must be between {minimum} and {maximum}")
    return value


def error(status: int, code: str, message: str, cid: str, retryable: bool = False, details=None,
          headers: dict | None = None) -> Response:
    return Response(status, error_body(code, message, cid, retryable, details), headers or {}, root="error")


class EmployeeController:
    def __init__(self, repo: EmployeeRepository):
        self.repo = repo
        self.routes = {
            ("GET", "/v1/employees"): self.list_employees,
            ("GET", "/v1/employee"): self.get_employee,
            ("PUT", "/v1/employee"): self.put_employee,
            ("POST", "/v1/updates/employees"): self.post_update,
            ("GET", "/v1/updates/employees"): self.list_updates,
        }

    def dispatch(self, req: Request) -> Response:
        path = req.path.rstrip("/") or "/"
        handler = self.routes.get((req.method, path))
        cid = req.correlation_id
        if handler is None:
            allowed = sorted(m for (m, p) in self.routes if p == path)
            if allowed:
                return error(405, "METHOD_NOT_ALLOWED", f"{req.method} is not supported on {path}", cid,
                             headers={"Allow": ", ".join(allowed)})
            return error(404, "NOT_FOUND", f"no route for {path}", cid)
        try:
            return handler(req)
        except BadRequest as exc:
            return error(400, "INVALID_REQUEST", str(exc), cid)
        except BadBody as exc:
            return error(400, "INVALID_REQUEST", str(exc), cid)
        except UnsupportedMediaType as exc:
            return error(415, "UNSUPPORTED_MEDIA_TYPE", f"cannot read {exc}; use JSON or XML", cid)
        except ValidationError as exc:
            return error(422, "VALIDATION_FAILED", "the request does not satisfy the contract", cid,
                         details=exc.details)
        except NotFound:
            return error(404, "NOT_FOUND", "employee not found", cid)
        except IdempotencyConflict:
            return error(409, "IDEMPOTENCY_CONFLICT",
                         "this Idempotency-Key was already used with a different body", cid)
        except DependencyUnavailable:
            return error(503, "DEPENDENCY_UNAVAILABLE", "storage is temporarily unavailable", cid,
                         retryable=True, headers={"Retry-After": "1"})

    # GET /v1/employees?offset=0&limit=20
    def list_employees(self, req: Request) -> Response:
        offset = _int_param(req.query, "offset", 0, 0, 10_000_000)
        limit = _int_param(req.query, "limit", DEFAULT_LIMIT, 1, MAX_LIMIT)
        items, total = self.repo.list_page(offset, limit)
        return Response(200, {"items": items, "offset": offset, "limit": limit, "total": total},
                        root="employees", item_tag="employee")

    # GET /v1/employee?id=1
    def get_employee(self, req: Request) -> Response:
        if "id" not in req.query:
            raise BadRequest("query parameter id is required")
        try:
            employee_id = parse_id(req.query["id"])
        except ValidationError as exc:
            raise BadRequest(exc.details[0]) from None
        found = self.repo.get(employee_id)
        if found is None:
            raise NotFound(employee_id)
        return Response(200, found, root="employee")

    # PUT /v1/employee - used by storage nodes; idempotent (same body -> same state)
    def put_employee(self, req: Request) -> Response:
        employee = validate_employee(parse_body(req.body, req.headers.get("content-type")))
        stored, outcome = self.repo.put(employee)
        headers = {"X-Write-Outcome": outcome}
        if outcome == "created":
            headers["Location"] = f"/v1/employee?id={stored['id']}"
        return Response(201 if outcome == "created" else 200, stored, headers, root="employee")

    # POST /v1/updates/employees - a change; duplicates are detected by Idempotency-Key
    def post_update(self, req: Request) -> Response:
        key = (req.headers.get(IDEMPOTENCY_HEADER.lower()) or "").strip()
        if not key or len(key) > 128:
            raise BadRequest(f"header {IDEMPOTENCY_HEADER} (1-128 characters) is required")
        employee_id, changes = validate_update(parse_body(req.body, req.headers.get("content-type")))
        result = self.repo.apply_update(employee_id, changes, key, request_hash(employee_id, changes),
                                        req.correlation_id)
        headers = {"Idempotent-Replayed": "true" if result.replayed else "false"}
        return Response(201, {"event": result.event, "employee": result.employee}, headers, root="update")

    # GET /v1/updates/employees?since=0&limit=100 - pull method for the source nodes
    def list_updates(self, req: Request) -> Response:
        since = _int_param(req.query, "since", 0, 0, 2**62)
        limit = _int_param(req.query, "limit", 100, 1, MAX_UPDATES_LIMIT)
        items = self.repo.updates_since(since, limit)
        next_since = items[-1]["payload"]["seq"] if items else since
        return Response(200, {"items": items, "nextSince": next_since}, root="updates", item_tag="message")
