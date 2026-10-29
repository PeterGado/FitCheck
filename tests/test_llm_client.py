"""Tests for app.services.llm_client (no network calls)."""

import logging

import pytest
from pydantic import BaseModel

from app.services.llm_client import (
    GoogleGenAIClient,
    LLMError,
    _extract_json,
    is_retryable,
)


class Answer(BaseModel):
    value: int


class ScriptedClient(GoogleGenAIClient):
    """GoogleGenAIClient whose provider call returns scripted strings."""

    def __init__(self, *outputs: object, **kwargs):
        kwargs.setdefault("api_key", "test-key")
        kwargs.setdefault("backoff", 0.0)
        super().__init__(**kwargs)
        self.outputs = list(outputs)
        self.calls = 0

    async def _call(self, system: str, user: str, schema: type) -> str:
        self.calls += 1
        if not self.outputs:
            raise AssertionError("ran out of scripted outputs")
        output = self.outputs.pop(0)
        if isinstance(output, Exception):
            raise output
        return output


# ─── JSON extraction ────────────────────────────────────────────────────────

def test_extract_json_plain():
    assert _extract_json('{"value": 1}') == '{"value": 1}'


def test_extract_json_from_markdown_fence():
    raw = '```json\n{"value": 1}\n```'
    assert _extract_json(raw) == '{"value": 1}'


def test_extract_json_ignores_surrounding_prose():
    raw = 'Here is the result:\n{"value": 1}\nHope that helps!'
    assert _extract_json(raw).startswith('{"value": 1}')


def test_extract_json_handles_nested_objects_and_strings():
    raw = '{"a": {"b": "brace } inside string"}, "c": [1, 2]}'
    assert _extract_json(raw) == raw


def test_extract_json_without_json_returns_input():
    assert _extract_json("no json here") == "no json here"


# ─── generate() ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_generate_returns_validated_model():
    client = ScriptedClient('{"value": 7}')
    result = await client.generate("system", "user", Answer)
    assert isinstance(result, Answer)
    assert result.value == 7


@pytest.mark.asyncio
async def test_generate_retries_after_invalid_json():
    client = ScriptedClient("not json", '{"value": 3}')
    result = await client.generate("system", "user", Answer)
    assert result.value == 3
    assert client.calls == 2


@pytest.mark.asyncio
async def test_generate_retries_after_schema_violation():
    client = ScriptedClient('{"value": "abc"}', '{"value": 4}')
    result = await client.generate("system", "user", Answer)
    assert result.value == 4
    assert client.calls == 2


@pytest.mark.asyncio
async def test_generate_raises_after_exhausting_retries():
    client = ScriptedClient("bad", "still bad", "bad again")
    with pytest.raises(LLMError):
        await client.generate("system", "user", Answer)
    assert client.calls == 3


@pytest.mark.asyncio
async def test_generate_retries_provider_errors():
    client = ScriptedClient(RuntimeError("503"), '{"value": 9}')
    result = await client.generate("system", "user", Answer)
    assert result.value == 9


@pytest.mark.asyncio
async def test_generate_times_out():
    class SlowClient(ScriptedClient):
        async def _call(self, system: str, user: str, schema: type) -> str:
            import asyncio

            await asyncio.sleep(0.2)
            return '{"value": 1}'

    client = SlowClient(timeout=0.01, max_retries=0)
    with pytest.raises(LLMError):
        await client.generate("system", "user", Answer)


class ProviderError(Exception):
    def __init__(self, code: int):
        super().__init__(f"status {code}")
        self.code = code


# ─── Errors carry a type, not the text ──────────────────────────────────────


@pytest.mark.asyncio
async def test_provider_error_text_is_neither_logged_nor_returned(caplog):
    class EchoClient(GoogleGenAIClient):
        async def _call(self, system: str, user: str, schema: type) -> str:
            raise RuntimeError("prompt was MY SECRET CV TEXT")

    client = EchoClient(api_key="test-key", max_retries=0, backoff=0.0)

    with caplog.at_level(logging.WARNING, logger="app"):
        with pytest.raises(LLMError) as excinfo:
            await client.generate("system", "user", Answer)

    assert "MY SECRET" not in str(excinfo.value)
    assert "MY SECRET" not in caplog.text
    assert "RuntimeError" in caplog.text


@pytest.mark.asyncio
async def test_invalid_output_does_not_log_the_model_text(caplog):
    class WrongTypeClient(GoogleGenAIClient):
        async def _call(self, system: str, user: str, schema: type) -> str:
            # Right JSON, wrong type: Pydantic quotes the value back.
            return '{"value": "MY SECRET CV TEXT"}'

    client = WrongTypeClient(api_key="test-key", max_retries=0, backoff=0.0)

    with caplog.at_level(logging.WARNING, logger="app"):
        with pytest.raises(LLMError):
            await client.generate("system", "user", Answer)

    assert "MY SECRET" not in caplog.text
    assert "ValidationError" in caplog.text


def test_backoff_grows_and_caps():
    client = GoogleGenAIClient(api_key="test-key", backoff=1.0)
    assert client._delay(0) == 1.0
    assert client._delay(1) == 2.0
    assert client._delay(10) == 8.0


def test_is_retryable_classifies_status_codes():
    assert is_retryable(ProviderError(429))
    assert is_retryable(ProviderError(503))
    assert not is_retryable(ProviderError(401))
    assert not is_retryable(ProviderError(404))
    # Unknown shapes are retried, so library hiccups still get another chance.
    assert is_retryable(RuntimeError("boom"))


@pytest.mark.asyncio
async def test_permanent_error_is_not_retried():
    client = ScriptedClient(ProviderError(404), '{"value": 1}')
    with pytest.raises(LLMError):
        await client.generate("system", "user", Answer)
    assert client.calls == 1


@pytest.mark.asyncio
async def test_retryable_error_is_retried():
    client = ScriptedClient(ProviderError(503), '{"value": 2}')
    result = await client.generate("system", "user", Answer)
    assert result.value == 2
    assert client.calls == 2


@pytest.mark.asyncio
async def test_missing_api_key_raises_llm_error(monkeypatch):
    from app.services import llm_client as module

    monkeypatch.setattr(module.settings, "LLM_API_KEY", None)
    client = GoogleGenAIClient(api_key=None)
    with pytest.raises(LLMError) as excinfo:
        await client.generate("system", "user", Answer)
    assert "API key" in str(excinfo.value)
