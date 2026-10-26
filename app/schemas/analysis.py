from pydantic import BaseModel, Field


class MatchedRequirement(BaseModel):
    requirement: str
    evidence_quote: str = Field(description="Exact text from the CV")

class Gap(BaseModel):
    requirement: str
    severity: str  # "critical" | "important" | "nice_to_have"
    suggestion: str  # a question or action for the user, never an invented claim

class Rewrite(BaseModel):
    original_text: str = Field(description="Exact bullet from the CV")
    suggested_text: str
    reason: str

class Analysis(BaseModel):
    job_title: str
    match_score: int = Field(ge=0, le=100)
    matched: list[MatchedRequirement]
    gaps: list[Gap]
    rewrites: list[Rewrite]