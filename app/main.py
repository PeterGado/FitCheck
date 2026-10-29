"""FastAPI application: request IDs, abuse limits, error mapping, routes."""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from app.api.body_limit import BodySizeLimitMiddleware
from app.api.errors import error_response, request_id_for
from app.api.routes import limiter, router
from app.config import settings

logger = logging.getLogger(__name__)

# Uvicorn configures its own loggers only, so the app's INFO logs (request ID,
# stage duration, error code) are dropped without this. No content is logged.
logging.basicConfig(
    level=settings.LOG_LEVEL.upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

app = FastAPI(title="FitCheck", version="0.1.0")
app.include_router(router)
app.state.limiter = limiter

# Ordered deliberately: add_middleware inserts at the front, so the layer added
# last ends up outermost. The body limit is added first (innermost of the two)
# and the request ID second, so a 413 still carries X-Request-ID.
# Built from MAX_CV_BYTES and MAX_JOB_TEXT_CHARS, so it cannot drift below them.
app.add_middleware(BodySizeLimitMiddleware, max_bytes=lambda: settings.max_request_bytes)


@app.middleware("http")
async def attach_request_id(request: Request, call_next):
    """Give every request an ID that appears in logs and error responses."""
    request_id = request_id_for(request)
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    return response


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Return the documented error shape instead of FastAPI's `detail` payload."""
    return error_response(
        request,
        "invalid_input",
        "The request is missing required fields or has invalid values.",
        hint="Send a CV file and exactly one of job_url or job_text.",
    )


@app.exception_handler(RateLimitExceeded)
async def too_many_requests(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    """Return the documented rate_limited payload, not slowapi's default."""
    logger.info("rate limited request_id=%s", request_id_for(request))
    return error_response(
        request,
        "rate_limited",
        f"Too many analyses from this address. Limit: {settings.RATE_LIMIT}.",
        hint="Wait a minute and try again.",
    )


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    return {"status": "ok"}
