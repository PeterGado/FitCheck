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

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.MULTILINE)


class LLMError(Exception):
    """Raised when the LLM fails to produce valid structured output."""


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
    ):
        self.model = model or settings.LLM_MODEL
        self.api_key = api_key or settings.LLM_API_KEY
        self.timeout = timeout
        self.max_retries = max_retries
        self._client: genai.Client | None = None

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
                    exc,
                )
            except TimeoutError as exc:
                last_error = exc
                logger.warning(
                    "LLM timeout attempt=%s model=%s", attempt + 1, self.model
                )
            except Exception as exc:  # provider/SDK errors
                last_error = exc
                logger.warning(
                    "LLM call failed attempt=%s model=%s error=%s",
                    attempt + 1,
                    self.model,
                    exc,
                )

        raise LLMError(
            f"LLM generation failed after {1 + self.max_retries} attempts: {last_error}"
        ) from last_error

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
