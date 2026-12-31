"""One shape for every error, the Knowledge Hub's (its app/problems.py), so that one client reads both:

    {"detail": ..., "problem": {"error": "a sentence for a person", "code": "forbidden", "field": "..."}}

Clients decide from `code`, never from the English text.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

BY_STATUS = {
    400: "invalid", 401: "unauthenticated", 403: "forbidden", 404: "not_found", 405: "invalid", 409: "conflict",
    410: "gone", 412: "stale", 413: "too_large", 415: "invalid", 422: "invalid", 429: "rate_limited", 503: "unavailable",
}
DEFAULT = {
    401: "Sign in again.", 403: "You are not allowed to do this.", 404: "Not found.", 413: "Too large.",
    409: "This conflicts with the current state.", 429: "Too many requests. Try again shortly.",
}


def refuse(status: int, error: str, code: Optional[str] = None, field: Optional[str] = None,
           headers: Optional[dict] = None) -> HTTPException:
    detail: dict = {"error": error}
    if code:
        detail["code"] = code
    if field:
        detail["field"] = field
    return HTTPException(status_code=status, detail=detail, headers=headers)


def problem(status: int, detail: Any) -> dict:
    out: dict = {"code": BY_STATUS.get(status, "server_error" if status >= 500 else "invalid")}
    message = None
    if isinstance(detail, str):
        message = detail
    elif isinstance(detail, dict):
        message = detail.get("error")
        out.update({k: detail[k] for k in ("code", "field", "current") if detail.get(k) is not None})
    out["error"] = message or DEFAULT.get(status, "The request failed.")
    return out


async def _http(request: Request, exc: StarletteHTTPException):
    return JSONResponse(status_code=exc.status_code, headers=getattr(exc, "headers", None),
                        content={"detail": exc.detail, "problem": problem(exc.status_code, exc.detail)})


async def _validation(request: Request, exc: RequestValidationError):
    # What was sent is left out: a message's text does not belong in an error report.
    errors = [{k: v for k, v in e.items() if k in ("loc", "msg", "type")} for e in jsonable_encoder(exc.errors())]
    first = errors[0] if errors else {}
    where = ".".join(str(p) for p in first.get("loc", ()) if p not in ("body", "query", "path", "header"))
    body = {"error": first.get("msg", "The request is not valid."), "code": "invalid"}
    if where:
        body["field"] = where
    return JSONResponse(status_code=422, content={"detail": errors, "problem": body})


def install(app) -> None:
    app.add_exception_handler(StarletteHTTPException, _http)
    app.add_exception_handler(RequestValidationError, _validation)
