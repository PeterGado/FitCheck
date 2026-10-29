"""HTTP routes (see 05_BACKEND_SCHEMA.md).

All failures return the same `ErrorResponse` shape: code, message, hint and
`request_id`. Request content is never logged.
"""

from __future__ import annotations

import logging
import time
import traceback
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse
from slowapi import Limiter
from slowapi.util import get_remote_address

from app.api.errors import error_response, request_id_for
from app.config import settings
from app.schemas.analysis import Analysis
from app.services.analyzer import AnalysisError, run_analysis

logger = logging.getLogger(__name__)

router = APIRouter()


def _call_path(exc: BaseException) -> str:
    """`file:line:function` for each frame, without source text.

    `traceback.format_tb` includes the offending source line, which in this
    codebase can embed a literal or a message; frames alone locate the failure.
    """
    frames = traceback.extract_tb(exc.__traceback__)
    return " <- ".join(
        f"{Path(frame.filename).name}:{frame.lineno}:{frame.name}" for frame in frames
    ) or "unknown"

# Per-client rate limiting. `key_func` is the socket peer; behind a proxy run
# uvicorn with --proxy-headers so the peer reflects X-Forwarded-For, otherwise
# every user shares the proxy's bucket (DECISIONS.md 013).
limiter = Limiter(key_func=get_remote_address, storage_uri="memory://")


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
@limiter.limit(settings.RATE_LIMIT)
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

    # Second layer: the body-limit middleware has already refused anything over
    # the whole-request cap (413), so this only catches a CV that is under that
    # cap but over its own limit.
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
    except Exception as exc:
        # Never echo the exception text or request content to the client, and do
        # not log it either: a library error can quote the CV or posting. Frames
        # are enough to find the failure; the source line and message are not.
        logger.error(
            "analyze failed request_id=%s error_type=%s where=%s",
            request_id,
            type(exc).__name__,
            _call_path(exc),
        )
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
