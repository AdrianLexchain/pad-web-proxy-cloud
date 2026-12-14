"""End-to-end tests against the running docker compose stack.

    docker compose up -d --build --wait
    PAD_PROXY_URL=http://localhost:8080 pytest -m integration
"""
import json
import os
import uuid

import pytest

from tests.helpers import http

PROXY = os.environ.get("PAD_PROXY_URL", "").rstrip("/")
pytestmark = [pytest.mark.integration, pytest.mark.skipif(not PROXY, reason="PAD_PROXY_URL is not set")]


def _employee(i):
    return {"id": i, "firstName": "Test", "lastName": f"E2E{i}", "department": "QA", "position": "Tester",
            "salary": 1500, "email": f"e2e{i}@example.com"}


def test_proxy_is_ready_with_three_nodes():
    status, _, body = http("GET", f"{PROXY}/health/ready")
    assert status == 200
    assert len(json.loads(body)["healthyUpstreams"]) == 3


def test_write_read_cache_and_invalidation():
    emp_id = 900_000 + uuid.uuid4().int % 99_999
    status, _, _ = http("PUT", f"{PROXY}/v1/employee", _employee(emp_id))
    assert status in (200, 201)
    url = f"{PROXY}/v1/employee?id={emp_id}"
    _, first, _ = http("GET", url)
    _, second, body = http("GET", url)
    assert first["X-Cache"] == "MISS" and second["X-Cache"] == "HIT"
    assert json.loads(body)["lastName"] == f"E2E{emp_id}"

    key = str(uuid.uuid4())
    update = {"id": emp_id, "changes": {"salary": 2500}}
    status, headers, body = http("POST", f"{PROXY}/v1/updates/employees", update, {"Idempotency-Key": key})
    assert status == 201 and headers["Idempotent-Replayed"] == "false"
    message_id = json.loads(body)["event"]["messageId"]
    status, headers, body = http("POST", f"{PROXY}/v1/updates/employees", update, {"Idempotency-Key": key})
    assert headers["Idempotent-Replayed"] == "true" and json.loads(body)["event"]["messageId"] == message_id

    _, headers, body = http("GET", url)
    assert headers["X-Cache"] == "MISS" and json.loads(body)["salary"] == 2500.0


def test_round_robin_reaches_all_nodes_and_correlation_is_echoed():
    nodes = set()
    for _ in range(6):
        cid = f"e2e-{uuid.uuid4()}"
        status, headers, _ = http("GET", f"{PROXY}/v1/employees?limit=1",
                                  headers={"Cache-Control": "no-cache", "X-Correlation-ID": cid})
        assert status == 200 and headers["X-Correlation-ID"] == cid
        nodes.add(headers["X-Upstream-Node"])
    assert nodes == {"dw1", "dw2", "dw3"}


def test_xml_through_the_proxy():
    _, headers, body = http("GET", f"{PROXY}/v1/employees?limit=2", headers={"Accept": "application/xml"})
    assert headers["Content-Type"].startswith("application/xml") and body.startswith(b"<?xml")


def test_pull_updates_returns_messages():
    status, _, body = http("GET", f"{PROXY}/v1/updates/employees?since=0&limit=5")
    page = json.loads(body)
    assert status == 200 and page["items"]
    assert page["items"][0]["messageType"] == "EmployeeUpdated"
