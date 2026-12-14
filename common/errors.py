"""The error contract shared by the warehouse and the proxy (contracts/schemas/error-v1.schema.json)."""


def error_body(code: str, message: str, correlation_id: str, retryable: bool = False, details=None) -> dict:
    body = {
        "code": code,
        "message": message,
        "correlationId": correlation_id,
        "retryable": retryable,
    }
    if details:
        body["details"] = list(details)
    return {"error": body}
