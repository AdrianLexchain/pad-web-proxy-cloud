"""Small helpers shared by the tests (stdlib HTTP client, in-process servers)."""
import asyncio
import json
import threading
import urllib.error
import urllib.request
from contextlib import contextmanager

from warehouse.repository import InMemoryRepository
from warehouse.server import create_server


def http(method: str, url: str, body=None, headers: dict | None = None, timeout: float = 5.0):
    """Return (status, headers, raw body). Dict bodies are sent as JSON."""
    headers = dict(headers or {})
    data = None
    if isinstance(body, dict):
        data = json.dumps(body).encode()
        headers.setdefault("Content-Type", "application/json")
    elif isinstance(body, (bytes, str)):
        data = body.encode() if isinstance(body, str) else body
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


@contextmanager
def running_warehouse(repo=None, node_id="dw-test", max_concurrent=64, fault_admin=True):
    repo = repo or InMemoryRepository()
    server = create_server("127.0.0.1", 0, repo, node_id, max_concurrent, fault_admin)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", repo, server
    finally:
        server.shutdown()
        server.server_close()


def employee(i: int, **overrides) -> dict:
    data = {"id": i, "firstName": f"Ion{i}", "lastName": "Popescu", "department": "IT",
            "position": "Developer", "salary": 1000 + i, "email": f"ion{i}@example.com"}
    data.update(overrides)
    return data


def run(coro):
    return asyncio.run(coro)
