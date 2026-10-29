"""FastAPI application: request IDs, error mapping, routes."""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.routes import error_response, request_id_for, router
from app.config import settings

# Uvicorn configures its own loggers only, so the app's INFO logs (request ID,
# stage duration, error code) are dropped without this. No content is logged.
logging.basicConfig(
    level=settings.LOG_LEVEL.upper(),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

app = FastAPI(title="FitCheck", version="0.1.0")
app.include_router(router)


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


@app.get("/health", tags=["health"])
async def health() -> dict[str, str]:
    return {"status": "ok"}
