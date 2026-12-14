"""Correlation ID handling: every external request gets a stable identifier."""
import re
import uuid

HEADER = "X-Correlation-ID"
_VALID = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")


def ensure_correlation_id(value: str | None) -> str:
    """Keep a well-formed incoming correlation ID, otherwise create a new one.

    Malformed values are replaced (not echoed back) so that a client cannot
    inject arbitrary text into our logs.
    """
    if value and _VALID.match(value):
        return value
    return str(uuid.uuid4())
