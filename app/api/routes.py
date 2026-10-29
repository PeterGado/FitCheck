"""HTTP routes (see 05_BACKEND_SCHEMA.md).

All failures return the same `ErrorResponse` shape: code, message, hint and
`request_id`. Request content is never logged.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse

from app.config import settings
from app.schemas.analysis import Analysis
from app.services.analyzer import AnalysisError, run_analysis

logger = logging.getLogger(__name__)

router = APIRouter()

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


@router.post(
    "/analyze",
    response_model=Analysis,
    summary="Analyse a CV against a job posting",
    responses={
        400: {"description": "Unsafe or disallowed URL (unsafe_url)"},
        413: {"description": "CV over the size limit (file_too_large)"},
        422: {"description": "Invalid input, unreadable page/CV, or not a single posting"},
        429: {"description": "Rate limited"},
        502: {"description": "LLM failed or returned invalid output"},
    },
)
async def analyze(
    request: Request,
    cv: Annotated[UploadFile, File(description="CV as DOCX or text-based PDF")],
    job_url: Annotated[str | None, Form(description="Link to a single job posting")] = None,
    job_text: Annotated[str | None, Form(description="Pasted job description")] = None,
) -> Analysis | JSONResponse:
    started = time.perf_counter()
    request_id = request_id_for(request)

    # Empty form fields arrive as "", which is not the same as "not provided".
    job_url = (job_url or "").strip() or None
    job_text = (job_text or "").strip() or None

    if (job_url is None) == (job_text is None):
        return error_response(
            request,
            "invalid_input",
            "Provide exactly one of job_url or job_text.",
            hint="Paste the job description or supply a link, not both.",
        )

    if job_text is not None and len(job_text) > settings.MAX_JOB_TEXT_CHARS:
        return error_response(
            request,
            "invalid_input",
            f"The job description is longer than {settings.MAX_JOB_TEXT_CHARS:,} characters.",
            hint="Paste only the relevant part of the posting.",
        )

    # Read one byte past the limit so oversized uploads are detected without
    # buffering them in full.
    cv_bytes = await cv.read(settings.MAX_CV_BYTES + 1)
    if len(cv_bytes) > settings.MAX_CV_BYTES:
        return error_response(
            request,
            "file_too_large",
            f"The CV is larger than {settings.MAX_CV_BYTES / 1_000_000:.1f} MB.",
            hint="Upload a smaller file.",
        )

    try:
        analysis = await run_analysis(
            cv_bytes,
            cv.filename or "cv",
            job_url=job_url,
            job_text=job_text,
        )
    except AnalysisError as exc:
        logger.info("analyze rejected code=%s request_id=%s", exc.code, request_id)
        return error_response(request, exc.code, exc.message, exc.hint)
    except Exception:
        # Never echo the exception text or request content to the client.
        logger.exception("analyze failed request_id=%s", request_id)
        return error_response(
            request,
            "internal_error",
            "Something went wrong on our side.",
            hint="Try again in a moment.",
        )
    finally:
        logger.info(
            "analyze handled request_id=%s duration_ms=%d",
            request_id,
            (time.perf_counter() - started) * 1000,
        )

    return analysis
