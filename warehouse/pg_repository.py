"""PostgreSQL implementation of the repository, shared by all DW nodes.

Every node connects to the same database, so the nodes need no data
synchronisation between themselves (see docs/adr/ADR-001).
"""
import logging
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from common.jsonlog import log_event
from common.timeutil import utc_iso
from warehouse.models import DependencyUnavailable, IdempotencyConflict, NotFound, make_event
from warehouse.repository import UpdateResult

log = logging.getLogger("warehouse.pg")

# JSON field -> column. Only these names are ever placed into SQL text.
COLUMNS = {
    "firstName": "first_name",
    "lastName": "last_name",
    "department": "department",
    "position": "job_title",
    "salary": "salary",
    "email": "email",
}
SCHEMA_LOCK_ID = 724001

UPSERT = """
INSERT INTO employees (id, first_name, last_name, department, job_title, salary, email)
VALUES (%(id)s, %(firstName)s, %(lastName)s, %(department)s, %(position)s, %(salary)s, %(email)s)
ON CONFLICT (id) DO UPDATE SET
    first_name = EXCLUDED.first_name,
    last_name  = EXCLUDED.last_name,
    department = EXCLUDED.department,
    job_title  = EXCLUDED.job_title,
    salary     = EXCLUDED.salary,
    email      = EXCLUDED.email,
    version    = employees.version + 1,
    updated_at = now()
WHERE (employees.first_name, employees.last_name, employees.department,
       employees.job_title, employees.salary, employees.email)
      IS DISTINCT FROM
      (EXCLUDED.first_name, EXCLUDED.last_name, EXCLUDED.department,
       EXCLUDED.job_title, EXCLUDED.salary, EXCLUDED.email)
RETURNING *, (xmax = 0) AS inserted
"""

INSERT_EVENT = """
INSERT INTO employee_updates
    (message_id, idempotency_key, request_hash, correlation_id, employee_id, changes, version)
VALUES (%s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (idempotency_key) DO NOTHING
RETURNING *
"""


class _DuplicateRace(Exception):
    """A concurrent request with the same Idempotency-Key committed first."""


def _employee(row: dict) -> dict:
    return {
        "id": row["id"],
        "firstName": row["first_name"],
        "lastName": row["last_name"],
        "department": row["department"],
        "position": row["job_title"],
        "salary": float(row["salary"]),
        "email": row["email"],
        "version": row["version"],
        "updatedAt": utc_iso(row["updated_at"]),
    }


def _event(row: dict) -> dict:
    return make_event(
        seq=row["seq"],
        employee_id=row["employee_id"],
        changes=row["changes"],
        version=row["version"],
        correlation_id=row["correlation_id"],
        message_id=str(row["message_id"]),
        occurred_at=utc_iso(row["occurred_at"]),
    )


class PostgresRepository:
    def __init__(self, dsn: str, pool_size: int = 10, statement_timeout_ms: int = 2000,
                 connect_timeout_s: int = 3, pool_wait_s: float = 2.0):
        self._pool = ConnectionPool(
            dsn,
            min_size=1,
            max_size=pool_size,
            timeout=pool_wait_s,  # how long a request waits for a free connection
            open=False,
            kwargs={
                "connect_timeout": connect_timeout_s,
                "options": f"-c statement_timeout={statement_timeout_ms}",
                "row_factory": dict_row,
            },
        )

    # -- lifecycle -------------------------------------------------------
    def open(self, attempts: int = 10, delay_s: float = 1.0) -> None:
        """Open the pool and create the schema, with a bounded number of retries."""
        self._pool.open(wait=False)
        sql = (Path(__file__).with_name("schema.sql")).read_text()
        for attempt in range(1, attempts + 1):
            try:
                with self._connection() as conn:
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK_ID,))
                    conn.execute(sql)
                log_event(log, "schema_ready", attempt=attempt)
                return
            except DependencyUnavailable as exc:
                log_event(log, "schema_init_retry", logging.WARNING, attempt=attempt, error=str(exc))
                if attempt == attempts:
                    raise
                time.sleep(min(delay_s * 2 ** (attempt - 1), 10.0))

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def _connection(self, timeout: float | None = None):
        try:
            with self._pool.connection(timeout=timeout) as conn:
                yield conn
        except (psycopg.OperationalError, PoolTimeout) as exc:
            raise DependencyUnavailable(type(exc).__name__) from exc

    # -- queries ---------------------------------------------------------
    def list_page(self, offset, limit):
        with self._connection() as conn:
            rows = conn.execute("SELECT * FROM employees ORDER BY id OFFSET %s LIMIT %s", (offset, limit)).fetchall()
            total = conn.execute("SELECT count(*) AS n FROM employees").fetchone()["n"]
        return [_employee(r) for r in rows], total

    def get(self, employee_id):
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM employees WHERE id = %s", (employee_id,)).fetchone()
        return _employee(row) if row else None

    def put(self, employee):
        with self._connection() as conn:
            row = conn.execute(UPSERT, employee).fetchone()
            if row is None:  # identical data: nothing was written, version unchanged
                row = conn.execute("SELECT * FROM employees WHERE id = %s", (employee["id"],)).fetchone()
                return _employee(row), "unchanged"
        return _employee(row), "created" if row["inserted"] else "updated"

    def apply_update(self, employee_id, changes, idempotency_key, request_hash, correlation_id):
        try:
            with self._connection() as conn:  # one transaction: commit on success, rollback on error
                previous = conn.execute(
                    "SELECT * FROM employee_updates WHERE idempotency_key = %s", (idempotency_key,)
                ).fetchone()
                if previous is not None:
                    return self._replay(conn, previous, request_hash)
                current = conn.execute(
                    "SELECT * FROM employees WHERE id = %s FOR UPDATE", (employee_id,)
                ).fetchone()
                if current is None:
                    raise NotFound(employee_id)
                assignments = ", ".join(f"{COLUMNS[field]} = %({field})s" for field in changes)
                updated = conn.execute(
                    f"UPDATE employees SET {assignments}, version = version + 1, updated_at = now() "
                    "WHERE id = %(id)s RETURNING *",
                    {**changes, "id": employee_id},
                ).fetchone()
                event_row = conn.execute(
                    INSERT_EVENT,
                    (uuid.uuid4(), idempotency_key, request_hash, correlation_id, employee_id,
                     Jsonb(changes), updated["version"]),
                ).fetchone()
                if event_row is None:
                    raise _DuplicateRace()  # rolls back our UPDATE
                return UpdateResult(_event(event_row), _employee(updated), replayed=False)
        except _DuplicateRace:
            with self._connection() as conn:
                previous = conn.execute(
                    "SELECT * FROM employee_updates WHERE idempotency_key = %s", (idempotency_key,)
                ).fetchone()
                return self._replay(conn, previous, request_hash)

    def _replay(self, conn, previous: dict, request_hash: str) -> UpdateResult:
        if previous["request_hash"] != request_hash:
            raise IdempotencyConflict(previous["idempotency_key"])
        row = conn.execute("SELECT * FROM employees WHERE id = %s", (previous["employee_id"],)).fetchone()
        return UpdateResult(_event(previous), _employee(row), replayed=True)

    def updates_since(self, since, limit):
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM employee_updates WHERE seq > %s ORDER BY seq LIMIT %s", (since, limit)
            ).fetchall()
        return [_event(r) for r in rows]

    def ping(self):
        try:
            with self._connection(timeout=1.0) as conn:
                conn.execute("SELECT 1")
            return True
        except DependencyUnavailable:
            return False
