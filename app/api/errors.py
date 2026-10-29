"""The one error shape the API returns (see 05_BACKEND_SCHEMA.md section 4).

Lives outside `routes.py` so middleware can answer with the same payload.
"""

from __future__ import annotations

import re
import uuid

from fastapi import Request
from fastapi.responses import JSONResponse

# Error code -> HTTP status, per 05_BACKEND_SCHEMA.md section 4.
STATUS_BY_CODE: dict[str, int] = {
    "invalid_input": 422,
    "unsafe_url": 400,
    "page_unreadable": 422,
    "not_single_posting": 422,
    "cv_unreadable": 422,
    "file_too_large": 413,
    "rate_limited": 429,
    "analysis_failed": 502,
    "internal_error": 500,
}

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def request_id_for(request: Request) -> str:
    """Return this request's ID, creating one if middleware hasn't."""
    existing = getattr(request.state, "request_id", None)
    if existing:
        return existing
    incoming = request.headers.get("x-request-id", "")
    request_id = incoming if _REQUEST_ID_RE.match(incoming) else uuid.uuid4().hex
    request.state.request_id = request_id
    return request_id


def error_response(
    request: Request,
    code: str,
    message: str,
    hint: str | None = None,
) -> JSONResponse:
    """Build the documented error payload for `code`."""
    status = STATUS_BY_CODE.get(code)
    if status is None:  # Never surface an undocumented code.
        code, status = "internal_error", 500
    return JSONResponse(
        status_code=status,
        content={
            "code": code,
            "message": message,
            "hint": hint,
            "request_id": request_id_for(request),
        },
    )
