"""Tests for the HTTP layer (app.api.routes / app.main).

Everything runs offline: the pipeline is exercised with a fake LLMClient, and
the only network-shaped case (a link to a private address) is rejected before
any request is made.
"""

from pathlib import Path

import httpx
import pytest
import pytest_asyncio

from app.config import settings
from app.main import app
from app.schemas.analysis import (
    Analysis,
    Gap,
    MatchedRequirement,
    Rewrite,
)
from app.schemas.job import JobPosting, JobRequirement, PageType
from app.services.llm_client import LLMError

GOOD_CV = Path("tests/fixtures/good_cv.docx").read_bytes()

JOB_TEXT = (
    "Data Analyst at Example Co. You will produce weekly sales reports and "
    "write SQL queries. Requirements: SQL, Power BI, stakeholder communication."
)

LISTING_TEXT = (
    "Similar jobs posted recently. Jobs in London. Apply filter to see more. "
    "Job listings updated daily."
)


class FakeClient:
    """Returns canned responses in call order."""

    def __init__(self, *responses: object):
        self.responses = list(responses)
        self.calls: list[type] = []

    async def generate(self, system: str, user: str, schema: type):
        self.calls.append(schema)
        if not self.responses:
            raise AssertionError("FakeClient ran out of responses")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def posting(**overrides) -> JobPosting:
    defaults = dict(
        page_type=PageType.single_posting,
        title="Data Analyst",
        company="Example Co",
        requirements=[
            JobRequirement(text="SQL"),
            JobRequirement(text="Power BI"),
        ],
    )
    defaults.update(overrides)
    return JobPosting(**defaults)


def analysis(**overrides) -> Analysis:
    defaults = dict(
        job_title="Data Analyst",
        company="Example Co",
        matched=[
            MatchedRequirement(
                requirement="SQL",
                evidence_quote="Built scalable microservices, worked with REST APIs",
            ),
            MatchedRequirement(
                requirement="Power BI",
                evidence_quote="Managed a fleet of Kubernetes clusters",  # not in the CV
            ),
        ],
        gaps=[
            Gap(
                requirement="Power BI",
                severity="important",
                suggestion="Do you have Power BI experience?",
            )
        ],
        rewrites=[
            Rewrite(
                original_text="Software Engineer with 5 years of experience",
                suggested_text="Software Engineer with five years building services",
                reason="Tightens wording",
            )
        ],
        match_score=None,
        warnings=[],
    )
    defaults.update(overrides)
    return Analysis(**defaults)


def use_llm(monkeypatch, fake: FakeClient) -> None:
    monkeypatch.setattr("app.services.analyzer.get_default_client", lambda: fake)


@pytest_asyncio.fixture
async def client():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


# ─── Happy path ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_pasted_description_returns_verified_analysis(client, monkeypatch):
    use_llm(monkeypatch, FakeClient(posting(), analysis()))

    response = await client.post(
        "/analyze",
        files={"cv": ("good_cv.docx", GOOD_CV)},
        data={"job_text": JOB_TEXT},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["job_title"] == "Data Analyst"
    # Verification ran: the unverifiable match is gone and reported.
    assert [m["requirement"] for m in body["matched"]] == ["SQL"]
    assert any("removed" in w for w in body["warnings"])
    assert response.headers["X-Request-ID"]


# ─── Input validation ────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        {},
        {"job_url": "https://example.com/job", "job_text": JOB_TEXT},
    ],
)
async def test_requires_exactly_one_job_input(client, data):
    response = await client.post(
        "/analyze",
        files={"cv": ("good_cv.docx", GOOD_CV)},
        data=data,
    )

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_input"
    assert body["hint"]
    assert body["request_id"] == response.headers["X-Request-ID"]


@pytest.mark.asyncio
async def test_empty_job_fields_count_as_missing(client):
    response = await client.post(
        "/analyze",
        files={"cv": ("good_cv.docx", GOOD_CV)},
        data={"job_url": "  ", "job_text": ""},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_input"


@pytest.mark.asyncio
async def test_missing_cv_uses_documented_error_shape(client):
    response = await client.post("/analyze", data={"job_text": JOB_TEXT})

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_input"
    assert "detail" not in body
    assert body["request_id"]


@pytest.mark.asyncio
async def test_cv_over_limit_returns_413(client, monkeypatch):
    monkeypatch.setattr(settings, "MAX_CV_BYTES", 10)

    response = await client.post(
        "/analyze",
        files={"cv": ("good_cv.docx", b"x" * 11)},
        data={"job_text": JOB_TEXT},
    )

    assert response.status_code == 413
    assert response.json()["code"] == "file_too_large"


@pytest.mark.asyncio
async def test_job_text_over_limit_returns_422(client, monkeypatch):
    monkeypatch.setattr(settings, "MAX_JOB_TEXT_CHARS", 10)

    response = await client.post(
        "/analyze",
        files={"cv": ("good_cv.docx", GOOD_CV)},
        data={"job_text": JOB_TEXT},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "invalid_input"


# ─── Pipeline rejections mapped to status codes ──────────────────────────────

@pytest.mark.asyncio
async def test_garbled_cv_returns_cv_unreadable(client):
    response = await client.post(
        "/analyze",
        files={"cv": ("cv.docx", b"not a document")},
        data={"job_text": JOB_TEXT},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "cv_unreadable"


@pytest.mark.asyncio
async def test_listing_page_returns_not_single_posting(client, monkeypatch):
    fake = FakeClient()  # any LLM call would fail loudly
    use_llm(monkeypatch, fake)

    response = await client.post(
        "/analyze",
        files={"cv": ("good_cv.docx", GOOD_CV)},
        data={"job_text": LISTING_TEXT},
    )

    assert response.status_code == 422
    assert response.json()["code"] == "not_single_posting"
    assert fake.calls == []


@pytest.mark.asyncio
async def test_private_url_returns_unsafe_url(client):
    response = await client.post(
        "/analyze",
        files={"cv": ("good_cv.docx", GOOD_CV)},
        data={"job_url": "http://127.0.0.1/job"},
    )

    assert response.status_code == 400
    assert response.json()["code"] == "unsafe_url"


@pytest.mark.asyncio
async def test_llm_failure_returns_502(client, monkeypatch):
    use_llm(monkeypatch, FakeClient(LLMError("provider down")))

    response = await client.post(
        "/analyze",
        files={"cv": ("good_cv.docx", GOOD_CV)},
        data={"job_text": JOB_TEXT},
    )

    assert response.status_code == 502
    assert response.json()["code"] == "analysis_failed"


@pytest.mark.asyncio
async def test_unexpected_error_returns_500_without_leaking_content(client, monkeypatch):
    async def boom(*args, **kwargs):
        raise RuntimeError("CV says SECRET-TOKEN")

    monkeypatch.setattr("app.api.routes.run_analysis", boom)

    response = await client.post(
        "/analyze",
        files={"cv": ("good_cv.docx", GOOD_CV)},
        data={"job_text": JOB_TEXT},
    )

    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "SECRET-TOKEN" not in response.text
