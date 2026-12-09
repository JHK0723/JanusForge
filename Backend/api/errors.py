"""Error envelope and handlers (Contract.md section 7).

Every error response has the shape
``{"error": {"code": "<snake_case>", "message": "...", "request_id": "..."}}``.
"""

from __future__ import annotations

from typing import Literal

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.exceptions import HTTPException as StarletteHTTPException

from Backend.api.request_id import get_request_id

ErrorCode = Literal[
    "unauthorized",
    "forbidden",
    "not_found",
    "validation_error",
    "stale_attempt",
    "lease_lost",
    "cap_reached",
    "rate_limited",
    "internal",
]

_STATUS_TO_CODE: dict[int, ErrorCode] = {
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "not_found",
    422: "validation_error",
    429: "rate_limited",
}


class ErrorBody(BaseModel):
    code: ErrorCode
    message: str
    request_id: str


class ErrorResponse(BaseModel):
    error: ErrorBody


class ApiError(Exception):
    """Raise from an endpoint to return a contract error."""

    def __init__(self, status_code: int, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def error_response(
    request: Request, status_code: int, code: ErrorCode, message: str
) -> JSONResponse:
    body = ErrorResponse(
        error=ErrorBody(code=code, message=message, request_id=get_request_id(request))
    )
    return JSONResponse(status_code=status_code, content=body.model_dump())


def _validation_message(exc: RequestValidationError) -> str:
    parts = []
    for err in exc.errors()[:5]:
        loc = ".".join(str(p) for p in err.get("loc", ()) if p != "body")
        parts.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
    return "; ".join(parts) or "invalid request"


def install_error_handlers(app: FastAPI) -> None:
    async def handle_api_error(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, ApiError)
        return error_response(request, exc.status_code, exc.code, exc.message)

    async def handle_validation(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, RequestValidationError)
        return error_response(request, 422, "validation_error", _validation_message(exc))

    async def handle_http(request: Request, exc: Exception) -> JSONResponse:
        assert isinstance(exc, StarletteHTTPException)
        code = _STATUS_TO_CODE.get(exc.status_code, "internal")
        return error_response(request, exc.status_code, code, str(exc.detail))

    async def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        return error_response(request, 500, "internal", "internal error")

    app.add_exception_handler(ApiError, handle_api_error)
    app.add_exception_handler(RequestValidationError, handle_validation)
    app.add_exception_handler(StarletteHTTPException, handle_http)
    app.add_exception_handler(Exception, handle_unexpected)


# Fixed wording, so the generated spec does not depend on the Python version
# (http.HTTPStatus renamed 422 from "Unprocessable Entity" in Python 3.13).
_STATUS_DESCRIPTIONS: dict[int, str] = {
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    409: "Conflict",
    413: "Content Too Large",
    422: "Unprocessable Content",
    429: "Too Many Requests",
    500: "Internal Server Error",
    503: "Service Unavailable",
}


def error_responses(*status_codes: int) -> dict[int | str, dict[str, object]]:
    """OpenAPI ``responses=`` entry documenting the error envelope."""
    return {
        code: {"model": ErrorResponse, "description": _STATUS_DESCRIPTIONS[code]}
        for code in status_codes
    }
