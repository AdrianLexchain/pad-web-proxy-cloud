"""Contract tests: the DW node answers exactly what contracts/openapi-v1.yaml promises."""
import json
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker

from tests.helpers import employee, http, running_warehouse
from warehouse.controller import EmployeeController
from warehouse.repository import InMemoryRepository

CONTRACTS = Path(__file__).resolve().parents[2] / "contracts"

# Frozen view of v1. Removing anything listed here is an incompatible change and needs /v2.
V1_OPERATIONS = {
    ("GET", "/v1/employees"), ("GET", "/v1/employee"), ("PUT", "/v1/employee"),
    ("POST", "/v1/updates/employees"), ("GET", "/v1/updates/employees"),
}
V1_EMPLOYEE_FIELDS = {"id", "firstName", "lastName", "department", "position", "salary", "email", "version",
                      "updatedAt"}
V1_ERROR_FIELDS = {"code", "message", "correlationId", "retryable"}
V1_ENVELOPE_FIELDS = {"messageId", "correlationId", "messageType", "schemaVersion", "occurredAt", "payload"}


def _inline_external_refs(node, base: Path):
    """Replace {"$ref": "./schemas/x.json"} with the file content, so one document validates."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and not ref.startswith("#"):
            loaded = json.loads((base / ref).read_text())
            loaded.pop("$id", None)
            loaded.pop("$schema", None)
            return _inline_external_refs(loaded, base)
        return {k: _inline_external_refs(v, base) for k, v in node.items()}
    if isinstance(node, list):
        return [_inline_external_refs(v, base) for v in node]
    return node


@pytest.fixture(scope="module")
def spec():
    raw = yaml.safe_load((CONTRACTS / "openapi-v1.yaml").read_text())
    return _inline_external_refs(raw, CONTRACTS)


def _resolve(spec, node):
    while isinstance(node, dict) and "$ref" in node:
        pointer = node["$ref"].lstrip("#/").split("/")
        node = spec
        for part in pointer:
            node = node[part]
    return node


def assert_matches(spec, method: str, path: str, status: int, body: bytes):
    responses = spec["paths"][path][method.lower()]["responses"]
    assert str(status) in responses, f"{method} {path} returned undocumented status {status}"
    response = _resolve(spec, responses[str(status)])
    schema = response["content"]["application/json"]["schema"]
    validator = Draft202012Validator({**schema, "components": spec["components"]}, format_checker=FormatChecker())
    errors = sorted(validator.iter_errors(json.loads(body)), key=str)
    assert not errors, f"{method} {path} {status}: {errors[0].message}"


def test_spec_is_valid_openapi_31(spec):
    assert spec["openapi"].startswith("3.1")
    for schema in spec["components"]["schemas"].values():
        Draft202012Validator.check_schema(schema)


def test_every_route_is_documented_and_v1_is_complete(spec):
    documented = {(m.upper(), p) for p, ops in spec["paths"].items() for m in ops if p.startswith("/v1")}
    implemented = set(EmployeeController(InMemoryRepository()).routes)
    assert implemented == documented
    assert V1_OPERATIONS <= documented


def test_v1_fields_were_not_removed(spec):
    schemas = spec["components"]["schemas"]
    employee_props = set(schemas["EmployeeInput"]["properties"]) | set(
        schemas["Employee"]["allOf"][1]["properties"])
    assert V1_EMPLOYEE_FIELDS <= employee_props
    assert V1_ERROR_FIELDS <= set(schemas["Error"]["properties"]["error"]["required"])
    envelope = schemas["UpdatesPage"]["properties"]["items"]["items"]
    assert V1_ENVELOPE_FIELDS <= set(envelope["required"])


def test_responses_match_the_contract(spec):
    with running_warehouse() as (base, _repo, _server):
        status, _, body = http("PUT", f"{base}/v1/employee", employee(1))
        assert_matches(spec, "PUT", "/v1/employee", status, body)
        status, _, body = http("PUT", f"{base}/v1/employee", employee(1, salary=99))
        assert_matches(spec, "PUT", "/v1/employee", status, body)
        status, _, body = http("PUT", f"{base}/v1/employee", {"id": "x"})
        assert status == 422
        assert_matches(spec, "PUT", "/v1/employee", status, body)

        for url, path in [(f"{base}/v1/employees?limit=10", "/v1/employees"),
                          (f"{base}/v1/employee?id=1", "/v1/employee"),
                          (f"{base}/v1/employee?id=404", "/v1/employee"),
                          (f"{base}/v1/employee?id=-1", "/v1/employee"),
                          (f"{base}/v1/employees?format=yaml", "/v1/employees")]:
            status, _, body = http("GET", url)
            assert_matches(spec, "GET", path, status, body)

        key = str(uuid.uuid4())
        for _ in range(2):  # first apply and replay have the same shape
            status, _, body = http("POST", f"{base}/v1/updates/employees", {"id": 1, "changes": {"salary": 10}},
                                   {"Idempotency-Key": key})
            assert_matches(spec, "POST", "/v1/updates/employees", status, body)
        status, _, body = http("POST", f"{base}/v1/updates/employees", {"id": 1, "changes": {"salary": 11}},
                               {"Idempotency-Key": key})
        assert status == 409
        assert_matches(spec, "POST", "/v1/updates/employees", status, body)
        status, _, body = http("POST", f"{base}/v1/updates/employees", {"id": 2, "changes": {"salary": 1}},
                               {"Idempotency-Key": "other"})
        assert status == 404
        assert_matches(spec, "POST", "/v1/updates/employees", status, body)

        status, _, body = http("GET", f"{base}/v1/updates/employees?since=0")
        assert_matches(spec, "GET", "/v1/updates/employees", status, body)

        for path in ("/health/live", "/health/ready"):
            status, _, body = http("GET", f"{base}{path}")
            assert_matches(spec, "GET", path, status, body)


def test_xml_representation_has_the_documented_root(spec):
    with running_warehouse() as (base, _repo, _server):
        http("PUT", f"{base}/v1/employee", employee(1))
        cases = [("/v1/employees", "EmployeePage"), ("/v1/employee?id=1", "Employee"),
                 ("/v1/updates/employees", "UpdatesPage")]
        for url, schema_name in cases:
            _, headers, body = http("GET", f"{base}{url}", headers={"Accept": "application/xml"})
            assert headers["Content-Type"].startswith("application/xml")
            schemas = spec["components"]["schemas"]
            expected = schemas[schema_name].get("xml", {}).get("name") or schemas["EmployeeInput"]["xml"]["name"]
            assert ET.fromstring(body).tag == expected
