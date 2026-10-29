"""CV-to-job analysis pipeline.

Flow: parse CV -> obtain job text -> reject listing pages -> extract JobPosting
-> analyse CV against it -> verify quotes -> return Analysis with warnings.
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from pathlib import Path

from app.schemas.analysis import Analysis, Gap, Rewrite
from app.schemas.job import JobPosting, PageType
from app.services.cv_parser import CVExtractionError, parse_cv
from app.services.llm_client import LLMClient, LLMError, get_default_client
from app.services.url_fetcher import (
    FetchError,
    InsufficientContentError,
    UnsafeURLError,
    fetch_job_page_text,
)

logger = logging.getLogger(__name__)

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
MAX_PROMPT_CV_CHARS = 5_000
MAX_PROMPT_JOB_CHARS = 8_000

# Fixed text for provider failures. Their own messages can quote the prompt or
# the model's output (which quotes the CV), so they never reach the client.
ANALYSIS_FAILED_MESSAGE = "The analysis could not be completed."
ANALYSIS_FAILED_HINT = "Try again in a moment."


# ─── Errors ───────────────────────────────────────────────────────────────────

class AnalysisError(Exception):
    """An analysis failure carrying the API error code and user-facing hint."""

    def __init__(self, code: str, message: str, hint: str | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint


# ─── Prompt loading ───────────────────────────────────────────────────────────

@lru_cache(maxsize=4)
def _load_prompt(name: str) -> str:
    return (PROMPTS_DIR / name).read_text(encoding="utf-8")


# ─── Text helpers ─────────────────────────────────────────────────────────────

_WS_RE = re.compile(r"\s+")


def _normalise(text: str) -> str:
    """Collapse whitespace, strip, lowercase."""
    return _WS_RE.sub(" ", text.strip()).lower()


def quote_in_text(quote: str, source: str) -> bool:
    """True when `quote` occurs in `source`, ignoring case and whitespace runs."""
    normalised = _normalise(quote)
    return bool(normalised) and normalised in _normalise(source)


# ─── Page-type heuristic ──────────────────────────────────────────────────────

_LISTING_MARKERS = (
    "similar jobs",
    "jobs in",
    "posted recently",
    "job listings",
    "apply filter",
)


def looks_like_listing(text: str) -> bool:
    """Cheap pre-check so clearly listing-shaped pages never reach the LLM."""
    lower = text.lower()
    return sum(1 for marker in _LISTING_MARKERS if marker in lower) >= 2


# ─── Pipeline ─────────────────────────────────────────────────────────────────

async def run_analysis(
    cv_bytes: bytes,
    cv_filename: str,
    job_url: str | None = None,
    job_text: str | None = None,
    llm_client: LLMClient | None = None,
) -> Analysis:
    """Analyse a CV against a job posting.

    Raises AnalysisError with `code` set to one of: invalid_input, unsafe_url,
    page_unreadable, not_single_posting, cv_unreadable, analysis_failed.
    """
    if (job_url is None) == (job_text is None):
        raise AnalysisError(
            "invalid_input",
            "Provide exactly one of job_url or job_text.",
            hint="Paste the job description or supply a link, not both.",
        )

    # 1. CV
    try:
        cv_text = parse_cv(cv_bytes, cv_filename)["text"]
    except CVExtractionError as exc:
        raise AnalysisError("cv_unreadable", str(exc)) from exc

    # 2. Job text
    if job_text is None:
        try:
            job_text = await fetch_job_page_text(job_url)
        except UnsafeURLError as exc:
            raise AnalysisError(
                "unsafe_url", str(exc), hint="That link can't be used."
            ) from exc
        except InsufficientContentError as exc:
            raise AnalysisError(
                "page_unreadable",
                str(exc),
                hint="Try pasting the job description instead.",
            ) from exc
        except FetchError as exc:
            raise AnalysisError(
                "page_unreadable",
                str(exc),
                hint="Try pasting the job description instead.",
            ) from exc

    if not job_text.strip():
        raise AnalysisError(
            "invalid_input", "The job description is empty.", hint="Paste the text."
        )

    if looks_like_listing(job_text):
        raise AnalysisError(
            "not_single_posting",
            "That looks like a list of jobs, not a single posting.",
            hint="Open the specific vacancy and paste its link.",
        )

    client = llm_client or get_default_client()

    # 3. Extract the posting
    try:
        posting = await client.generate(
            _load_prompt("extract_job.txt"),
            f"<job_posting>\n{job_text[:MAX_PROMPT_JOB_CHARS]}\n</job_posting>",
            JobPosting,
        )
    except LLMError as exc:
        raise AnalysisError(
            "analysis_failed", ANALYSIS_FAILED_MESSAGE, hint=ANALYSIS_FAILED_HINT
        ) from exc

    if posting.page_type is not PageType.single_posting:
        raise AnalysisError(
            "not_single_posting",
            "That page isn't a single job posting.",
            hint="Open the specific vacancy and paste its link.",
        )

    # 4. Analyse the CV against the posting
    try:
        analysis = await client.generate(
            _build_analysis_prompt(cv_text, posting),
            "Return the analysis as JSON.",
            Analysis,
        )
    except LLMError as exc:
        raise AnalysisError(
            "analysis_failed", ANALYSIS_FAILED_MESSAGE, hint=ANALYSIS_FAILED_HINT
        ) from exc

    # 5. Verify and filter
    _verify(analysis, cv_text, job_text, posting)
    return analysis


def _build_analysis_prompt(cv_text: str, posting: JobPosting) -> str:
    requirements = "; ".join(r.text for r in posting.requirements) or "None listed"
    responsibilities = "; ".join(posting.responsibilities) or "None listed"
    return _load_prompt("analyze_cv.txt").format(
        cv_text=cv_text[:MAX_PROMPT_CV_CHARS],
        title=posting.title or "Not specified",
        company=posting.company or "Not specified",
        responsibilities=responsibilities,
        requirements=requirements,
    )


# ─── Quote verification ───────────────────────────────────────────────────────

_CAPITALISED_RE = re.compile(r"\b[A-Z][a-z]{2,}(?:['-][A-Z][a-z]+)*\b")
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?%?")
_WORD_RE = re.compile(r"\b[A-Za-z][A-Za-z'-]*\b")


def _new_claims(suggestion: str, originals: tuple[str, ...]) -> set[str]:
    """Capitalised tokens or numbers in `suggestion` absent from every original.

    Comparison is case-insensitive so that capitalising a sentence-start verb
    ("wrote" -> "Wrote") is not treated as a new claim, while genuinely new
    proper nouns and figures still are.
    """
    allowed: set[str] = set()
    for source in originals:
        allowed.update(w.lower() for w in _WORD_RE.findall(source))
        allowed.update(_NUMBER_RE.findall(source))
    introduced = set(_CAPITALISED_RE.findall(suggestion))
    introduced.update(_NUMBER_RE.findall(suggestion))
    return {token for token in introduced if token.lower() not in allowed}


def _verify(
    analysis: Analysis, cv_text: str, job_text: str, posting: JobPosting
) -> None:
    """Drop unverifiable items in place and record why in `warnings`."""
    matched = [m for m in analysis.matched if quote_in_text(m.evidence_quote, cv_text)]
    dropped = len(analysis.matched) - len(matched)
    if dropped:
        analysis.warnings.append(
            f"{dropped} match(es) removed because the quote was not found in the CV."
        )
    analysis.matched = matched

    rewrites: list[Rewrite] = []
    dropped_rewrites = 0
    for rewrite in analysis.rewrites:
        if not quote_in_text(rewrite.original_text, cv_text):
            dropped_rewrites += 1
            continue
        new = _new_claims(rewrite.suggested_text, (cv_text, job_text, rewrite.original_text))
        if new:
            dropped_rewrites += 1
            continue
        rewrites.append(rewrite)
    if dropped_rewrites:
        analysis.warnings.append(
            f"{dropped_rewrites} suggestion(s) removed because they could not be "
            "verified against the CV."
        )
    analysis.rewrites = rewrites

    requirement_texts = [_normalise(r.text) for r in posting.requirements]

    def belongs_to_posting(text: str) -> bool:
        normalised = _normalise(text)
        return any(
            normalised in req or req in normalised for req in requirement_texts
        )

    gaps: list[Gap] = []
    dropped_gaps = 0
    for gap in analysis.gaps:
        if requirement_texts and not belongs_to_posting(gap.requirement):
            dropped_gaps += 1
            continue
        gaps.append(gap)
    if dropped_gaps:
        analysis.warnings.append(
            f"{dropped_gaps} gap(s) removed because they were not in the posting."
        )
    analysis.gaps = gaps

    # A score is only meaningful when at least one matched requirement survived
    # verification; otherwise drop it rather than report a number we can't back.
    if analysis.match_score is not None and not analysis.matched:
        analysis.match_score = None
        analysis.warnings.append(
            "Match score omitted because no verified match supported it."
        )
