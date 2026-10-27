"""Deterministic keyword-overlap baseline implementing `LLMClient`.

This is a *reference model*, not a stand-in for a real provider: it exists so
the evaluation harness can be run, scored and debugged without credentials.
It reads the same prompts a real model would, extracts the posting structure,
and decides coverage by content-token overlap against the CV.
"""

from __future__ import annotations

import re

from app.schemas.analysis import Analysis, Gap, MatchedRequirement
from app.schemas.job import JobPosting, JobRequirement
from scripts.eval_scoring import (
    content_tokens,
    parse_requirements,
    parse_responsibilities,
)

_CV_BLOCK = re.compile(r"<cv_text>(.*?)</cv_text>", re.DOTALL)
_JOB_BLOCK = re.compile(r"<job_posting>(.*?)</job_posting>", re.DOTALL)
_FIELD = re.compile(r"^\s*-\s*(title|company|responsibilities|requirements):\s*(.*)$", re.MULTILINE)


class LexicalClient:
    """Baseline that matches requirements to CV lines by shared content tokens."""

    name = "lexical"

    def __init__(self, threshold: float = 0.34, min_quote_tokens: int = 1):
        self.threshold = threshold
        self.min_quote_tokens = min_quote_tokens
        self.prompt_chars = 0
        self.output_chars = 0

    async def generate(self, system: str, user: str, schema: type):
        self.prompt_chars += len(system) + len(user)
        if issubclass(schema, JobPosting):
            result = self._posting(user)
        elif issubclass(schema, Analysis):
            result = self._analysis(system)
        else:  # pragma: no cover - defensive
            raise TypeError(f"LexicalClient cannot produce {schema!r}")
        self.output_chars += len(result.model_dump_json())
        return result

    # ── posting extraction ──────────────────────────────────────────────────
    def _posting(self, prompt: str) -> JobPosting:
        match = _JOB_BLOCK.search(prompt)
        text = match.group(1) if match else prompt
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        title = lines[0] if lines else None
        company = None
        if len(lines) > 1 and "," in lines[1]:
            company = lines[1].split(",")[0].strip()
        return JobPosting(
            title=title,
            company=company,
            responsibilities=parse_responsibilities(text),
            requirements=[JobRequirement(text=r) for r in parse_requirements(text)],
        )

    # ── analysis ────────────────────────────────────────────────────────────
    def _analysis(self, prompt: str) -> Analysis:
        cv_match = _CV_BLOCK.search(prompt)
        cv_text = cv_match.group(1) if cv_match else ""
        job_match = _JOB_BLOCK.search(prompt)
        job_text = job_match.group(1) if job_match else ""

        fields = {name: value for name, value in _FIELD.findall(job_text)}
        requirements = [
            part.strip() for part in fields.get("requirements", "").split(";") if part.strip()
        ]
        # Reject the placeholder the analyzer uses for an empty list.
        requirements = [r for r in requirements if r.lower() != "none listed"]

        cv_tokens = content_tokens(cv_text)
        cv_lines = [line.strip() for line in cv_text.splitlines() if len(line.strip()) > 15]

        matched: list[MatchedRequirement] = []
        gaps: list[Gap] = []
        for requirement in requirements:
            quote = self._best_quote(requirement, cv_lines, cv_tokens)
            if quote is not None:
                matched.append(
                    MatchedRequirement(requirement=requirement, evidence_quote=quote)
                )
            else:
                gaps.append(
                    Gap(
                        requirement=requirement,
                        severity="important",
                        suggestion=(
                            f"Do you have experience with this? If so, add where you "
                            f"used it: {requirement}"
                        ),
                    )
                )

        return Analysis(
            job_title=fields.get("title") or None,
            company=fields.get("company") or None,
            matched=matched,
            gaps=gaps,
            rewrites=[],
            match_score=None,
        )

    def _best_quote(
        self, requirement: str, cv_lines: list[str], cv_tokens: set[str]
    ) -> str | None:
        wanted = content_tokens(requirement)
        if not wanted or not cv_tokens:
            return None
        coverage = len(wanted & cv_tokens) / len(wanted)
        if coverage < self.threshold:
            return None

        best_line: str | None = None
        best_overlap = 0
        for line in cv_lines:
            overlap = len(wanted & content_tokens(line))
            if overlap > best_overlap:
                best_overlap = overlap
                best_line = line
        if best_line is None or best_overlap < self.min_quote_tokens:
            return None
        return best_line
