"""Domain model and validation for the employees resource."""
import hashlib
import json
import math
import uuid

from common.timeutil import utc_iso

# JSON field name -> python type of the value. These fields can be written.
EDITABLE_FIELDS = {
    "firstName": str,
    "lastName": str,
    "department": str,
    "position": str,
    "salary": float,
    "email": str,
}
REQUIRED_FIELDS = ("firstName", "lastName", "department", "position", "salary")
MAX_TEXT = 200
MESSAGE_TYPE = "EmployeeUpdated"
SCHEMA_VERSION = 1


class ValidationError(Exception):
    def __init__(self, details: list[str]):
        super().__init__("; ".join(details))
        self.details = details


class NotFound(Exception):
    pass


class IdempotencyConflict(Exception):
    """The same Idempotency-Key was reused with a different request body."""


class DependencyUnavailable(Exception):
    """The storage behind the node is temporarily unavailable."""


def parse_id(value, field: str = "id") -> int:
    if isinstance(value, bool):
        raise ValidationError([f"{field} must be a positive integer"])
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValidationError([f"{field} must be a positive integer"]) from None
    if number < 1 or (isinstance(value, float) and not value.is_integer()):
        raise ValidationError([f"{field} must be a positive integer"])
    return number


def _coerce(field: str, value):
    kind = EDITABLE_FIELDS[field]
    if field == "email":
        if value is None or value == "":
            return None
        if not isinstance(value, str) or "@" not in value or len(value) > MAX_TEXT:
            raise ValidationError(["email must be a valid e-mail address"])
        return value.strip()
    if kind is str:
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT:
            raise ValidationError([f"{field} must be a non-empty string of at most {MAX_TEXT} characters"])
        return value.strip()
    # salary
    if isinstance(value, bool):
        raise ValidationError(["salary must be a number >= 0"])
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValidationError(["salary must be a number >= 0"]) from None
    if not math.isfinite(number) or number < 0 or number >= 1e10:
        raise ValidationError(["salary must be a number >= 0"])
    return round(number, 2)


def validate_employee(data: dict) -> dict:
    """Validate a full employee (PUT). Unknown fields are ignored (tolerant reader)."""
    errors: list[str] = []
    result: dict = {}
    try:
        result["id"] = parse_id(data.get("id"))
    except ValidationError as exc:
        errors.extend(exc.details)
    for field in EDITABLE_FIELDS:
        if field not in data or data[field] is None:
            if field in REQUIRED_FIELDS:
                errors.append(f"{field} is required")
            else:
                result[field] = None
            continue
        try:
            result[field] = _coerce(field, data[field])
        except ValidationError as exc:
            errors.extend(exc.details)
    if errors:
        raise ValidationError(errors)
    return result


def validate_update(data: dict) -> tuple[int, dict]:
    """Validate a partial modification (POST /v1/updates/employees)."""
    employee_id = parse_id(data.get("id"))
    changes = data.get("changes")
    if not isinstance(changes, dict) or not changes:
        raise ValidationError(["changes must be a non-empty object"])
    unknown = sorted(set(changes) - set(EDITABLE_FIELDS))
    if unknown:
        raise ValidationError([f"field cannot be changed: {name}" for name in unknown])
    clean = {}
    errors: list[str] = []
    for field, value in changes.items():
        if value is None and field in REQUIRED_FIELDS:
            errors.append(f"{field} cannot be null")
            continue
        try:
            clean[field] = _coerce(field, value)
        except ValidationError as exc:
            errors.extend(exc.details)
    if errors:
        raise ValidationError(errors)
    return employee_id, clean


def request_hash(employee_id: int, changes: dict) -> str:
    canonical = json.dumps({"id": employee_id, "changes": changes}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def make_event(seq: int, employee_id: int, changes: dict, version: int, correlation_id: str,
               message_id: str | None = None, occurred_at: str | None = None) -> dict:
    """Build the EmployeeUpdated message (contracts/schemas/message-envelope-v1.schema.json)."""
    return {
        "messageId": message_id or str(uuid.uuid4()),
        "correlationId": correlation_id,
        "messageType": MESSAGE_TYPE,
        "schemaVersion": SCHEMA_VERSION,
        "occurredAt": occurred_at or utc_iso(),
        "payload": {
            "seq": seq,
            "employeeId": employee_id,
            "changes": changes,
            "version": version,
        },
    }
