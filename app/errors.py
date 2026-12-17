from typing import Any

from fastapi import Request


class APIError(Exception):
    """An error with a stable machine-readable code and a safe public message."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        details: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details
        self.headers = headers


def request_id_for(request: Request) -> str:
    return str(getattr(request.state, "request_id", "unknown"))


def error_payload(
    request_id: str,
    code: str,
    message: str,
    details: Any = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    return {"error": error, "request_id": request_id}
