"""Analysis models (see 05_BACKEND_SCHEMA.md)."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class Severity(StrEnum):
    critical = "critical"
    important = "important"
    nice_to_have = "nice_to_have"


class MatchedRequirement(BaseModel):
    requirement: str
    evidence_quote: str = Field(description="Exact text from the CV")


class Gap(BaseModel):
    requirement: str
    severity: Severity
    suggestion: str = Field(
        description="question or action for the user, never an invented claim"
    )

    @field_validator("severity", mode="before")
    @classmethod
    def _normalise_severity(cls, value: Any) -> Any:
        """Tolerate "nice-to-have" / "Nice to have" spellings from the model."""
        if isinstance(value, str):
            return value.strip().lower().replace("-", "_").replace(" ", "_")
        return value


class Rewrite(BaseModel):
    original_text: str = Field(description="Exact bullet from the CV")
    suggested_text: str
    reason: str


class Analysis(BaseModel):
    job_title: str | None = None
    company: str | None = None
    matched: list[MatchedRequirement] = Field(default_factory=list)
    gaps: list[Gap] = Field(default_factory=list)
    rewrites: list[Rewrite] = Field(default_factory=list)
    match_score: int | None = Field(default=None, ge=0, le=100)
    warnings: list[str] = Field(default_factory=list)
