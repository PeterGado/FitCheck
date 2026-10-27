"""Tests for the analysis pipeline (app.services.analyzer).

Uses a fake LLMClient so no provider credentials or network are needed.
"""

from pathlib import Path

import pytest

from app.schemas.analysis import (
    Analysis,
    Gap,
    MatchedRequirement,
    Rewrite,
    Severity,
)
from app.schemas.job import JobPosting, JobRequirement, PageType
from app.services.analyzer import (
    AnalysisError,
    _new_claims,
    looks_like_listing,
    quote_in_text,
    run_analysis,
)
from app.services.llm_client import LLMError

GOOD_CV = Path("tests/fixtures/good_cv.docx").read_bytes()

JOB_TEXT = (
    "Data Analyst at Example Co. You will produce weekly sales reports and "
    "write SQL queries. Requirements: SQL, Excel, stakeholder communication."
)


class FakeClient:
    """Returns canned responses in call order and records prompts."""

    def __init__(self, *responses: object):
        self.responses = list(responses)
        self.calls: list[tuple[str, str, type]] = []

    async def generate(self, system: str, user: str, schema: type):
        self.calls.append((system, user, schema))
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
        responsibilities=["Produce weekly sales reports"],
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
            )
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


# ─── Helpers ─────────────────────────────────────────────────────────────────

def test_quote_in_text_ignores_case_and_whitespace():
    assert quote_in_text("WROTE   SQL queries", "I wrote sql queries daily")
    assert not quote_in_text("Kubernetes", "I wrote SQL queries")
    assert not quote_in_text("", "anything")


def test_new_claims_flags_absent_names_and_numbers():
    introduced = _new_claims(
        "Cut costs 40% using Snowflake",
        ("Reduced costs using Python", "costs"),
    )
    assert "Snowflake" in introduced
    assert "40%" in introduced


def test_new_claims_allows_tokens_present_in_source():
    assert not _new_claims("Wrote SQL reports", ("I wrote SQL reports",))


def test_string_requirements_are_coerced():
    parsed = JobPosting.model_validate(
        {"page_type": "single_posting", "requirements": ["SQL", {"text": "Excel"}]}
    )
    assert [r.text for r in parsed.requirements] == ["SQL", "Excel"]


def test_severity_spelling_variants_normalised():
    gap = Gap.model_validate(
        {"requirement": "Power BI", "severity": "Nice-to-have", "suggestion": "?"}
    )
    assert gap.severity is Severity.nice_to_have


def test_looks_like_listing_detects_marker_pairs():
    assert looks_like_listing("Similar jobs posted recently across teams")
    assert not looks_like_listing(JOB_TEXT)


# ─── Happy path ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_end_to_end_returns_valid_analysis():
    client = FakeClient(posting(), analysis())
    result = await run_analysis(GOOD_CV, "good_cv.docx", job_text=JOB_TEXT, llm_client=client)

    assert isinstance(result, Analysis)
    assert result.job_title == "Data Analyst"
    assert len(client.calls) == 2
    assert client.calls[0][2] is JobPosting
    assert client.calls[1][2] is Analysis
    # Prompt must carry the CV text so the model can quote from it
    assert "Python" in client.calls[1][1] or "Python" in client.calls[1][0]


@pytest.mark.asyncio
async def test_prompt_delimits_untrusted_input():
    client = FakeClient(posting(), analysis())
    await run_analysis(GOOD_CV, "good_cv.docx", job_text=JOB_TEXT, llm_client=client)
    extraction_prompt = client.calls[0][1]
    assert "<job_posting>" in extraction_prompt and "</job_posting>" in extraction_prompt
    analysis_prompt = client.calls[1][0]
    assert "<cv_text>" in analysis_prompt and "</cv_text>" in analysis_prompt


# ─── Quote verification ──────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_unverifiable_match_dropped_with_warning():
    bad = analysis(
        matched=[
            MatchedRequirement(requirement="SQL", evidence_quote="Managed Kubernetes clusters"),
        ]
    )
    result = await run_analysis(
        GOOD_CV, "good_cv.docx", job_text=JOB_TEXT, llm_client=FakeClient(posting(), bad)
    )
    assert result.matched == []
    assert any("removed" in w for w in result.warnings)


@pytest.mark.asyncio
async def test_rewrite_with_absent_original_dropped():
    bad = analysis(
        rewrites=[
            Rewrite(
                original_text="Built the entire data platform from scratch",
                suggested_text="Led the data platform",
                reason="Stronger verb",
            )
        ]
    )
    result = await run_analysis(
        GOOD_CV, "good_cv.docx", job_text=JOB_TEXT, llm_client=FakeClient(posting(), bad)
    )
    assert result.rewrites == []
    assert any("suggestion" in w for w in result.warnings)


@pytest.mark.asyncio
async def test_rewrite_introducing_new_claim_dropped():
    bad = analysis(
        rewrites=[
            Rewrite(
                original_text="Software Engineer with 5 years of experience",
                suggested_text="Software Engineer with 5 years using Snowflake",
                reason="Adds a tool",
            )
        ]
    )
    result = await run_analysis(
        GOOD_CV, "good_cv.docx", job_text=JOB_TEXT, llm_client=FakeClient(posting(), bad)
    )
    assert result.rewrites == []


@pytest.mark.asyncio
async def test_gap_not_in_posting_dropped():
    bad = analysis(
        gaps=[
            Gap(
                requirement="Kubernetes",
                severity="critical",
                suggestion="Add Kubernetes experience?",
            )
        ]
    )
    result = await run_analysis(
        GOOD_CV, "good_cv.docx", job_text=JOB_TEXT, llm_client=FakeClient(posting(), bad)
    )
    assert result.gaps == []
    assert any("gap" in w for w in result.warnings)


@pytest.mark.asyncio
async def test_match_score_dropped_without_verified_matches():
    scored = analysis(
        matched=[MatchedRequirement(requirement="SQL", evidence_quote="not in the cv")],
        match_score=88,
    )
    result = await run_analysis(
        GOOD_CV, "good_cv.docx", job_text=JOB_TEXT, llm_client=FakeClient(posting(), scored)
    )
    assert result.match_score is None


# ─── Input validation and rejections ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_both_job_inputs_rejected():
    with pytest.raises(AnalysisError) as excinfo:
        await run_analysis(
            GOOD_CV,
            "good_cv.docx",
            job_url="https://example.com/job",
            job_text=JOB_TEXT,
            llm_client=FakeClient(),
        )
    assert excinfo.value.code == "invalid_input"


@pytest.mark.asyncio
async def test_no_job_input_rejected():
    with pytest.raises(AnalysisError) as excinfo:
        await run_analysis(GOOD_CV, "good_cv.docx", llm_client=FakeClient())
    assert excinfo.value.code == "invalid_input"


@pytest.mark.asyncio
async def test_listing_page_rejected_before_llm_call():
    client = FakeClient()
    listing_text = (
        "Similar jobs posted recently. Jobs in London. Apply filter to see more. "
        "Job listings updated daily."
    )
    with pytest.raises(AnalysisError) as excinfo:
        await run_analysis(
            GOOD_CV, "good_cv.docx", job_text=listing_text, llm_client=client
        )
    assert excinfo.value.code == "not_single_posting"
    assert client.calls == []


@pytest.mark.asyncio
async def test_llm_listing_page_type_rejected():
    client = FakeClient(posting(page_type=PageType.listing))
    with pytest.raises(AnalysisError) as excinfo:
        await run_analysis(GOOD_CV, "good_cv.docx", job_text=JOB_TEXT, llm_client=client)
    assert excinfo.value.code == "not_single_posting"
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_unreadable_cv_maps_to_cv_unreadable():
    with pytest.raises(AnalysisError) as excinfo:
        await run_analysis(
            b"not a document", "cv.docx", job_text=JOB_TEXT, llm_client=FakeClient()
        )
    assert excinfo.value.code == "cv_unreadable"


@pytest.mark.asyncio
async def test_empty_job_text_rejected():
    with pytest.raises(AnalysisError) as excinfo:
        await run_analysis(GOOD_CV, "good_cv.docx", job_text="   ", llm_client=FakeClient())
    assert excinfo.value.code == "invalid_input"


@pytest.mark.asyncio
async def test_llm_failure_maps_to_analysis_failed():
    client = FakeClient(LLMError("provider down"))
    with pytest.raises(AnalysisError) as excinfo:
        await run_analysis(GOOD_CV, "good_cv.docx", job_text=JOB_TEXT, llm_client=client)
    assert excinfo.value.code == "analysis_failed"


@pytest.mark.asyncio
async def test_analysis_stage_llm_failure_maps_to_analysis_failed():
    client = FakeClient(posting(), LLMError("bad json"))
    with pytest.raises(AnalysisError) as excinfo:
        await run_analysis(GOOD_CV, "good_cv.docx", job_text=JOB_TEXT, llm_client=client)
    assert excinfo.value.code == "analysis_failed"
