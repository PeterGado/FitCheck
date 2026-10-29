"""Abuse-case tests: oversized bodies, floods, concurrency, log content.

All offline. The fake `LLMClient` keeps these cheap enough to run on every
change, which is the point: these are the limits that only matter in production.
"""

import asyncio
import json
import logging
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

from app.config import settings
from app.main import app
from app.schemas.analysis import Analysis
from app.schemas.job import JobPosting, JobRequirement, PageType
from app.services.llm_client import GoogleGenAIClient, LLMError

GOOD_CV = Path("tests/fixtures/good_cv.docx").read_bytes()

JOB_TEXT = (
    "Data Analyst at Example Co. You will produce weekly sales reports and "
    "write SQL queries. Requirements: SQL, Power BI, stakeholder communication."
)


class FakeClient:
    """Returns canned responses in call order."""

    def __init__(self, *responses: object):
        self.responses = list(responses)

    async def generate(self, system: str, user: str, schema: type):
        if not self.responses:
            raise AssertionError("FakeClient ran out of responses")
        return self.responses.pop(0)


def ok_responses() -> FakeClient:
    posting = JobPosting(
        page_type=PageType.single_posting,
        title="Data Analyst",
        company="Example Co",
        requirements=[JobRequirement(text="SQL")],
    )
    return FakeClient(
        posting,
        Analysis(
            job_title="Data Analyst",
            company="Example Co",
            matched=[],
            gaps=[],
            rewrites=[],
            match_score=None,
        ),
    )


class Counting:
    """ASGI wrapper that counts body bytes the app actually pulls from receive."""

    def __init__(self, asgi_app, counter: dict[str, int]):
        self.app = asgi_app
        self.counter = counter

    async def __call__(self, scope, receive, send):
        async def counting_receive():
            message = await receive()
            if message["type"] == "http.request":
                self.counter["bytes"] += len(message.get("body", b""))
            return message

        await self.app(scope, counting_receive, send)


def multipart(limit_bytes: int, filename: str = "cv.docx") -> tuple[bytes, str]:
    """A multipart body whose CV part is `limit_bytes` of junk."""
    request = httpx.Request(
        "POST",
        "http://test/analyze",
        files={"cv": (filename, b"x" * limit_bytes)},
        data={"job_text": JOB_TEXT},
    )
    return request.read(), request.headers["content-type"]


# ─── Body size limit (enforced before parsing) ───────────────────────────────


@pytest.mark.asyncio
async def test_declared_oversize_body_is_refused_without_being_read(monkeypatch):
    monkeypatch.setattr(settings, "MAX_CV_BYTES", 1_000)
    body, content_type = multipart(2_000_000)
    counter = {"bytes": 0}

    transport = httpx.ASGITransport(app=Counting(app, counter))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/analyze",
            content=body,
            headers={"content-type": content_type},
        )

    assert response.status_code == 413
    payload = response.json()
    assert payload["code"] == "file_too_large"
    assert payload["hint"]
    assert payload["request_id"] == response.headers["X-Request-ID"]
    # The whole point: 2 MB was offered, nothing was pulled off the wire.
    assert counter["bytes"] == 0


@pytest.mark.asyncio
async def test_streamed_body_without_length_is_cut_off_at_the_limit(monkeypatch):
    monkeypatch.setattr(settings, "MAX_CV_BYTES", 1_000)
    body, content_type = multipart(2_000_000)
    chunks = [body[i : i + 65_536] for i in range(0, len(body), 65_536)]
    pending = iter(chunks)
    consumed = {"bytes": 0}

    async def receive():
        chunk = next(pending, None)
        if chunk is None:
            return {"type": "http.request", "body": b"", "more_body": False}
        consumed["bytes"] += len(chunk)
        return {"type": "http.request", "body": chunk, "more_body": True}

    sent = []

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/analyze",
        "raw_path": b"/analyze",
        "query_string": b"",
        "root_path": "",
        # Deliberately no content-length: a lying or chunked client.
        "headers": [(b"content-type", content_type.encode())],
        "client": ("203.0.113.7", 5000),
        "server": ("test", 80),
    }

    await app(scope, receive, send)

    start = [m for m in sent if m["type"] == "http.response.start"]
    assert len(start) == 1, f"expected exactly one response, got {sent}"
    assert start[0]["status"] == 413
    response_body = b"".join(
        m.get("body", b"") for m in sent if m["type"] == "http.response.body"
    )
    payload = json.loads(response_body)
    assert payload["code"] == "file_too_large"
    # It stopped reading well before the client was done sending.
    assert consumed["bytes"] < len(body)


# ─── Rate limiting ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_flood_is_rate_limited_with_the_documented_payload(monkeypatch):
    monkeypatch.setattr("app.services.analyzer.get_default_client", ok_responses)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        statuses = []
        for _ in range(5):
            response = await client.post(
                "/analyze",
                files={"cv": ("good_cv.docx", GOOD_CV)},
                data={"job_text": JOB_TEXT},
            )
            statuses.append(response.status_code)
        blocked = await client.post(
            "/analyze",
            files={"cv": ("good_cv.docx", GOOD_CV)},
            data={"job_text": JOB_TEXT},
        )

    assert statuses == [200] * 5, statuses
    assert blocked.status_code == 429
    payload = blocked.json()
    assert payload["code"] == "rate_limited"
    assert payload["hint"]
    assert payload["request_id"] == blocked.headers["X-Request-ID"]
    assert "5/minute" in payload["message"]


# ─── Concurrency cap ────────────────────────────────────────────────────────


class InFlightClient(GoogleGenAIClient):
    """Records how many provider calls overlap."""

    def __init__(self, *, delay: float, **kwargs):
        kwargs.setdefault("api_key", "test-key")
        super().__init__(**kwargs)
        self.delay = delay
        self.in_flight = 0
        self.peak = 0

    async def _call(self, system: str, user: str, schema: type) -> str:
        self.in_flight += 1
        self.peak = max(self.peak, self.in_flight)
        try:
            await asyncio.sleep(self.delay)
        finally:
            self.in_flight -= 1
        return '{"value": 1}'


class Answer(BaseModel):
    value: int


@pytest.mark.asyncio
async def test_provider_calls_are_capped():
    client = InFlightClient(delay=0.02, max_concurrency=2)

    results = await asyncio.gather(
        *(client.generate("system", "user", Answer) for _ in range(6))
    )

    assert [r.value for r in results] == [1] * 6
    assert client.peak == 2, f"peak concurrency was {client.peak}"


# ─── Logs carry no content ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_unexpected_error_logs_type_and_traceback_but_not_content(
    monkeypatch, caplog
):
    async def boom(*args, **kwargs):
        raise RuntimeError("CV says SECRET-TOKEN")

    monkeypatch.setattr("app.api.routes.run_analysis", boom)

    with caplog.at_level(logging.INFO, logger="app"):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/analyze",
                files={"cv": ("good_cv.docx", GOOD_CV)},
                data={"job_text": JOB_TEXT},
            )

    assert response.status_code == 500
    assert "SECRET-TOKEN" not in caplog.text
    # Still diagnosable: the failure type and frames survive.
    assert "error_type=RuntimeError" in caplog.text
    assert "boom" in caplog.text


@pytest.mark.asyncio
async def test_provider_error_text_never_reaches_the_client(monkeypatch, caplog):
    class EchoingProvider:
        async def generate(self, system: str, user: str, schema: type):
            # What a real provider 400 can look like: it quotes the request.
            raise LLMError("400 INVALID_ARGUMENT: contents: MY SECRET CV TEXT")

    monkeypatch.setattr(
        "app.services.analyzer.get_default_client", lambda: EchoingProvider()
    )

    with caplog.at_level(logging.INFO, logger="app"):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post(
                "/analyze",
                files={"cv": ("good_cv.docx", GOOD_CV)},
                data={"job_text": JOB_TEXT},
            )

    assert response.status_code == 502
    payload = response.json()
    assert payload["code"] == "analysis_failed"
    assert payload["message"] == "The analysis could not be completed."
    assert payload["hint"]
    assert "MY SECRET" not in response.text
    assert "MY SECRET" not in caplog.text
