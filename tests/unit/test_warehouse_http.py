"""The DW node over real HTTP (in-process server, in-memory storage)."""
import http.client as httpclient
import json
import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

from tests.helpers import employee, http, running_warehouse


def test_put_get_list_json_and_xml():
    with running_warehouse() as (base, _repo, _server):
        status, headers, _ = http("PUT", f"{base}/v1/employee", employee(1))
        assert status == 201 and headers["X-Write-Outcome"] == "created"
        assert headers["Location"] == "/v1/employee?id=1"
        status, headers, _ = http("PUT", f"{base}/v1/employee", employee(1))
        assert status == 200 and headers["X-Write-Outcome"] == "unchanged"

        status, headers, body = http("GET", f"{base}/v1/employee?id=1")
        assert status == 200 and headers["Content-Type"].startswith("application/json")
        assert json.loads(body)["firstName"] == "Ion1"

        status, headers, body = http("GET", f"{base}/v1/employees/?offset=0&limit=5",
                                     headers={"Accept": "application/xml"})
        assert status == 200 and headers["Content-Type"].startswith("application/xml")
        root = ET.fromstring(body)
        assert root.tag == "employees" and root.findtext("items/employee/lastName") == "Popescu"

        status, _, body = http("GET", f"{base}/v1/employee?id=1&format=xml")
        assert ET.fromstring(body).tag == "employee"


def test_put_accepts_xml_body():
    xml = (b"<employee><id>5</id><firstName>Maria</firstName><lastName>Ceban</lastName>"
           b"<department>QA</department><position>Tester</position><salary>900</salary></employee>")
    with running_warehouse() as (base, repo, _server):
        status, _, _ = http("PUT", f"{base}/v1/employee", xml, {"Content-Type": "application/xml"})
        assert status == 201
        assert repo.get(5)["salary"] == 900.0


def test_errors_follow_the_contract():
    with running_warehouse() as (base, _repo, _server):
        status, _, body = http("GET", f"{base}/v1/employee?id=42", headers={"X-Correlation-ID": "test-cid-1"})
        assert status == 404
        error = json.loads(body)["error"]
        assert error["code"] == "NOT_FOUND" and error["correlationId"] == "test-cid-1"
        assert error["retryable"] is False

        assert http("GET", f"{base}/v1/employee?id=abc")[0] == 400
        assert http("GET", f"{base}/v1/employees?limit=1000")[0] == 400
        assert http("GET", f"{base}/v1/employees", headers={"Accept": "text/html"})[0] == 406
        assert http("PUT", f"{base}/v1/employee", {"id": 1})[0] == 422
        assert http("PUT", f"{base}/v1/employee", "a=b", {"Content-Type": "text/plain"})[0] == 415
        status, headers, _ = http("DELETE", f"{base}/v1/employee?id=1")
        assert status == 405 and headers["Allow"] == "GET, PUT"
        assert http("GET", f"{base}/nothing")[0] == 404

        status, _, body = http("GET", f"{base}/v1/employee?id=42", headers={"Accept": "application/xml"})
        assert ET.fromstring(body).findtext("code") == "NOT_FOUND"


def test_post_update_idempotency_and_pull():
    with running_warehouse() as (base, _repo, _server):
        http("PUT", f"{base}/v1/employee", employee(1))
        update = {"id": 1, "changes": {"salary": 4200}}
        assert http("POST", f"{base}/v1/updates/employees", update)[0] == 400  # key missing

        status, headers, body = http("POST", f"{base}/v1/updates/employees", update,
                                     {"Idempotency-Key": "k-1", "X-Correlation-ID": "cid-post"})
        assert status == 201 and headers["Idempotent-Replayed"] == "false"
        first = json.loads(body)
        assert first["event"]["correlationId"] == "cid-post"
        assert first["employee"]["salary"] == 4200.0 and first["employee"]["version"] == 2

        # The response was "lost": the client repeats the same request with the same key.
        status, headers, body = http("POST", f"{base}/v1/updates/employees", update, {"Idempotency-Key": "k-1"})
        assert status == 201 and headers["Idempotent-Replayed"] == "true"
        assert json.loads(body)["event"]["messageId"] == first["event"]["messageId"]

        status, _, _ = http("POST", f"{base}/v1/updates/employees", {"id": 1, "changes": {"salary": 1}},
                            {"Idempotency-Key": "k-1"})
        assert status == 409

        status, _, body = http("GET", f"{base}/v1/updates/employees?since=0")
        page = json.loads(body)
        assert status == 200 and len(page["items"]) == 1 and page["nextSince"] == 1
        assert json.loads(http("GET", f"{base}/v1/updates/employees?since=1")[2])["items"] == []


def test_health_endpoints():
    with running_warehouse(node_id="dw-x") as (base, _repo, _server):
        status, _, body = http("GET", f"{base}/health/live")
        assert status == 200 and json.loads(body) == {"status": "live", "node": "dw-x"}
        status, _, body = http("GET", f"{base}/health/ready")
        assert status == 200 and json.loads(body)["status"] == "ready"


def test_keep_alive_reuses_one_connection():
    with running_warehouse() as (base, _repo, _server):
        url = urlsplit(base)
        conn = httpclient.HTTPConnection(url.hostname, url.port, timeout=5)
        for _ in range(5):
            conn.request("GET", "/v1/employees")
            response = conn.getresponse()
            response.read()
            assert response.status == 200
        sock = conn.sock
        conn.request("GET", "/health/live")
        conn.getresponse().read()
        assert conn.sock is sock  # still the same TCP connection
        conn.close()


def test_requests_are_processed_concurrently():
    """With a 300 ms injected delay, 10 parallel requests finish in far less than 10 x 300 ms."""
    with running_warehouse() as (base, _repo, server):
        server.faults.set(300, 0.0)
        results = []

        def call():
            results.append(http("GET", f"{base}/v1/employees")[0])

        threads = [threading.Thread(target=call) for _ in range(10)]
        started = time.perf_counter()
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        elapsed = time.perf_counter() - started
        assert results == [200] * 10
        assert elapsed < 1.5


def test_concurrency_limit_sheds_load():
    with running_warehouse(max_concurrent=2) as (base, _repo, server):
        server.faults.set(400, 0.0)
        statuses = []
        threads = [threading.Thread(target=lambda: statuses.append(http("GET", f"{base}/v1/employees")[0]))
                   for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert statuses.count(200) >= 2 and statuses.count(503) >= 1


def test_concurrent_puts_over_http_are_all_stored():
    with running_warehouse() as (base, repo, _server):
        threads = [threading.Thread(target=http, args=("PUT", f"{base}/v1/employee", employee(i)))
                   for i in range(1, 51)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        _, total = repo.list_page(0, 100)
        assert total == 50


def test_fault_admin_endpoint():
    with running_warehouse() as (base, _repo, _server):
        status, _, body = http("POST", f"{base}/admin/fault", {"delayMs": 0, "errorRate": 1.0})
        assert status == 200 and json.loads(body)["errorRate"] == 1.0
        status, _, body = http("GET", f"{base}/v1/employees")
        assert status == 503 and json.loads(body)["error"]["code"] == "FAULT_INJECTED"
        http("POST", f"{base}/admin/fault", {"delayMs": 0, "errorRate": 0})
        assert http("GET", f"{base}/v1/employees")[0] == 200

    with running_warehouse(fault_admin=False) as (base, _repo, _server):
        assert http("POST", f"{base}/admin/fault", {"delayMs": 10})[0] == 404
