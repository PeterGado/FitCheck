"""Refuse oversized request bodies before they are parsed.

FastAPI reads and parses the whole multipart body before the route runs, so the
route's own `MAX_CV_BYTES` check can only refuse bytes that have already
arrived (and, past 1 MB, been spooled to a temporary file). This middleware
answers 413 first, so an oversized upload costs the client's bandwidth and
nothing else.

Two paths: a `Content-Length` over the limit is refused without reading the
body at all; a body with no usable length is counted as it streams and refused
the moment it crosses the limit.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.api.errors import error_response

logger = logging.getLogger(__name__)


def _declared_length(scope: Scope) -> int | None:
    """The Content-Length header, if it parses."""
    for key, value in scope.get("headers", []):
        if key == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


class BodySizeLimitMiddleware:
    """ASGI middleware: answer 413 once the body exceeds `max_bytes()`."""

    def __init__(self, app: ASGIApp, max_bytes: Callable[[], int]) -> None:
        self.app = app
        # A callable, not a number, so settings changes take effect per request.
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = self.max_bytes()
        declared = _declared_length(scope)

        if declared is not None and declared <= limit:
            await self.app(scope, receive, send)
            return

        if declared is not None:
            logger.info("body rejected by content-length bytes=%s limit=%s", declared, limit)
            await self._reject(scope, receive, send, limit)
            return

        received = 0
        rejected = False

        async def limited_receive() -> Message:
            nonlocal received, rejected
            message = await receive()
            if message["type"] == "http.request" and not rejected:
                received += len(message.get("body", b""))
                if received > limit:
                    rejected = True
                    logger.info("body rejected while streaming bytes=%s limit=%s", received, limit)
                    await self._reject(scope, receive, send, limit)
                    # Stop the parser: there is nothing left worth reading.
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            if rejected:
                return  # already answered; drop whatever the parser sends back
            await send(message)

        await self.app(scope, limited_receive, guarded_send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send, limit: int) -> None:
        response = error_response(
            Request(scope, receive),
            "file_too_large",
            f"The request is larger than {limit / 1_000_000:.1f} MB.",
            hint="Upload a smaller CV or paste a shorter description.",
        )
        await response(scope, receive, send)
