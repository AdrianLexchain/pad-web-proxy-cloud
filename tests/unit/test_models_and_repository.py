import threading

import pytest

from tests.helpers import employee
from warehouse.models import (
    IdempotencyConflict,
    NotFound,
    ValidationError,
    request_hash,
    validate_employee,
    validate_update,
)
from warehouse.repository import InMemoryRepository


def test_validate_employee_coerces_xml_strings_and_rounds_salary():
    data = validate_employee({"id": "7", "firstName": " Ana ", "lastName": "Rusu", "department": "HR",
                              "position": "Manager", "salary": "1234.567", "unknownField": "ignored"})
    assert data["id"] == 7
    assert data["firstName"] == "Ana"
    assert data["salary"] == 1234.57
    assert data["email"] is None
    assert "unknownField" not in data


def test_validate_employee_lists_all_errors():
    with pytest.raises(ValidationError) as caught:
        validate_employee({"id": 0, "salary": -5})
    details = " ".join(caught.value.details)
    assert "id must be a positive integer" in details
    assert "firstName is required" in details
    assert "salary must be a number >= 0" in details


@pytest.mark.parametrize("body", [
    {"id": 1},
    {"id": 1, "changes": {}},
    {"id": 1, "changes": {"version": 9}},
    {"id": 1, "changes": {"salary": "abc"}},
    {"id": 1, "changes": {"firstName": None}},
    {"id": True, "changes": {"salary": 1}},
])
def test_validate_update_rejects(body):
    with pytest.raises(ValidationError):
        validate_update(body)


def test_put_is_idempotent():
    repo = InMemoryRepository()
    first, outcome1 = repo.put(validate_employee(employee(1)))
    second, outcome2 = repo.put(validate_employee(employee(1)))
    third, outcome3 = repo.put(validate_employee(employee(1, salary=5000)))
    assert (outcome1, outcome2, outcome3) == ("created", "unchanged", "updated")
    assert first["version"] == second["version"] == 1
    assert third["version"] == 2


def test_update_with_same_key_is_applied_once():
    repo = InMemoryRepository()
    repo.put(validate_employee(employee(1)))
    changes = {"salary": 3000.0}
    digest = request_hash(1, changes)
    first = repo.apply_update(1, changes, "key-1", digest, "cid-1")
    again = repo.apply_update(1, changes, "key-1", digest, "cid-2")
    assert not first.replayed and again.replayed
    assert again.event["messageId"] == first.event["messageId"]
    assert repo.get(1)["version"] == 2
    assert len(repo.updates_since(0, 100)) == 1


def test_update_conflicts_and_not_found():
    repo = InMemoryRepository()
    repo.put(validate_employee(employee(1)))
    repo.apply_update(1, {"salary": 1.0}, "k", request_hash(1, {"salary": 1.0}), "c")
    with pytest.raises(IdempotencyConflict):
        repo.apply_update(1, {"salary": 2.0}, "k", request_hash(1, {"salary": 2.0}), "c")
    with pytest.raises(NotFound):
        repo.apply_update(99, {"salary": 2.0}, "k2", request_hash(99, {"salary": 2.0}), "c")


def test_updates_since_is_a_cursor():
    repo = InMemoryRepository()
    repo.put(validate_employee(employee(1)))
    for n in range(5):
        repo.apply_update(1, {"salary": float(n)}, f"k{n}", request_hash(1, {"salary": float(n)}), "c")
    page = repo.updates_since(2, 2)
    assert [e["payload"]["seq"] for e in page] == [3, 4]
    assert repo.updates_since(5, 10) == []


def test_concurrent_writers_do_not_lose_updates():
    """Thread-safety: 40 threads, 25 changes each, every change is counted exactly once."""
    repo = InMemoryRepository()
    repo.put(validate_employee(employee(1)))
    barrier = threading.Barrier(40)

    def worker(t):
        barrier.wait()
        for n in range(25):
            changes = {"department": f"D{t}-{n}"}
            repo.apply_update(1, changes, f"t{t}-n{n}", request_hash(1, changes), "c")

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(40)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert repo.get(1)["version"] == 1 + 40 * 25
    seqs = [e["payload"]["seq"] for e in repo.updates_since(0, 2000)]
    assert seqs == list(range(1, 1001))
