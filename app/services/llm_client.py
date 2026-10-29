"""LLM client layer.

Defines the `LLMClient` protocol used by the analyzer, plus a Google GenAI
implementation. The protocol keeps the pipeline testable with a fake client.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Protocol, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel

from app.config import settings

logger = logging.getLogger(__name__)

ModelT = TypeVar("ModelT", bound=BaseModel)

# How long a single provider call may take.
DEFAULT_TIMEOUT = 30.0
# Extra attempts after the first failure (so at most 3 calls total).
DEFAULT_RETRIES = 2
# Base delay for exponential backoff between retryable attempts.
DEFAULT_BACKOFF = 1.0
MAX_BACKOFF = 8.0

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.MULTILINE)


class LLMError(Exception):
    """Raised when the LLM fails to produce valid structured output."""


RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


def describe_error(exc: BaseException) -> str:
    """Type and HTTP status, never the text.

    Exception messages must not be logged or returned: provider errors can
    echo the prompt, and Pydantic validation errors quote the offending value
    (`input_value=...`), which is model output quoting the CV. Type plus status
    is enough to diagnose a failure from the logs alone.
    """
    status = getattr(exc, "code", None)
    name = type(exc).__name__
    return f"{name}(status={status})" if isinstance(status, int) else name


def is_retryable(exc: Exception) -> bool:
    """Whether retrying could plausibly succeed.

    Provider errors carry an HTTP status in `.code`; a 404 for a retired model
    or a 401 for a bad key is permanent. Unknown errors are treated as
    retryable so transient library failures still get another chance.
    """
    status = getattr(exc, "code", None)
    if isinstance(status, int):
        return status in RETRYABLE_STATUS
    return True


class LLMClient(Protocol):
    """Anything that can turn prompts into a validated Pydantic model."""

    async def generate(self, system: str, user: str, schema: type[ModelT]) -> ModelT:
        """Generate structured output validated against `schema`.

        Raises LLMError after exhausting retries.
        """
        ...  # pragma: no cover


def _extract_json(text: str) -> str:
    """Pull a JSON object/array out of model output.

    Handles markdown fences and any leading/trailing prose by locating the
    first balanced {...} or [...] block.
    """
    stripped = _FENCE_RE.sub("", text).strip()
    start = None
    for i, ch in enumerate(stripped):
        if ch in "{[":
            start = i
            break
    if start is None:
        return stripped

    depth = 0
    in_string = False
    escaped = False
    for j in range(start, len(stripped)):
        ch = stripped[j]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return stripped[start : j + 1]
    return stripped[start:]


class GoogleGenAIClient:
    """Google GenAI (Gemini) implementation with JSON structured output."""

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_RETRIES,
        backoff: float = DEFAULT_BACKOFF,
        max_concurrency: int | None = None,
    ):
        self.model = model or settings.LLM_MODEL
        self.api_key = api_key or settings.LLM_API_KEY
        self.timeout = timeout
        self.max_retries = max_retries
        self.backoff = backoff
        self.max_concurrency = max_concurrency or settings.MAX_CONCURRENT_LLM_CALLS
        self._client: genai.Client | None = None
        self._slots: asyncio.Semaphore | None = None
        self._slots_loop: asyncio.AbstractEventLoop | None = None

    @property
    def client(self) -> genai.Client:
        """Create the provider client on first use.

        Deferring this keeps importing the module free of credential errors.
        """
        if self._client is None:
            if not self.api_key:
                raise LLMError(
                    "No LLM API key configured. Set FITCHECK_LLM_API_KEY."
                )
            self._client = genai.Client(api_key=self.api_key)
        return self._client

    async def generate(self, system: str, user: str, schema: type[ModelT]) -> ModelT:
        last_error: Exception | None = None

        for attempt in range(1 + self.max_retries):
            try:
                # Queue for a slot outside the timeout, so a wait for capacity is
                # not reported as a slow provider. The slot is released between
                # attempts: a retry must not keep other requests queued.
                async with self._semaphore():
                    text = await asyncio.wait_for(
                        self._call(system, user, schema), timeout=self.timeout
                    )
                result = schema.model_validate(json.loads(_extract_json(text)))
                logger.info(
                    "LLM generate ok attempt=%s model=%s", attempt + 1, self.model
                )
                return result
            except LLMError:
                raise
            except (ValueError, json.JSONDecodeError) as exc:
                last_error = exc
                logger.warning(
                    "LLM output invalid attempt=%s model=%s error=%s",
                    attempt + 1,
                    self.model,
                    describe_error(exc),
                )
            except TimeoutError as exc:
                last_error = exc
                logger.warning(
                    "LLM timeout attempt=%s model=%s", attempt + 1, self.model
                )
            except Exception as exc:  # provider/SDK errors
                if not is_retryable(exc):
                    # Permanent failures (bad model id, auth, bad request) will
                    # fail identically next time; retrying only burns quota.
                    logger.error(
                        "LLM call failed permanently model=%s error=%s",
                        self.model,
                        describe_error(exc),
                    )
                    raise LLMError(
                        "The model provider rejected the request."
                    ) from exc
                last_error = exc
                logger.warning(
                    "LLM call failed attempt=%s model=%s error=%s",
                    attempt + 1,
                    self.model,
                    describe_error(exc),
                )

            if attempt < self.max_retries:
                # Rate limits and overloaded models clear in seconds; retrying
                # immediately just spends the remaining attempts on the same 429.
                delay = self._delay(attempt)
                logger.info("retrying model=%s in %.1fs", self.model, delay)
                await asyncio.sleep(delay)

        raise LLMError(
            "The model did not return a usable answer after "
            f"{1 + self.max_retries} attempts."
        ) from last_error

    def _delay(self, attempt: int) -> float:
        """Exponential backoff for the next attempt."""
        return min(self.backoff * (2**attempt), MAX_BACKOFF)

    def _semaphore(self) -> asyncio.Semaphore:
        """Concurrency slots for the running event loop.

        Created on first use and rebuilt if the loop changes, so constructing a
        client at import time (or reusing one across test loops) is safe.
        """
        loop = asyncio.get_running_loop()
        if self._slots is None or self._slots_loop is not loop:
            self._slots = asyncio.Semaphore(self.max_concurrency)
            self._slots_loop = loop
        return self._slots

    async def _call(self, system: str, user: str, schema: type[ModelT]) -> str:
        """One provider call; returns raw response text."""
        response = await self.client.aio.models.generate_content(
            model=self.model,
            contents=user,
            config=types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_schema=schema,
                temperature=0.0,
            ),
        )
        text = getattr(response, "text", None)
        if not text:
            raise ValueError("Empty response from LLM")
        return text


_default_client: GoogleGenAIClient | None = None


def get_default_client() -> GoogleGenAIClient:
    """Process-wide default client (created lazily)."""
    global _default_client
    if _default_client is None:
        _default_client = GoogleGenAIClient()
    return _default_client
