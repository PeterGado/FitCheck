"""Job posting models (see 05_BACKEND_SCHEMA.md)."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, field_validator


class PageType(StrEnum):
    single_posting = "single_posting"
    listing = "listing"
    not_a_job = "not_a_job"


class JobRequirement(BaseModel):
    text: str
    category: str = Field(
        default="other",
        description="skill | experience | education | certification | other",
    )
    mandatory: bool = False


class JobPosting(BaseModel):
    page_type: PageType = PageType.single_posting
    title: str | None = None
    company: str | None = None
    location: str | None = None
    responsibilities: list[str] = Field(default_factory=list)
    requirements: list[JobRequirement] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)

    @field_validator("requirements", mode="before")
    @classmethod
    def _coerce_requirements(cls, value: Any) -> Any:
        """Accept plain strings as requirements, not just objects.

        Models routinely return `["SQL", "Excel"]` even when asked for
        objects; rejecting that would burn a retry for no benefit.
        """
        if isinstance(value, list):
            return [{"text": item} if isinstance(item, str) else item for item in value]
        return value
