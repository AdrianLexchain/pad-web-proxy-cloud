"""Storage interface and the in-memory (thread-safe) implementation.

The interface is implemented twice:
* InMemoryRepository - one lock protects the collections (used in tests and
  for a single-node demo);
* PostgresRepository (pg_repository.py) - shared by all DW nodes, the
  database provides the isolation.
"""
import threading
from dataclasses import dataclass
from typing import Protocol

from common.timeutil import utc_iso
from warehouse.models import EDITABLE_FIELDS, IdempotencyConflict, NotFound, make_event


@dataclass
class UpdateResult:
    event: dict
    employee: dict
    replayed: bool


class EmployeeRepository(Protocol):
    def list_page(self, offset: int, limit: int) -> tuple[list[dict], int]: ...
    def get(self, employee_id: int) -> dict | None: ...
    def put(self, employee: dict) -> tuple[dict, str]: ...
    def apply_update(self, employee_id: int, changes: dict, idempotency_key: str,
                     request_hash: str, correlation_id: str) -> UpdateResult: ...
    def updates_since(self, since: int, limit: int) -> list[dict]: ...
    def ping(self) -> bool: ...


class InMemoryRepository:
    """All reads and writes go through one re-entrant lock (mutual exclusion).

    Returned dicts are copies, so callers never touch the shared state
    outside the lock.
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._employees: dict[int, dict] = {}
        self._events: list[dict] = []
        self._by_key: dict[str, tuple[str, dict]] = {}

    def list_page(self, offset, limit):
        with self._lock:
            ids = sorted(self._employees)
            return [dict(self._employees[i]) for i in ids[offset:offset + limit]], len(ids)

    def get(self, employee_id):
        with self._lock:
            found = self._employees.get(employee_id)
            return dict(found) if found else None

    def put(self, employee):
        values = {field: employee.get(field) for field in EDITABLE_FIELDS}
        with self._lock:
            current = self._employees.get(employee["id"])
            if current is None:
                stored = {"id": employee["id"], **values, "version": 1, "updatedAt": utc_iso()}
                outcome = "created"
            elif all(current[field] == values[field] for field in EDITABLE_FIELDS):
                return dict(current), "unchanged"
            else:
                stored = {**current, **values, "version": current["version"] + 1, "updatedAt": utc_iso()}
                outcome = "updated"
            self._employees[employee["id"]] = stored
            return dict(stored), outcome

    def apply_update(self, employee_id, changes, idempotency_key, request_hash, correlation_id):
        with self._lock:
            previous = self._by_key.get(idempotency_key)
            if previous is not None:
                stored_hash, event = previous
                if stored_hash != request_hash:
                    raise IdempotencyConflict(idempotency_key)
                return UpdateResult(event, self.get(event["payload"]["employeeId"]), replayed=True)
            current = self._employees.get(employee_id)
            if current is None:
                raise NotFound(employee_id)
            updated = {**current, **changes, "version": current["version"] + 1, "updatedAt": utc_iso()}
            self._employees[employee_id] = updated
            event = make_event(len(self._events) + 1, employee_id, dict(changes), updated["version"], correlation_id)
            self._events.append(event)
            self._by_key[idempotency_key] = (request_hash, event)
            return UpdateResult(event, dict(updated), replayed=False)

    def updates_since(self, since, limit):
        with self._lock:
            # seq == index + 1, so the slice starts right after `since`.
            return list(self._events[since:since + limit])

    def ping(self):
        return True
