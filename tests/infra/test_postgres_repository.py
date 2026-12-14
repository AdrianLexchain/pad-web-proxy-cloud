"""PostgresRepository against a real database. Runs when PAD_TEST_DATABASE_URL is set
(CI uses a postgres service container). The tables in that database are truncated."""
import os
import threading

import pytest

from tests.helpers import employee
from warehouse.models import IdempotencyConflict, NotFound, request_hash, validate_employee

DSN = os.environ.get("PAD_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="PAD_TEST_DATABASE_URL is not set")


@pytest.fixture
def repo():
    from warehouse.pg_repository import PostgresRepository

    repository = PostgresRepository(DSN, pool_size=20)
    repository.open(attempts=3)
    with repository._connection() as conn:
        conn.execute("TRUNCATE employee_updates, employees RESTART IDENTITY")
    yield repository
    repository.close()


def test_put_outcomes_and_versions(repo):
    assert repo.put(validate_employee(employee(1)))[1] == "created"
    assert repo.put(validate_employee(employee(1)))[1] == "unchanged"
    stored, outcome = repo.put(validate_employee(employee(1, salary=1234.567)))
    assert outcome == "updated" and stored["version"] == 2 and stored["salary"] == 1234.57
    page, total = repo.list_page(0, 10)
    assert total == 1 and page[0]["updatedAt"].endswith("Z")


def test_update_idempotency(repo):
    repo.put(validate_employee(employee(1)))
    changes = {"salary": 5000.0, "position": "Lead"}
    first = repo.apply_update(1, changes, "key-a", request_hash(1, changes), "cid-a")
    again = repo.apply_update(1, changes, "key-a", request_hash(1, changes), "cid-b")
    assert again.replayed and again.event == first.event
    assert repo.get(1)["version"] == 2 and repo.get(1)["position"] == "Lead"
    with pytest.raises(IdempotencyConflict):
        repo.apply_update(1, {"salary": 1.0}, "key-a", request_hash(1, {"salary": 1.0}), "c")
    with pytest.raises(NotFound):
        repo.apply_update(77, changes, "key-b", request_hash(77, changes), "c")
    events = repo.updates_since(0, 10)
    assert len(events) == 1 and events[0]["payload"]["changes"] == changes


def test_parallel_duplicates_apply_once(repo):
    """20 threads send the same change with the same key at the same moment."""
    repo.put(validate_employee(employee(1)))
    changes = {"salary": 777.0}
    barrier = threading.Barrier(20)
    results = []

    def worker():
        barrier.wait()
        results.append(repo.apply_update(1, changes, "same-key", request_hash(1, changes), "c"))

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sum(not r.replayed for r in results) == 1
    assert len({r.event["messageId"] for r in results}) == 1
    assert repo.get(1)["version"] == 2
    assert len(repo.updates_since(0, 100)) == 1


def test_ping(repo):
    assert repo.ping()
